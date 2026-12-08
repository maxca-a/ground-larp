"""Full article texts: from outlets you subscribe to (with your browser's login cookies) and
from free outlets' public pages. Replaces smry.

How a text is read:
  1. The article page is downloaded: with your cookies if you subscribe to the outlet, as a
     plain visitor otherwise. Paywalled outlets you don't subscribe to are skipped.
  2. The text is taken from the page itself: first the `articleBody` news sites put in their
     page data for search engines (JSON-LD), otherwise the paragraphs inside <article>.
  3. It is cached in the database (fulltext_cache), so a page is downloaded once.

Subscriptions: on an outlet's page you upload the cookies your browser holds for that site
(exported with an extension such as "Get cookies.txt LOCALLY", Netscape or JSON format). Only
cookies for the outlet's own domains are kept; they are stored in subscriptions/<outlet>.json
(not in git, never synced, never shown on the page) and can be removed at any time.
"""
import html
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from html.parser import HTMLParser

import requests

from .db import now

SCHEMA = """
CREATE TABLE IF NOT EXISTS fulltext_cache (
    url TEXT PRIMARY KEY, source_id TEXT, fetched TEXT NOT NULL, title TEXT, text TEXT,
    words INTEGER, via TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS subscriptions (
    source_id TEXT PRIMARY KEY, added TEXT NOT NULL, added_by TEXT, checked TEXT, status TEXT,
    note TEXT, expires TEXT
);"""

# Outlets whose articles are (mostly) behind a paywall: read only with a subscription.
PAYWALLED = {"economist", "financial-times", "nytimes", "new-york-times", "le-monde", "mediapart", "wsj.com",
             "bloomberg.com", "washingtonpost.com", "monde-diplomatique", "le-monde-diplomatique",
             "alternatives-economiques", "the-hindu", "indian-express", "the-indian-express", "japan-times",
             "the-japan-times", "der-spiegel", "el-pais", "the-diplomat", "newyorker.com", "new-yorker",
             "the-new-yorker", "theatlantic.com", "the-atlantic", "ft.com", "lesechos.fr", "lefigaro.fr",
             "telegraph.co.uk", "thetimes.co.uk", "foreign-affairs", "london-review-of-books"}

BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
MIN_WORDS = 150          # less than this is a teaser, not an article
_lock = threading.Lock()
_last = {}               # domain -> time of the last request (one request every 2 s per site)


def enabled(cfg):
    return (cfg.get("fulltext") or {}).get("enabled", True)


def sub_dir(cfg):
    return os.path.join(cfg["base_dir"], "subscriptions")


def sub_path(cfg, sid):
    return os.path.join(sub_dir(cfg), re.sub(r"[^a-z0-9.\-]", "_", sid.lower()) + ".json")


def subscribed(cfg, sid):
    return bool(sid) and os.path.exists(sub_path(cfg, sid))


def paywalled(cfg, sid):
    extra = set((cfg.get("fulltext") or {}).get("paywalled") or [])
    return sid in PAYWALLED | extra


def usable(url, source_id, cfg):
    """Can the full text of this article be read?"""
    if not enabled(cfg) or not url or "news.google.com" in url:
        return False
    if subscribed(cfg, source_id):
        return True
    return (cfg.get("fulltext") or {}).get("public", True) and not paywalled(cfg, source_id)


# ---------------------------------------------------------------- cookies

def parse_cookies(raw):
    """Netscape cookies.txt or a JSON export -> [{name, value, domain, path, expires}]."""
    raw = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    raw = raw.strip()
    out = []
    if raw.startswith("[") or raw.startswith("{"):
        data = json.loads(raw)
        data = data.get("cookies", []) if isinstance(data, dict) else data
        for c in data:
            if c.get("name") and c.get("domain"):
                exp = c.get("expirationDate") or c.get("expires")
                out.append({"name": c["name"], "value": str(c.get("value", "")), "domain": c["domain"],
                            "path": c.get("path") or "/", "expires": int(float(exp)) if exp not in (None, "", -1) else None})
        return out
    for line in raw.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _, path, _, exp, name, value = parts[:7]
        out.append({"name": name, "value": value.strip(), "domain": domain, "path": path or "/",
                    "expires": int(exp) if exp.strip().isdigit() and int(exp) > 0 else None})
    return out


