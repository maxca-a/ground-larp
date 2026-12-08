"""Profiles: one per person using this newsdesk, picked on a "Who's reading?" screen and
remembered by a cookie in that person's browser. No passwords: the site is only reachable
on the home network.

Each profile keeps its own
  theme       the look (Sober, Dark, …)
  topics      its tabs, {name: {keywords: [...], search: "..."}}, in order
  inclusion   {outlet id: "include" | "exclude"}; outlets not listed follow the defaults
  following   journalist ids it follows (None = everyone in journalists.yaml)
and, in their own tables, its saved items (saved) and reading history (reads).

Shared by everyone: the outlets and their ratings (sources.yaml), the journalists' details
(journalists.yaml), the daily briefing, the long-read list, the Data page and subscriptions.

What the fetcher needs is the union: every profile's tabs (articles are tagged once, each page
shows only your tabs), outlets excluded by everyone are not fetched, and journalists nobody
follows are not checked.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from .db import now

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS saved (
    id INTEGER PRIMARY KEY, profile TEXT NOT NULL, kind TEXT NOT NULL,   -- story / article / longread
    article_id INTEGER, cid INTEGER, url TEXT, title TEXT, outlet TEXT, source_id TEXT,
    created TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_saved_profile ON saved(profile);
CREATE TABLE IF NOT EXISTS reads (
    id INTEGER PRIMARY KEY, profile TEXT NOT NULL, at TEXT NOT NULL,
    kind TEXT NOT NULL,             -- story (opened its page) / article (clicked through) / fulltext (read in the app)
    article_id INTEGER, cid INTEGER, source_id TEXT, url TEXT
);
CREATE INDEX IF NOT EXISTS idx_reads_profile ON reads(profile, at);
"""

COOKIE = "gl_profile"
THEMES = ("sober", "dark", "oldschool", "goofy", "cat", "candy")


def ensure(conn):
    conn.executescript(SCHEMA)


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:30] or "reader"


def load(conn, pid):
    if not pid:
        return None
    ensure(conn)
    row = conn.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
    if not row:
        return None
    d = json.loads(row["data"] or "{}")
    d.setdefault("theme", "sober")
    d.setdefault("topics", {})
    d.setdefault("inclusion", {})
    d.setdefault("following", None)
    return {"id": row["id"], "name": row["name"], "created": row["created"], **d}


def all_profiles(conn):
    ensure(conn)
    return [load(conn, r["id"]) for r in conn.execute("SELECT id FROM profiles ORDER BY created")]


def save(conn, p):
    data = {k: p[k] for k in ("theme", "topics", "inclusion", "following") if k in p}
    conn.execute("UPDATE profiles SET name=?, data=? WHERE id=?", (p["name"], json.dumps(data), p["id"]))
    conn.commit()


def create(conn, name, base_topics, copy_from=None):
    """A new profile. The very first one inherits the settings newsdesk had before profiles
    (config.yaml's tabs, the include/exclude choices); later ones copy a profile you pick,
    or start from config.yaml's tabs with default outlets and every journalist."""
    ensure(conn)
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("Type a name.")
    pid, n = slug(name), 2
    while conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
        pid, n = f"{slug(name)}-{n}", n + 1
    first = not conn.execute("SELECT 1 FROM profiles").fetchone()
    src = load(conn, copy_from) if copy_from else None
    if src:
        data = {"theme": src["theme"], "topics": src["topics"], "inclusion": src["inclusion"],
                "following": src["following"]}
    else:
        inclusion = {}
        if first:   # the choices made before profiles existed
            inclusion = {r["id"]: r["inclusion"] for r in conn.execute(
                "SELECT id, inclusion FROM sources WHERE inclusion IN ('include', 'exclude')")}
        data = {"theme": "sober", "topics": dict(base_topics or {}), "inclusion": inclusion, "following": None}
    conn.execute("INSERT INTO profiles (id, name, created, data) VALUES (?,?,?,?)",
                 (pid, name, now(), json.dumps(data)))
    conn.commit()
    return pid


def delete(conn, pid):
    ensure(conn)
    for t in ("profiles", "saved", "reads"):
        conn.execute(f"DELETE FROM {t} WHERE {'id' if t == 'profiles' else 'profile'}=?", (pid,))
    conn.commit()


