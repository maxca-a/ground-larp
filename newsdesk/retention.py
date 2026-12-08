"""Removes what is old enough not to matter, so the database stops growing without limit.

Runs once a day from the background loop (and `python -m newsdesk prune`). What is kept, in
days, is set under `retention:` in config.yaml or config.local.yaml; 0 means keep forever.

  articles     by publication date (fetch date when the feed gives none). Articles a claim
               cites, and saved ones, are kept. The fetcher also skips feed items already older
               than this, so a pruned article is never fetched back in as "new". 14 days is the
               longest any page looks back (the front page's widest window, the long-read list).
  posts        journalists' posts, by publication date (same skip on fetching)
  fulltext     full article texts (read again if needed); saved articles' texts are kept
  translations full texts translated into English (translated again if opened later)
  briefings    one per day
  story_briefs story summaries and cross-checks; also removed once their story has no articles
  searches     your saved searches
  long_reads   your "Read & cross-check" results
  reads        each profile's reading history (the "My news" page)

Data series (observations) are not pruned: each refresh replaces values by date, so they don't
grow. Deleting frees space inside the file; when a lot is free, the file is compacted (VACUUM).
"""
import time
from datetime import datetime, timedelta, timezone

DEFAULTS = {"articles": 14, "posts": 14, "fulltext": 14, "briefings": 14, "story_briefs": 14,
            "searches": 30, "long_reads": 30, "reads": 90, "translations": 14}

# table, date expression, extra condition
RULES = {
    "articles": ("articles", "COALESCE(published, fetched)",
                 "id NOT IN (SELECT article_id FROM claims WHERE article_id IS NOT NULL) "
                 "AND id NOT IN (SELECT article_id FROM saved WHERE article_id IS NOT NULL) "
                 "AND COALESCE(cluster_id, -1) NOT IN (SELECT cid FROM saved WHERE cid IS NOT NULL)"),
    "posts": ("posts", "COALESCE(published, fetched)", ""),
    "fulltext": ("fulltext_cache", "fetched", "url NOT IN (SELECT url FROM saved WHERE url IS NOT NULL)"),
    "briefings": ("briefings", "day", ""),
    "story_briefs": ("story_briefs", "built", "cid NOT IN (SELECT cid FROM saved WHERE cid IS NOT NULL)"),
    "searches": ("searches", "created", ""),
    "long_reads": ("longread_reads", "created", ""),
    "reads": ("reads", "at", ""),
    "translations": ("translations", "created", ""),
}


def days(cfg, key):
    value = (cfg.get("retention") or {}).get(key, DEFAULTS[key])
    return int(value or 0)


def cutoff(cfg, key):
    """ISO date/time before which `key` items are removed, or None to keep them forever."""
    n = days(cfg, key)
    if n <= 0:
        return None
    return (datetime.now(timezone.utc) - timedelta(days=n)).replace(microsecond=0).isoformat()


def too_old(cfg, key, published_iso):
    """For the fetchers: is a feed item already past the retention window?"""
    c = cutoff(cfg, key)
    return bool(c and published_iso and published_iso < c)


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def prune(conn, cfg, vacuum_ratio=0.2):
    """Delete what is past its retention. Returns {key: rows removed, 'vacuumed': bool}."""
    out = {}
    for key, (table, date_expr, extra) in RULES.items():
        c = cutoff(cfg, key)
        if not c or not _has_table(conn, table):
            continue
        if table == "briefings":
            c = c[:10]                                   # stored as a plain day
        where = f"{date_expr} < ?" + (f" AND {extra}" if extra else "")
        out[key] = conn.execute(f"DELETE FROM {table} WHERE {where}", (c,)).rowcount
    if _has_table(conn, "story_briefs"):                 # a story whose articles are all gone
        out["story_briefs"] = out.get("story_briefs", 0) + conn.execute(
            "DELETE FROM story_briefs WHERE cid NOT IN (SELECT DISTINCT cluster_id FROM articles "
            "WHERE cluster_id IS NOT NULL) AND cid NOT IN (SELECT cid FROM saved WHERE cid IS NOT NULL)").rowcount
    conn.commit()
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    out["vacuumed"] = False
    if pages and free / pages > vacuum_ratio:            # compact the file when a fifth is unused
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        out["vacuumed"] = True
    return out


def describe(result):
    parts = [f"{n} {k.replace('_', ' ')}" for k, n in result.items() if k != "vacuumed" and n]
    return ("removed " + ", ".join(parts) if parts else "nothing to remove") + \
        ("; database compacted" if result.get("vacuumed") else "")


class Daily:
    """Runs prune at most once a day (the background loop calls it every 30 minutes)."""

    def __init__(self):
        self.last = 0.0

    def __call__(self, conn, cfg, log=print):
        if time.time() - self.last < 24 * 3600:
            return None
        self.last = time.time()
        res = prune(conn, cfg)
        log(f"retention: {describe(res)}")
        return res