def _belongs(domain, outlet_domains):
    d = domain.lstrip(".").lower()
    return any(d == o or d.endswith("." + o) or o.endswith("." + d) for o in outlet_domains)


def add_subscription(conn, cfg, sid, outlet_domains, raw, added_by=None):
    """Store the cookies that belong to this outlet. Returns (ok, message)."""
    try:
        cookies = parse_cookies(raw)
    except Exception as exc:
        return False, f"Could not read the file ({str(exc)[:80]}). Export it as cookies.txt (Netscape) or JSON."
    mine = [c for c in cookies if _belongs(c["domain"], outlet_domains)]
    if not mine:
        return False, (f"The file has no cookies for {', '.join(outlet_domains) or 'this outlet'}. Log in on the "
                       "outlet's site first, then export the cookies while you are on that site.")
    os.makedirs(sub_dir(cfg), exist_ok=True)
    path = sub_path(cfg, sid)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)
    with os.fdopen(fd, "w") as fh:
        json.dump(mine, fh)
    os.chmod(path, 0o660)
    exps = [c["expires"] for c in mine if c["expires"]]
    expires = datetime.fromtimestamp(max(exps), timezone.utc).date().isoformat() if exps else None
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR REPLACE INTO subscriptions (source_id, added, added_by, status, note, expires) "
                 "VALUES (?,?,?,?,?,?)", (sid, now(), added_by, "unchecked", None, expires))
    conn.execute("DELETE FROM fulltext_cache WHERE source_id=?", (sid,))   # read again, logged in
    conn.commit()
    skipped = len(cookies) - len(mine)
    return True, (f"Saved {len(mine)} cookies for this outlet" +
                  (f" (ignored {skipped} for other sites)" if skipped else "") + ".")


def remove_subscription(conn, cfg, sid):
    try:
        os.remove(sub_path(cfg, sid))
    except FileNotFoundError:
        pass
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM subscriptions WHERE source_id=?", (sid,))
    conn.execute("DELETE FROM fulltext_cache WHERE source_id=?", (sid,))
    conn.commit()


def subscription(conn, sid):
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT * FROM subscriptions WHERE source_id=?", (sid,)).fetchone()
    return dict(row) if row else None


def _jar(cfg, sid):
    jar = requests.cookies.RequestsCookieJar()
    try:
        with open(sub_path(cfg, sid)) as fh:
            for c in json.load(fh):
                jar.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
    except FileNotFoundError:
        return None
    return jar


# ---------------------------------------------------------------- text extraction

ARTICLE_TYPES = {"newsarticle", "article", "reportagenewsarticle", "analysisnewsarticle", "opinionnewsarticle",
                 "blogposting", "backgroundnewsarticle", "reviewnewsarticle", "scholarlyarticle", "report"}
JSONLD = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.I | re.S)


def _ld_body(page):
    best = ""
    def walk(node):
        nonlocal best
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            types = node.get("@type")
            types = {t.lower() for t in (types if isinstance(types, list) else [types]) if isinstance(t, str)}
            body = node.get("articleBody")
            if types & ARTICLE_TYPES and isinstance(body, str) and len(body) > len(best):
                best = body
            for k in ("@graph", "mainEntity", "mainEntityOfPage"):
                if k in node:
                    walk(node[k])
    for block in JSONLD.findall(page):
        try:
            walk(json.loads(block.strip()))
        except ValueError:
            continue
    best = html.unescape(re.sub(r"<[^>]+>", " ", best))
    return re.sub(r"[ \t]+", " ", best).strip()


