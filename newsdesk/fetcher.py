"""Pulls RSS/Atom feeds, stores articles, discovers new outlets, groups same-story coverage.

Only what the feed publishes is stored (headline, summary, link, date). Full article
text is not scraped: you read it on the publisher's site, which keeps this within
what publishers offer through feeds.
"""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import feedparser
import requests

from . import retention
from .db import dumps, now
from .registry import domain_of, match_topics

STOPWORDS = set("""a an the and or but of to in on at for from by with as is are was were be been
it its this that these those after before over under into about amid says say said new news
will would could can may might not no yes how why what who when where than then also just
more most up down out off his her their our your my he she they we you live update""".split())


def http_get(url, user_agent, timeout=20):
    """Download a feed. Kept as a function so tests can replace it."""
    resp = requests.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def clean_text(raw, limit=600):
    """Feed summaries often contain HTML: strip tags, unescape entities, trim."""
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


# WordPress feeds end summaries with "The post X appeared first on Y" (in the site's language)
WP_FOOTER = re.compile(r"\b(The post|La entrada|L'article|O post|A entrada|Der Beitrag|L'articolo)\s.*"
                       r"\b(appeared first|first appeared|se publicó primero|apareció primero|est apparu en premier|"
                       r"apareceu primeiro|foi publicado primeiro|erschien zuerst|proviene da)\b.*$", re.I | re.S)


IMAGE_EXT = re.compile(r"\.(jpe?g|png|webp|gif|avif)(\?|$)", re.I)


def _is_image(item):
    kind = (item.get("medium") or item.get("type") or "").lower()
    if kind:
        return kind == "image" or kind.startswith("image/")
    return bool(IMAGE_EXT.search(item.get("url") or item.get("href") or ""))


def _width(item):
    try:
        return int(item.get("width") or 0)
    except ValueError:
        return 0


def upgrade_image(url):
    """Some feeds hand out tiny thumbnails; ask the same CDN for a larger rendition."""
    url = re.sub(r"(ichef\.bbci\.co\.uk/(?:ace/)?standard/)\d+/", r"\g<1>976/", url)
    return url


def feed_image(entry):
    """Best picture the feed itself offers for an entry, or None.

    Looks at media:content, media:thumbnail, image enclosures, then an <img> in the
    summary/content, and prefers the widest rendition when several are listed.
    """
    candidates = [m for m in (entry.get("media_content") or []) if m.get("url") and _is_image(m)]
    candidates += [m for m in (entry.get("media_thumbnail") or []) if m.get("url")]
    if candidates:
        return upgrade_image(max(candidates, key=_width)["url"])
    for link in entry.get("links") or []:
        if link.get("rel") == "enclosure" and link.get("href") and _is_image(link):
            return upgrade_image(link["href"])
    body = (entry.get("summary") or "") + " ".join(c.get("value", "") for c in entry.get("content") or [])
    m = re.search(r"<img[^>]+src=[\"']([^\"']+)", body)
    if m and m.group(1).startswith("http"):
        return upgrade_image(html.unescape(m.group(1)))
    return None


META_IMAGE = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](?:og:image|twitter:image)(?::src)?[\"'][^>]*>", re.I)


def page_image(page_html):
    """og:image / twitter:image from an article page's <head>."""
    for tag in META_IMAGE.findall(page_html):
        m = re.search(r"content=[\"']([^\"']+)", tag, re.I)
        if m and m.group(1).startswith("http"):
            return html.unescape(m.group(1))
    return None


