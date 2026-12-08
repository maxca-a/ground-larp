"""Loads the YAML files you edit (config, sources, datasets) and syncs them into the DB.

The YAML files are the source of truth for *your* curated knowledge (who owns what,
which ratings apply). The DB adds what the app learns on its own (articles,
auto-discovered outlets, feed health).
"""
import os
import re
from urllib.parse import quote_plus, urlparse

import yaml

from .db import dumps, now

DEFAULT_CONFIG = {
    "database": "newsdesk.db",
    "fetch_interval_minutes": 30,
    "user_agent": "newsdesk/0.1 (personal news reader)",
    "cluster_window_hours": 72,
    "image_lookup": True,
    "image_lookup_per_run": 80,
    "topics": {},
    # Outlets found by searches are only shown if their Lin et al. (2023) reliability score is
    # at least this. Your own sources.yaml outlets are always shown unless you exclude them.
    "min_reliability": 0.7,
    "discovery": {"queries": [], "language": "en-US", "country": "US"},
}


def load_yaml(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or default


def load_config(base_dir):
    """config.yaml, then config.local.yaml on top: settings for this machine only (e.g. the
    server's AI choices). config.local.yaml is not in git and never copied between machines;
    a section such as `ai:` is merged key by key, so it only needs the keys that differ."""
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_yaml(os.path.join(base_dir, "config.yaml"), {}))
    for key, value in load_yaml(os.path.join(base_dir, "config.local.yaml"), {}).items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key] = {**cfg[key], **value}
        else:
            cfg[key] = value
    cfg["base_dir"] = base_dir
    if not os.path.isabs(cfg["database"]):
        cfg["database"] = os.path.join(base_dir, cfg["database"])
    return cfg


def domain_of(url):
    """'https://www.bbc.co.uk/news/x' -> 'bbc.co.uk' (drops 'www.')."""
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def google_news_feed(query, cfg):
    """Google News RSS search URL. Items carry a <source> tag naming the real outlet,
    which is how discovery learns about outlets you have not listed."""
    d = cfg.get("discovery", {})
    lang, country = d.get("language", "en-US"), d.get("country", "US")
    return (f"https://news.google.com/rss/search?q={quote_plus(query)}"
            f"&hl={lang}&gl={country}&ceid={country}:{lang.split('-')[0]}")


def sync_sources(conn, base_dir, cfg):
    """Upsert every outlet in sources.yaml, plus its feeds and the discovery feeds."""
    sources = load_yaml(os.path.join(base_dir, "sources.yaml"), [])
    for s in sources:
        conn.execute(
            """INSERT INTO sources (id, name, homepage, country, domains, ownership, reliability,
                                    vetted, origin, first_seen, region, lean, language)
               VALUES (?,?,?,?,?,?,?,1,'registry',?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET name=excluded.name, homepage=excluded.homepage,
                 country=excluded.country, domains=excluded.domains, ownership=excluded.ownership,
                 reliability=excluded.reliability, vetted=1, origin='registry',
                 region=excluded.region, lean=excluded.lean, language=excluded.language""",
            (s["id"], s["name"], s.get("homepage"), s.get("country"),
             dumps(s.get("domains", [])), dumps(s.get("ownership", {})),
             dumps(s.get("reliability", [])), now(), s.get("region"), dumps(s.get("lean") or {}),
             s.get("language", "en")))
        for feed in s.get("feeds", []):
            url = feed if isinstance(feed, str) else feed["url"]
            label = None if isinstance(feed, str) else feed.get("label")
            conn.execute(
                """INSERT INTO feeds (url, source_id, kind, label) VALUES (?,?,'source',?)
                   ON CONFLICT(url) DO UPDATE SET source_id=excluded.source_id, label=excluded.label""",
                (url, s["id"], label))
        # A discovered outlet you later add to sources.yaml under a new id: move its
        # articles over and drop the stub, so one outlet never has two entries.
        for dom in s.get("domains", []):
            stub = conn.execute("SELECT id FROM sources WHERE id=? AND vetted=0", (dom,)).fetchone()
            if stub and stub["id"] != s["id"]:
                conn.execute("UPDATE articles SET source_id=? WHERE source_id=?", (s["id"], dom))
                conn.execute("UPDATE sources SET inclusion=? WHERE id=? AND inclusion='auto'",
                             (conn.execute("SELECT inclusion FROM sources WHERE id=?", (dom,)).fetchone()[0], s["id"]))
                conn.execute("DELETE FROM sources WHERE id=?", (dom,))
    # Feeds removed from sources.yaml stop being fetched.
    listed = {(f if isinstance(f, str) else f["url"]) for s in sources for f in s.get("feeds", [])}
    for row in conn.execute("SELECT url FROM feeds WHERE kind='source'").fetchall():
        if row["url"] not in listed:
            conn.execute("DELETE FROM feeds WHERE url=?", (row["url"],))
    # Outlets removed from sources.yaml keep their articles but go back to "unvetted".
    ids = [s["id"] for s in sources]
    conn.execute(f"UPDATE sources SET vetted=0, origin='discovered' WHERE vetted=1 "
                 f"AND id NOT IN ({','.join('?' * len(ids))})", ids)
    # Discovery searches: the general ones, plus one per tab that has a search.
    wanted = {google_news_feed(q, cfg): (f"Discovery: {q}", None)
              for q in cfg.get("discovery", {}).get("queries", []) or []}
    for name, query in topic_searches(cfg):
        wanted[google_news_feed(query, cfg)] = (f"Tab {name}: {query}", name)
    for url, (label, topic) in wanted.items():
        conn.execute(
            """INSERT INTO feeds (url, source_id, kind, label, topic) VALUES (?,NULL,'discovery',?,?)
               ON CONFLICT(url) DO UPDATE SET label=excluded.label, topic=excluded.topic""",
            (url, label, topic))
    for row in conn.execute("SELECT url FROM feeds WHERE kind='discovery'").fetchall():
        if row["url"] not in wanted:
            conn.execute("DELETE FROM feeds WHERE url=?", (row["url"],))
    conn.commit()
    return len(sources)