class _Paragraphs(HTMLParser):
    """Collects <p>, <h2>, <h3> and <li> text inside <article> (or the whole page as a fallback)."""
    SKIP = {"script", "style", "noscript", "nav", "aside", "footer", "header", "form", "figure", "figcaption",
            "button", "svg", "iframe"}
    KEEP = {"p", "h2", "h3", "li", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_article = 0
        self.skip = 0
        self.cur = None
        self.article, self.page = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.in_article += 1
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.KEEP and not self.skip:
            self.cur = [tag, []]

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif self.cur and tag == self.cur[0]:
            text = re.sub(r"\s+", " ", "".join(self.cur[1])).strip()
            if text:
                item = ("## " + text) if tag in ("h2", "h3") else text
                (self.article if self.in_article else self.page).append((tag, item))
            self.cur = None
        if tag == "article" and self.in_article:
            self.in_article -= 1

    def handle_data(self, data):
        if self.cur is not None and not self.skip:
            self.cur[1].append(data)


BOILER = re.compile(r"^(advertisement|sign up|subscribe|newsletter|read more|related|share this|follow us|"
                    r"cookies?|copyright|©|recommended stories|list \d+ of \d+|end of list|audio will be available|"
                    r"listen to this article|(photo|image|imagen de portada|foto|crédito)s?\s*:)|"
                    r"(hide caption|toggle caption|enlarge this image)$", re.I)


def _paragraph_text(page):
    p = _Paragraphs()
    try:
        p.feed(page)
    except Exception:
        pass
    items = p.article if sum(len(t) for _, t in p.article if _ == "p") > 400 else p.page
    keep = [t for tag, t in items
            if not BOILER.match(t.lstrip("# ")) and (tag in ("h2", "h3") or len(t) > 40 or tag == "blockquote")]
    return "\n\n".join(keep).strip()


def _trafilatura(page):
    """trafilatura (if installed) is the most thorough extractor; '' when missing or failing."""
    try:
        import trafilatura
    except ImportError:
        return ""
    try:
        md = trafilatura.extract(page, output_format="markdown", include_comments=False, include_tables=False,
                                 favor_precision=True, deduplicate=True) or ""
    except Exception:
        return ""
    title = re.sub(r"\W+", " ", (_title(page) or "").lower()).strip()
    lines = []
    for line in md.split("\n"):
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)          # links and pictures: keep the words
        line = re.sub(r"(\*\*|__|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))", "", line).strip()   # bold, italics
        if not line or META_LINE.match(line):
            continue
        if not lines and title and re.sub(r"\W+", " ", line.lstrip("# ").lower()).strip() in title:
            continue                                     # the headline again, shown above already
        lines.append("## " + line.lstrip("# ") if line.startswith("#") else line)
    return "\n".join(lines)


# lines that are page furniture, not text: "Published", "Updated 3 hours ago", a bare date
META_LINE = re.compile(r"^[-•*]?\s*((published|updated|posted)\b.{0,40}|\d{1,4}[./-]\d{1,2}[./-]\d{1,4}"
                       r"(\s+\d{1,2}:\d{2})?|by\s+[A-Z][\w.'-]+(\s+[A-Z][\w.'-]+){0,3})$", re.I)


def extract(page):
    """Article text from a page's HTML: trafilatura if installed, else JSON-LD articleBody,
    else the <article> paragraphs; whichever is not clearly cut short."""
    ld = _ld_body(page)
    para = _paragraph_text(page)
    # the page data is cleaner, but some sites put only a teaser there
    text = ld if len(ld.split()) >= max(MIN_WORDS, 0.6 * len(para.split())) else (para or ld)
    tf = _trafilatura(page)
    if len(tf.split()) >= max(MIN_WORDS, 0.6 * len(text.split())):
        text = tf
    return "\n".join(line for line in text.split("\n") if not BOILER.search(line.strip().lstrip("# "))).strip()


def _title(page):
    m = re.search(r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)", page, re.I) or \
        re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    return html.unescape(m.group(1).strip()) if m else None


# ---------------------------------------------------------------- reading

def _pace(url):
    dom = re.sub(r"^https?://([^/]+).*", r"\1", url)
    with _lock:
        wait = 2.0 - (time.time() - _last.get(dom, 0))
        _last[dom] = time.time() + max(wait, 0)
    if wait > 0:
        time.sleep(wait)


