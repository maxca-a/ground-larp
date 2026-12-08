"""Journalists you follow: who they work for, what they cover, what they post.

The list lives in journalists.yaml. Posts are read from public RSS feeds that the
platforms publish for every profile (no login, no scraping):
  Bluesky:  https://bsky.app/profile/<handle>/rss
  Mastodon: https://<server>/@<user>.rss
X/Twitter offers no free feed, so an X handle is only shown as a link.
"What they cover" also uses articles in your feeds whose byline names them.
"""
import json
import os
import re
from collections import Counter

import feedparser

from . import retention
from .db import dumps, now
from .fetcher import STOPWORDS, clean_text, http_get, to_iso
from .registry import load_yaml, match_topics

FIELDS = ["id", "name", "outlet", "outlet_name", "role", "beat", "country",
          "bluesky", "mastodon", "x", "substack", "website", "notes"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS journalists (
    id       TEXT PRIMARY KEY,
    data     TEXT NOT NULL,              -- JSON copy of the journalists.yaml entry
    feed_status TEXT, feed_error TEXT, feed_checked TEXT
);
CREATE TABLE IF NOT EXISTS posts (
    id            INTEGER PRIMARY KEY,
    journalist_id TEXT NOT NULL,
    platform      TEXT NOT NULL,
    url           TEXT UNIQUE NOT NULL,
    text          TEXT,
    published     TEXT,
    fetched       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_j ON posts(journalist_id, published);
"""

# Extra words that say little about what someone is talking about.
NOISE = STOPWORDS | set("""https http www com bsky app just like get got one two think know
going really thing things today people time year years week day make made much many very
good great still even back well want need see way lot here there now don't i'm it's that's
via thread read new piece story my our us im dont thats youre ive ill amp html www
contains quote post other embedded content video image link
pour dans avec sans plus moins très tout tous toute toutes mais donc car comme quand alors aussi
cette ces cet son ses leur leurs nous vous ils elles elle sont était être avoir fait faire font
qui que quoi dont une des les aux sur par entre depuis encore après avant chez sous vers être
estce c'est qu'il qu'elle d'un d'une l'on n'est j'ai même bien peu trop déjà jamais rien
have has had having i've you've we've they've i'd you'd he'd she'd we'd they'd i'll you'll we'll
does did doing done been being were was are is am be first last same other others another such
through though although because while where which whom whose this that these those there their
theirs them then than into onto upon about above below over under again further once only own
some any each every both few more most other such nor not too very can will just should would
could might must shall feel felt seem seems seemed thing things something anything nothing
everything someone anyone everyone nobody also even ever never always often sometimes still yet
here what when why how who all out off down why really pretty actually literally probably maybe
lol lmao yeah yes okay sure gonna wanna gotta let's let lets said says say tell told ask asked
look looks looked looking want wants wanted know knows knew think thinks thought make makes made
take takes took give gives gave going come comes came keep kept put puts getting got gets
right left good bad big small long little great best better worse worst lot lots kind sort way
year years day days week weeks month months today tomorrow yesterday time times now new old
""".split())
BSKY_PLACEHOLDER = re.compile(r"\[contains quote post or other embedded content\]", re.I)
URL = re.compile(r"https?://\S+|www\.\S+")


def ensure_schema(conn):
    conn.executescript(SCHEMA)


def path(base_dir):
    return os.path.join(base_dir, "journalists.yaml")


def sync(conn, base_dir):
    """Copy journalists.yaml into the DB; drop people removed from the file."""
    ensure_schema(conn)
    people = load_yaml(path(base_dir), [])
    ids = []
    for p in people:
        ids.append(p["id"])
        conn.execute("""INSERT INTO journalists (id, data) VALUES (?,?)
                        ON CONFLICT(id) DO UPDATE SET data=excluded.data""", (p["id"], dumps(p)))
    conn.execute(f"DELETE FROM journalists WHERE id NOT IN ({','.join('?' * len(ids))})", ids)
    conn.execute(f"DELETE FROM posts WHERE journalist_id NOT IN ({','.join('?' * len(ids))})", ids)
    conn.commit()
    return len(people)


def feeds_for(p):
    out = []
    if p.get("bluesky"):
        out.append(("bluesky", f"https://bsky.app/profile/{p['bluesky'].lstrip('@')}/rss"))
    m = re.fullmatch(r"@?([^@\s]+)@([^@\s]+)", p.get("mastodon") or "")
    if m:
        out.append(("mastodon", f"https://{m.group(2)}/@{m.group(1)}.rss"))
    sub = substack_url(p.get("substack"))
    if sub:
        out.append(("substack", sub.rstrip("/") + "/feed"))
    return out


def substack_url(value):
    """'paulkrugman' -> https://paulkrugman.substack.com ; a custom domain or URL is kept."""
    v = (value or "").strip().rstrip("/")
    if not v:
        return None
    if v.startswith("http"):
        return v
    if "." in v:
        return "https://" + v
    return f"https://{v}.substack.com"


def fetch_posts(conn, cfg, getter=http_get, only=None):
    """Fetch recent posts for everyone (or the ids in `only`: those someone follows).
    Returns the number of new posts."""
    ensure_schema(conn)
    new = 0
    for row in conn.execute("SELECT * FROM journalists").fetchall():
        if only is not None and row["id"] not in only:
            continue
        p = json.loads(row["data"])
        errors = []
        for platform, url in feeds_for(p):
            try:
                parsed = feedparser.parse(getter(url, cfg["user_agent"]))
                if parsed.bozo and not parsed.entries:
                    raise ValueError(f"unreadable feed: {parsed.bozo_exception}")
                for e in parsed.entries[:40]:
                    link = e.get("link")
                    if not link:
                        continue
                    if platform == "substack":   # newsletter posts: headline, then the standfirst
                        text = clean_text(e.get("title"), 300)
                        sub = clean_text(e.get("summary") or e.get("description"), 300)
                        text = f"{text} — {sub}" if sub and not sub.startswith(text) else text
                    else:
                        text = clean_text(e.get("summary") or e.get("description") or e.get("title"), 1000)
                        text = BSKY_PLACEHOLDER.sub("", text).strip()
                    published = to_iso(e.get("published_parsed") or e.get("updated_parsed"))
                    if retention.too_old(cfg, "posts", published):
                        continue      # older than the retention window
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO posts (journalist_id, platform, url, text, published, fetched) "
                        "VALUES (?,?,?,?,?,?)",
                        (p["id"], platform, link, text, published, now()))
                    new += cur.rowcount
            except Exception as exc:  # one broken profile must not stop the others
                errors.append(f"{platform}: {str(exc)[:200]}")
        conn.execute("UPDATE journalists SET feed_status=?, feed_error=?, feed_checked=? WHERE id=?",
                     ("error" if errors else "ok", "; ".join(errors) or None, now(), p["id"]))
    conn.commit()
    return new


def talking_points(texts, topics, limit=12):
    """What someone is talking about: hashtags and frequent words in their recent posts,
    plus which of your tabs those posts fall under."""
    words, tags, tabs = Counter(), Counter(), Counter()
    for t in texts:
        t = URL.sub(" ", BSKY_PLACEHOLDER.sub(" ", t or "")).replace("’", "'")
        low = t.lower()
        tags.update(h.lower() for h in re.findall(r"#(\w{3,})", t or ""))
        seen = set()
        for w in re.findall(r"[a-zà-ÿ][a-zà-ÿ'-]{3,}", low):
            w = re.sub(r"^(?:[dljnsmtc]|qu)'", "", w.strip("'-"))   # d'un -> un, l'état -> état
            if len(w) > 3 and "'" not in w and w not in NOISE and w not in seen and not w.startswith("http"):
                seen.add(w)
                words[w] += 1          # counted once per post
        tabs.update(match_topics(t, topics))
    common = [w for w, n in words.most_common(limit * 2) if n >= 2][:limit]
    return {"words": common, "hashtags": [h for h, _ in tags.most_common(8)],
            "tabs": [t for t, _ in tabs.most_common()]}


def author_articles(conn, name, limit=20):
    """Articles in your feeds whose byline contains this person's name."""
    return conn.execute("SELECT * FROM articles WHERE author LIKE ? ORDER BY COALESCE(published, fetched) DESC "
                        "LIMIT ?", (f"%{name}%", limit)).fetchall()


# ---------------------------------------------------------------- find someone by name

JOURNO_WORDS = ("journalist", "reporter", "writer", "editor", "columnist", "correspondent", "author",
                "commentator", "broadcaster", "economist", "presenter", "anchor", "blogger", "essayist")


def _norm(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]+", "", t).strip()


def lookup(cfg, name, sources=None):
    """Find what can be found about a journalist from their name.

    Returns {"fields": {...}, "found": [(field, value, where)], "candidates": [...]}.
    Sources: Wikidata (employer, country, X, Mastodon, Bluesky, Substack, website),
    Bluesky's public directory (handle, bio) and Substack's profile search.
    Matches must have the same name; nothing is filled from a different person.
    """
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = cfg["user_agent"]
    want = _norm(name)
    fields, found = {"name": name}, []

    def put(k, v, where):
        if v and not fields.get(k):
            fields[k] = v
            found.append((k, v, where))

    # --- Wikidata
    try:
        hits = s.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbsearchentities", "search": name, "language": "en", "format": "json", "limit": 7},
            timeout=15).json().get("search", [])
        hit = next((h for h in hits if _norm(h.get("label")) == want
                    and any(w in (h.get("description") or "").lower() for w in JOURNO_WORDS)), None)
        if hit:
            ent = s.get(f"https://www.wikidata.org/wiki/Special:EntityData/{hit['id']}.json", timeout=15) \
                .json()["entities"][hit["id"]]
            claims = ent.get("claims", {})

            def vals(p, current_only=False):
                out = []
                for c in claims.get(p, []):
                    if current_only and "P582" in (c.get("qualifiers") or {}):
                        continue   # has an end date: a past employer
                    v = c["mainsnak"].get("datavalue", {}).get("value")
                    if v is not None:
                        out.append((v, c.get("rank")))
                out.sort(key=lambda t: t[1] != "preferred")
                return [v for v, _ in out]

            where = f"Wikidata {hit['id']}"
            fields["wikidata"] = hit["id"]
            put("role", (hit.get("description") or "").capitalize(), where)
            put("x", next(iter(vals("P2002")), None), where)
            put("mastodon", next(iter(vals("P4033")), None), where)
            put("bluesky", next(iter(vals("P12361")), None), where)
            put("substack", next(iter(vals("P13568")), None), where)
            put("website", next(iter(vals("P856")), None), where)
            ids = [v["id"] for v in vals("P108", current_only=True)] + [v["id"] for v in vals("P27")]
            labels = {}
            if ids:
                lab = s.get("https://www.wikidata.org/w/api.php", params={
                    "action": "wbgetentities", "ids": "|".join(ids[:20]), "props": "labels|claims",
                    "languages": "en|fr", "format": "json"}, timeout=15).json().get("entities", {})
                for i, e in lab.items():
                    lbl = (e.get("labels", {}).get("en") or e.get("labels", {}).get("fr") or {}).get("value")
                    iso = next((c["mainsnak"].get("datavalue", {}).get("value") for c in e.get("claims", {}).get("P297", [])), None)
                    labels[i] = (lbl, iso)
            employers = [labels[v["id"]][0] for v in vals("P108", current_only=True) if v["id"] in labels]
            fields["employers"] = employers   # Wikidata often lacks end dates, so these may include past jobs
            if len(employers) == 1:
                put("outlet_name", employers[0], where + " (only employer listed)")
            country = next((labels[v["id"]][1] for v in vals("P27") if v["id"] in labels and labels[v["id"]][1]), None)
            put("country", country, where)
    except Exception as exc:
        found.append(("error", f"Wikidata: {str(exc)[:120]}", ""))

    # --- check a Bluesky handle from Wikidata still exists (handles change)
    if fields.get("bluesky"):
        try:
            r = s.get("https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile",
                      params={"actor": fields["bluesky"]}, timeout=15)
            if r.status_code != 200:
                found.append(("bluesky", f"{fields.pop('bluesky')} (outdated, dropped)", "Wikidata, failed Bluesky check"))
        except Exception:
            pass

    # --- Bluesky public directory
    try:
        actors = s.get("https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors",
                       params={"q": name, "limit": 8}, timeout=15).json().get("actors", [])
        a = next((a for a in actors if _norm(a.get("displayName")) == want
                  and not a["handle"].endswith(".brid.gy") and a["handle"] != "handle.invalid"), None)
        if a:
            put("bluesky", a["handle"], "Bluesky directory (same display name)")
            bio = (a.get("description") or "").replace("\n", " ")
            if bio:
                fields["bio"] = bio[:300]
    except Exception as exc:
        found.append(("error", f"Bluesky: {str(exc)[:120]}", ""))

    # --- Substack profile search (an unofficial but public endpoint)
    try:
        res = s.get("https://substack.com/api/v1/profile/search", params={"query": name, "page": 0},
                    timeout=15).json().get("results", [])
        prof = next((r for r in res if _norm(r.get("name")) == want and r.get("primaryPublication")), None)
        if prof and not fields.get("substack"):
            pub = prof["primaryPublication"]
            sub = pub.get("custom_domain") if pub.get("custom_domain") and not pub.get("custom_domain_optional", True) \
                else pub.get("subdomain")
            # Same name is not enough (common names). Fill it in only if the Substack bio mentions
            # something we already know about this person; otherwise offer it as a possible match.
            bio = _norm(prof.get("bio"))
            known = [w for w in _norm(" ".join([fields.get("role", ""), fields.get("outlet_name", ""),
                                               " ".join(fields.get("employers", [])), fields.get("bio", "")])).split()
                     if len(w) > 4 and w not in {"american", "british", "french", "journalist", "writer", "author"}]
            if bio and any(w in bio for w in known):
                put("substack", sub, f"Substack profile @{prof.get('handle')}, bio matches ({prof.get('subscriberCountString') or 'subscribers not shown'})")
            else:
                fields["substack_possible"] = sub
                found.append(("substack", f"possible match: {sub} (not filled in: nothing confirms it is the same person)",
                              f"Substack @{prof.get('handle')}: {(prof.get('bio') or 'no bio')[:100]}"))
    except Exception as exc:
        found.append(("error", f"Substack: {str(exc)[:120]}", ""))

    # --- keep a Substack only if its feed actually has posts
    if fields.get("substack"):
        try:
            feed = feedparser.parse(s.get(substack_url(fields["substack"]) + "/feed", timeout=15).content)
            if feed.entries:
                fields["substack_latest"] = clean_text(feed.entries[0].get("title"), 140)
            else:
                found.append(("substack", f"{fields.pop('substack')} (no posts, dropped)", "feed check"))
        except Exception:
            found.append(("substack", f"{fields.pop('substack')} (feed unreachable, dropped)", "feed check"))

    # --- match an employer to one of your outlets
    if sources:
        for emp in ([fields.get("outlet_name")] if fields.get("outlet_name") else []) + fields.get("employers", []):
            on = _norm(emp).replace("the ", "")
            sid = next((sid for sid, src in sources.items()
                        if _norm(src["name"]).replace("the ", "") in (on, on.replace(" news", ""))), None)
            if sid:
                fields["outlet"] = sid
                found.append(("outlet", sources[sid]["name"], "employer matched to your sources"))
                break
    return {"fields": fields, "found": found}