# ---------------------------------------------------------------- what the fetcher needs

def union_topics(conn, base_topics):
    """Every profile's tabs together (config.yaml's when there are no profiles yet).
    Tabs with the same name merge their keywords and keep every search."""
    profs = all_profiles(conn)
    if not profs:
        return dict(base_topics or {})
    out = {}
    for p in profs:
        for name, spec in (p["topics"] or {}).items():
            kws = list((spec.get("keywords") if isinstance(spec, dict) else spec) or [])
            search = spec.get("search") if isinstance(spec, dict) else None
            cur = out.setdefault(name, {"keywords": [], "search": []})
            cur["keywords"] += [k for k in kws if k not in cur["keywords"]]
            if search and search not in cur["search"]:
                cur["search"].append(search)
    return out


def excluded_by_all(conn):
    """Outlets every profile has excluded: these are not fetched."""
    profs = all_profiles(conn)
    if not profs:
        return {r["id"] for r in conn.execute("SELECT id FROM sources WHERE inclusion='exclude'")}
    sets = [{sid for sid, v in p["inclusion"].items() if v == "exclude"} for p in profs]
    return set.intersection(*sets) if sets else set()


def followed_by_anyone(conn):
    """Journalist ids someone follows, or None when someone follows everyone."""
    out = set()
    for p in all_profiles(conn):
        if p["following"] is None:
            return None
        out |= set(p["following"])
    return out


# ---------------------------------------------------------------- saved items and reading history

def saved_keys(conn, pid):
    """{('story', cid), ('article', id), ('longread', url)} for quick "already saved?" checks."""
    ensure(conn)
    keys = set()
    for r in conn.execute("SELECT kind, article_id, cid, url FROM saved WHERE profile=?", (pid,)):
        keys.add((r["kind"], r["cid"] if r["kind"] == "story" else r["article_id"] if r["kind"] == "article" else r["url"]))
    return keys


def record_read(conn, pid, kind, article_id=None, cid=None, source_id=None, url=None):
    """One reading event. The same item read again within an hour counts once."""
    if not pid:
        return
    ensure(conn)
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
    dup = conn.execute("SELECT 1 FROM reads WHERE profile=? AND kind=? AND COALESCE(article_id,-1)=COALESCE(?,-1) "
                       "AND COALESCE(cid,-1)=COALESCE(?,-1) AND at > ?",
                       (pid, kind, article_id, cid, hour_ago)).fetchone()
    if dup:
        return
    conn.execute("INSERT INTO reads (profile, at, kind, article_id, cid, source_id, url) VALUES (?,?,?,?,?,?,?)",
                 (pid, now(), kind, article_id, cid, source_id, url))
    conn.commit()


# ---------------------------------------------------------------- a profile's tabs

def save_tab(p, original_name, name, keywords, search):
    """Create, rename or update one of the profile's tabs (same rules as config.yaml tabs)."""
    name = (name or "").strip().lower()
    if not name:
        raise ValueError("A tab needs a name.")
    if not re.fullmatch(r"[\w][\w &'-]*", name):
        raise ValueError("Tab names may use letters, digits, spaces, '&', apostrophes and dashes.")
    if not keywords and not search:
        raise ValueError("Give the tab some keywords, a search, or both.")
    topics = dict(p["topics"] or {})
    if name != original_name and name in topics:
        raise ValueError(f"There is already a tab called '{name}'.")
    spec = {"keywords": list(keywords)}
    if search:
        spec["search"] = search
    if original_name and original_name in topics and original_name != name:
        items = [(name, spec) if k == original_name else (k, v) for k, v in topics.items()]
        topics = dict(items)
    else:
        topics[name] = spec
    p["topics"] = topics
    return name


def delete_tab(p, name):
    p["topics"] = {k: v for k, v in (p["topics"] or {}).items() if k != name}


def move_tab(p, name, step):
    keys = list(p["topics"] or {})
    if name not in keys:
        return
    i = keys.index(name)
    j = max(0, min(len(keys) - 1, i + step))
    keys.insert(j, keys.pop(i))
    p["topics"] = {k: p["topics"][k] for k in keys}