def read(conn, cfg, url, source_id=None, max_words=None, fresh=False, getter=None):
    """{'text','title','words','via','cached'} or {'error'}. Cached in fulltext_cache."""
    conn.executescript(SCHEMA)
    if not fresh:
        row = conn.execute("SELECT * FROM fulltext_cache WHERE url=?", (url,)).fetchone()
        if row and row["text"]:
            return _cut({"text": row["text"], "title": row["title"], "words": row["words"], "via": row["via"],
                         "cached": True}, max_words)
    if not usable(url, source_id, cfg):
        return {"error": "paywalled (no subscription)" if paywalled(cfg, source_id) else "full texts are off"}
    sub = subscribed(cfg, source_id)
    via = "subscription" if sub else "public"
    try:
        if getter:
            page = getter(url, sub)
        else:
            _pace(url)
            resp = requests.get(url, timeout=25, cookies=_jar(cfg, source_id) if sub else None,
                                headers={"User-Agent": BROWSER_UA if sub else cfg["user_agent"],
                                         "Accept-Language": "en,fr;q=0.8"})
            resp.raise_for_status()
            page = resp.text
        text = extract(page)
    except Exception as exc:
        err = str(exc)[:200]
        conn.execute("INSERT OR REPLACE INTO fulltext_cache (url, source_id, fetched, via, error) VALUES (?,?,?,?,?)",
                     (url, source_id, now(), via, err))
        conn.commit()
        return {"error": err}
    words = len(text.split())
    if words < MIN_WORDS:
        return {"error": f"only {words} words on the page (paywall or not an article)", "words": words}
    title = _title(page)
    conn.execute("INSERT OR REPLACE INTO fulltext_cache (url, source_id, fetched, title, text, words, via) "
                 "VALUES (?,?,?,?,?,?,?)", (url, source_id, now(), title, text, words, via))
    conn.commit()
    return _cut({"text": text, "title": title, "words": words, "via": via, "cached": False}, max_words)


def _cut(r, max_words):
    if max_words and r["words"] and r["words"] > max_words:
        r = dict(r, text=" ".join(r["text"].split(" ")[:max_words]) + " …")
    return r


def check_subscription(conn, cfg, sid, getter=None):
    """Read the outlet's newest article with the saved login; record whether it worked."""
    conn.executescript(SCHEMA)
    rows = conn.execute("SELECT url FROM articles WHERE source_id=? AND url NOT LIKE '%news.google.com%' "
                        "ORDER BY COALESCE(published, fetched) DESC LIMIT 3", (sid,)).fetchall()
    if not rows:
        status, note = "unchecked", "No article from this outlet yet to test the login on."
    else:
        r = {}
        for row in rows:
            r = read(conn, cfg, row["url"], sid, fresh=True, getter=getter)
            if not r.get("error"):
                break
        if r.get("error"):
            status, note = "failing", (f"Could not read a full article ({r['error']}). The login may have expired: "
                                       "log in on the site again and upload new cookies.")
        else:
            status, note = "ok", f"Read a full article ({r['words']} words)."
    conn.execute("UPDATE subscriptions SET checked=?, status=?, note=? WHERE source_id=?", (now(), status, note, sid))
    conn.commit()
    return status, note


def enrich(conn, cfg, b, srcs, max_articles=24, max_words=1500, log=lambda *_: None):
    """For each briefing story, read one article of its coverage in full (subscriptions first).
    Adds story['article'] = {source_id, url, title, words} and returns {cid: text}."""
    texts, used = {}, 0
    for key_ in ("world", "usa", "europe"):
        for c in b["sections"].get(key_, [])[:7]:
            if used >= max_articles:
                break
            cands = sorted(c.get("candidates", []), key=lambda su: not subscribed(cfg, su[0]))
            for sid, url in cands:
                if not usable(url, sid, cfg):
                    continue
                r = read(conn, cfg, url, sid, max_words)
                if r.get("error"):
                    log(f"full text: {url}: {r['error']}")
                    continue
                texts[c["cid"]] = r["text"]
                c["article"] = {"source_id": sid, "url": url, "title": r.get("title"), "tokens": r.get("words")}
                used += 1
                break
    lr = b.get("long_read")
    if lr and lr.get("piece") and usable(lr["piece"]["url"], lr["piece"].get("source_id"), cfg):
        r = read(conn, cfg, lr["piece"]["url"], lr["piece"].get("source_id"), 6000)
        if not r.get("error"):
            lr["piece_text"] = True
            texts["long_read"] = r["text"]
    return texts