def lookup_images(conn, cfg, getter=http_get, limit=None):
    """For recent articles whose feed had no picture, read the og:image the publisher
    declares on the article page (the preview image used for link sharing).

    Only the page head is inspected; nothing else from the page is stored. Google News
    links are skipped: they point at a Google redirect page, not the publisher.
    Returns the number of images found.
    """
    if not cfg.get("image_lookup", True):
        return 0
    limit = limit or cfg.get("image_lookup_per_run", 80)
    rows = conn.execute(
        "SELECT id, url FROM articles WHERE image IS NULL AND image_checked=0 "
        "AND url NOT LIKE 'https://news.google.com/%' ORDER BY fetched DESC LIMIT ?", (limit,)).fetchall()

    def one(row):
        try:
            raw = getter(row["url"], cfg["user_agent"])
            return row["id"], page_image(raw[:400_000].decode("utf-8", "ignore")), False
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            return row["id"], None, status in (401, 403, 429)

    # Try one page per site first. Sites that refuse automated requests (401/403/429)
    # are left alone: their pending articles are marked checked without being requested.
    by_site = {}
    for row in rows:
        by_site.setdefault(domain_of(row["url"]), []).append(row)
    found, refused = 0, set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = [group[0] for group in by_site.values()]
        rest = []
        for (site, group), (aid, img, blocked) in zip(by_site.items(), pool.map(one, probes)):
            conn.execute("UPDATE articles SET image=COALESCE(image, ?), image_checked=1 WHERE id=?", (img, aid))
            found += bool(img)
            if blocked:
                refused.add(site)
                conn.executemany("UPDATE articles SET image_checked=1 WHERE id=?", [(r["id"],) for r in group[1:]])
            else:
                rest += group[1:]
        for aid, img, _ in pool.map(one, rest):
            conn.execute("UPDATE articles SET image=COALESCE(image, ?), image_checked=1 WHERE id=?", (img, aid))
            found += bool(img)
    conn.commit()
    return found


def tokens(title):
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return sorted({w for w in words if len(w) > 2 and w not in STOPWORDS})


def to_iso(struct):
    if not struct:
        return None
    # feedparser normalises dates to a UTC time.struct_time
    return datetime(*struct[:6], tzinfo=timezone.utc).isoformat()


def strip_outlet_suffix(title, outlet):
    """Google News titles look like 'Headline - Reuters'; remove the trailing outlet name."""
    if outlet and title.endswith(" - " + outlet):
        return title[: -len(outlet) - 3]
    return title


def source_for_domain(conn, domain):
    """Find a registry outlet that owns this domain (or a parent domain of it)."""
    if not domain:
        return None
    for row in conn.execute("SELECT id, domains FROM sources"):
        for d in json.loads(row["domains"] or "[]"):
            if domain == d or domain.endswith("." + d):
                return row["id"]
    return None


def resolve_discovered(conn, entry):
    """For a Google News item, work out which outlet published it; register it as
    unvetted if it is new. Returns (source_id, outlet_name)."""
    src = entry.get("source") or {}
    href, name = src.get("href"), src.get("title")
    domain = domain_of(href) if href else None
    known = source_for_domain(conn, domain)
    if known:
        return known, name
    sid = domain or ("unknown-" + re.sub(r"[^a-z0-9]+", "-", (name or "outlet").lower()))
    conn.execute(
        """INSERT OR IGNORE INTO sources (id, name, homepage, domains, vetted, origin, first_seen)
           VALUES (?,?,?,?,0,'discovered',?)""",
        (sid, name or sid, href, dumps([domain] if domain else []), now()))
    return sid, name