def topic_keywords(topics):
    """{tab: [keywords]} from config. A tab is either a plain keyword list or a mapping
    {keywords: [...], search: "google news query"}."""
    out = {}
    for name, spec in (topics or {}).items():
        out[name] = list((spec.get("keywords") if isinstance(spec, dict) else spec) or [])
    return out


def topic_searches(cfg):
    """[(tab, query)] for tabs that bring in their own news through a search."""
    out = []
    for name, spec in (cfg.get("topics") or {}).items():
        search = spec.get("search") if isinstance(spec, dict) else None
        for q in (search if isinstance(search, list) else [search] if search else []):
            out.append((name, q))
    return out


def retag_articles(conn, cfg):
    """Recompute every article's tabs after tabs or keywords change."""
    tab_feeds = dict(conn.execute("SELECT url, topic FROM feeds WHERE topic IS NOT NULL").fetchall())
    rows = conn.execute("SELECT id, title, summary, via_feed FROM articles").fetchall()
    for r in rows:
        tags = match_topics((r["title"] or "") + " " + (r["summary"] or ""), cfg.get("topics"))
        extra = tab_feeds.get(r["via_feed"])
        if extra and extra not in tags:
            tags.append(extra)
        conn.execute("UPDATE articles SET topics=? WHERE id=?", (dumps(tags), r["id"]))
    conn.commit()
    return len(rows)


DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.yaml")


def load_dashboard():
    """The Data page's built-in sections and series (newsdesk/dashboard.yaml, part of the code)."""
    return load_yaml(DASHBOARD, {"sections": [], "series": []})


def user_datasets(base_dir):
    items = load_yaml(os.path.join(base_dir, "datasets.yaml"), [])
    return items.get("series", []) if isinstance(items, dict) else items


def sync_datasets(conn, base_dir):
    """Register the built-in series and those in your datasets.yaml (numbers are fetched by data.py)."""
    items = load_dashboard().get("series", []) + user_datasets(base_dir)
    for d in items:
        spec = {k: v for k, v in d.items() if k not in ("id", "provider", "series", "country", "topics")}
        conn.execute(
            """INSERT INTO datasets (id, provider, series, country, topics, spec) VALUES (?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET provider=excluded.provider, series=excluded.series,
                 country=excluded.country, topics=excluded.topics, spec=excluded.spec""",
            (d["id"], d["provider"], str(d["series"]), d.get("country"), dumps(d.get("topics", [])), dumps(spec)))
    conn.commit()
    return len(items)


def match_topics(text, topics):
    """Return the names of topics whose keywords appear in text (whole-word, case-insensitive)."""
    hits = []
    low = (text or "").lower()
    for name, keywords in topic_keywords(topics).items():
        for kw in keywords:
            if re.search(r"(?<!\w)" + re.escape(kw.lower()) + r"(?!\w)", low):
                hits.append(name)
                break
    return hits
