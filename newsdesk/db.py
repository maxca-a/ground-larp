"""SQLite storage: schema and small helpers.

Everything lives in one file (newsdesk.db by default) so the app has no server
dependencies. JSON columns hold structured fields (ownership, ratings, lists).
"""
import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id          TEXT PRIMARY KEY,          -- slug, e.g. 'bbc-news' or a bare domain for discovered outlets
    name        TEXT NOT NULL,
    homepage    TEXT,
    country     TEXT,
    domains     TEXT NOT NULL DEFAULT '[]',  -- JSON list of domains that belong to this outlet
    ownership   TEXT NOT NULL DEFAULT '{}',  -- JSON: owner, parent, type, funding, citations, checked_on
    reliability TEXT NOT NULL DEFAULT '[]',  -- JSON list of ratings, each with rater, rating, url, status
    vetted      INTEGER NOT NULL DEFAULT 1,  -- 1 = in sources.yaml, 0 = auto-discovered, not reviewed
    region      TEXT,
    lean        TEXT NOT NULL DEFAULT '{}',  -- JSON: a cited lean rating entered in sources.yaml
    inclusion   TEXT NOT NULL DEFAULT 'auto', -- auto / include / exclude (your choice, kept in the DB)
    origin      TEXT NOT NULL DEFAULT 'registry',
    first_seen  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feeds (
    url          TEXT PRIMARY KEY,
    source_id    TEXT,                     -- NULL for discovery feeds (they carry many outlets)
    kind         TEXT NOT NULL,            -- 'source' or 'discovery'
    label        TEXT,
    topic        TEXT,                     -- tab whose search this is: its articles get that tab
    last_fetched TEXT,
    last_status  TEXT,                     -- 'ok' / 'error'
    last_error   TEXT,
    item_count   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS articles (
    id           INTEGER PRIMARY KEY,
    url          TEXT UNIQUE NOT NULL,
    title        TEXT NOT NULL,
    summary      TEXT,
    author       TEXT,
    published    TEXT,
    fetched      TEXT NOT NULL,
    source_id    TEXT NOT NULL REFERENCES sources(id),
    via_feed     TEXT,                     -- which feed we found it through (provenance)
    topics       TEXT NOT NULL DEFAULT '[]',
    cluster_id   INTEGER,                  -- id of the first article in the same story
    title_tokens TEXT,
    image        TEXT,                     -- picture URL from the feed, or the page's og:image
    image_checked INTEGER NOT NULL DEFAULT 0  -- 1 once we've looked on the article page
);
CREATE INDEX IF NOT EXISTS idx_articles_cluster ON articles(cluster_id);
CREATE INDEX IF NOT EXISTS idx_articles_fetched ON articles(fetched);
CREATE TABLE IF NOT EXISTS claims (
    id         INTEGER PRIMARY KEY,
    article_id INTEGER REFERENCES articles(id),
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'unverified',  -- unverified / supported / disputed / false / mixed
    notes      TEXT,
    created    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY,
    claim_id    INTEGER NOT NULL REFERENCES claims(id),
    title       TEXT NOT NULL,
    publisher   TEXT,                       -- who produced the data/document
    url         TEXT,
    methodology TEXT,                       -- how the data was obtained
    finding     TEXT,                       -- what it shows, in your words
    stance      TEXT NOT NULL DEFAULT 'context',  -- supports / contradicts / context
    dataset_id  TEXT REFERENCES datasets(id),
    retrieved   TEXT,
    created     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS datasets (
    id          TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,              -- 'worldbank' or 'fred'
    series      TEXT NOT NULL,
    country     TEXT,
    name        TEXT,
    units       TEXT,
    source_org  TEXT,                       -- the agency that originally produced the numbers
    methodology TEXT,                       -- definition / methodology text from the provider
    api_url     TEXT,                       -- exact URL the numbers were pulled from
    docs_url    TEXT,                       -- human-readable page for the series
    topics      TEXT NOT NULL DEFAULT '[]',
    retrieved   TEXT,
    last_error  TEXT
);
CREATE TABLE IF NOT EXISTS observations (
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    date       TEXT NOT NULL,
    value      REAL,
    PRIMARY KEY (dataset_id, date)
);
"""


def now() -> str:
    """Current UTC time as an ISO-8601 string (seconds precision)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: str) -> sqlite3.Connection:
    """Open the database, create tables if missing, return rows as dict-like objects."""
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # lets the web UI read while the fetcher writes
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    from . import fulltext, profiles, translate   # their tables: profiles, saved items, reads, full texts
    conn.executescript(profiles.SCHEMA + fulltext.SCHEMA + translate.SCHEMA)
    conn.execute("DROP TABLE IF EXISTS smry_cache")   # smry was removed; its cache is not used
    migrate(conn)
    return conn


def migrate(conn):
    """Add columns introduced after a database was first created."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(articles)")}
    for col, ddl in (("image", "TEXT"), ("image_checked", "INTEGER NOT NULL DEFAULT 0"),
                     ("title_orig", "TEXT"), ("summary_orig", "TEXT")):   # before translation
        if col not in have:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {col} {ddl}")
    have = {r["name"] for r in conn.execute("PRAGMA table_info(sources)")}
    for col, ddl in (("region", "TEXT"), ("lean", "TEXT NOT NULL DEFAULT '{}'"),
                     ("inclusion", "TEXT NOT NULL DEFAULT 'auto'"), ("language", "TEXT")):
        if col not in have:
            conn.execute(f"ALTER TABLE sources ADD COLUMN {col} {ddl}")
    have = {r["name"] for r in conn.execute("PRAGMA table_info(datasets)")}
    for col in ("spec", "extra"):      # spec: the series' settings (JSON); extra: e.g. parsed polls
        if col not in have:
            conn.execute(f"ALTER TABLE datasets ADD COLUMN {col} TEXT")
    if "topic" not in {r["name"] for r in conn.execute("PRAGMA table_info(feeds)")}:
        conn.execute("ALTER TABLE feeds ADD COLUMN topic TEXT")
    conn.commit()


def loads(value, default):
    """Decode a JSON column, falling back to a default for NULL/empty."""
    if not value:
        return default
    return json.loads(value)


def dumps(value) -> str:
    # default=str: YAML turns 2026-12-04 into a date object; store it as text
    return json.dumps(value, ensure_ascii=False, default=str)