def assign_cluster(conn, article_id, toks, window_hours):
    """Put the article in the same story as a recent article with a similar headline.

    Similarity = Jaccard overlap of headline keywords (shared / combined), requiring at
    least 3 shared keywords and overlap >= 0.4. Crude but transparent; tune in config later.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=window_hours)).replace(microsecond=0).isoformat()
    mine = set(toks)
    best, best_score = None, 0.0
    if len(mine) >= 3:
        for row in conn.execute(
                "SELECT id, cluster_id, title_tokens FROM articles WHERE id != ? AND fetched >= ? "
                "ORDER BY id DESC LIMIT 3000", (article_id, cutoff)):
            other = set((row["title_tokens"] or "").split())
            shared = len(mine & other)
            if shared < 3:
                continue
            score = shared / len(mine | other)
            if score >= 0.4 and score > best_score:
                best, best_score = row["cluster_id"] or row["id"], score
    conn.execute("UPDATE articles SET cluster_id=? WHERE id=?", (best or article_id, article_id))


def tags_for(text, feed, cfg):
    """Tabs for an article: keyword matches, plus the tab whose search found it."""
    tags = match_topics(text, cfg.get("topics"))
    topic = feed["topic"] if "topic" in feed.keys() else None
    if topic and topic not in tags:
        tags.append(topic)
    return tags


def fetch_feed(conn, feed, cfg, getter=http_get):
    """Fetch one feed and store new items. Returns number of new articles."""
    url, kind = feed["url"], feed["kind"]
    new = 0
    try:
        parsed = feedparser.parse(getter(url, cfg["user_agent"]))
        if parsed.bozo and not parsed.entries:
            raise ValueError(f"unparseable feed: {parsed.bozo_exception}")
        for e in parsed.entries:
            link = e.get("link")
            title = clean_text(e.get("title"), 300)
            if not link or not title:
                continue
            if kind == "discovery":
                source_id, outlet = resolve_discovered(conn, e)
            else:
                source_id = feed["source_id"]
                outlet = (e.get("source") or {}).get("title")
            title = strip_outlet_suffix(title, outlet)
            published = to_iso(e.get("published_parsed") or e.get("updated_parsed"))
            if retention.too_old(cfg, "articles", published):
                continue          # older than the retention window: it would only be pruned again
            summary = WP_FOOTER.sub("", clean_text(e.get("summary"))).strip()
            if summary.startswith(title):          # Google News repeats the title as summary
                summary = ""
            toks = tokens(title)
            image = feed_image(e)
            cur = conn.execute(
                """INSERT OR IGNORE INTO articles (url, title, summary, author, published, fetched,
                       source_id, via_feed, topics, title_tokens, image) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (link, title, summary, e.get("author"), published, now(), source_id, url,
                 dumps(tags_for(title + " " + summary, feed, cfg)), " ".join(toks), image))
            if cur.rowcount:
                new += 1
                assign_cluster(conn, cur.lastrowid, toks, cfg.get("cluster_window_hours", 72))
            elif image:   # article stored before images were kept: fill it in
                conn.execute("UPDATE articles SET image=? WHERE url=? AND image IS NULL", (image, link))
        conn.execute("UPDATE feeds SET last_fetched=?, last_status='ok', last_error=NULL, "
                     "item_count=? WHERE url=?", (now(), len(parsed.entries), url))
    except Exception as exc:  # one broken feed must not stop the others
        conn.execute("UPDATE feeds SET last_fetched=?, last_status='error', last_error=? WHERE url=?",
                     (now(), str(exc)[:500], url))
    conn.commit()
    return new


def fetch_all(conn, cfg, getter=http_get, log=print, skip=None):
    """skip: outlet ids not to fetch (excluded by every profile). Without it, the outlets
    excluded in the sources table (before profiles existed) are skipped."""
    total = 0
    if skip is None:
        skip = {r["id"] for r in conn.execute("SELECT id FROM sources WHERE inclusion='exclude'")}
    for feed in conn.execute("SELECT * FROM feeds ORDER BY kind DESC, url").fetchall():
        if feed["source_id"] in skip:
            continue
        n = fetch_feed(conn, feed, cfg, getter)
        status = conn.execute("SELECT last_status, last_error FROM feeds WHERE url=?",
                              (feed["url"],)).fetchone()
        log(f"  [{status['last_status']}] +{n:<3} {feed['label'] or feed['source_id']}: {feed['url']}"
            + (f"  -> {status['last_error']}" if status["last_error"] else ""))
        total += n
    found = lookup_images(conn, cfg, getter)
    if found:
        log(f"  [ok] +{found} pictures read from article pages (og:image)")
    return total
