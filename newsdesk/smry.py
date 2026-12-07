"""Full article text through smry (https://smry.ai), for Claude to write the briefing from.

smry's API does not write summaries; it returns an article's clean text (`/v1/articles/read`,
capped at a token budget). Ground Larp gives that text to Claude, which writes the briefing
in its own words. The text itself is never shown on the page.

Rules kept here:
- Your personal key comes from SMRY_API_KEY (the .env file); it is never logged or stored.
- Each text is cached in the database, so a rewrite does not spend your daily quota again.
- The free plan allows 10 fresh reads a minute and 100 a day: reads are paced and capped.
"""
import os
import time

import requests

from .db import now

API = "https://api.smry.ai/v1/articles/read"

# Outlets whose articles are (mostly) behind a paywall: never sent to smry.
DEFAULT_SKIP = {"economist", "financial-times", "nytimes", "le-monde", "mediapart", "wsj.com", "bloomberg.com",
                "washingtonpost.com", "monde-diplomatique", "alternatives-economiques", "the-hindu",
                "indian-express", "japan-times", "der-spiegel", "el-pais", "the-diplomat", "newyorker.com",
                "theatlantic.com", "ft.com", "new-yorker", "lesechos.fr", "lefigaro.fr", "telegraph.co.uk", "thetimes.co.uk"}

SCHEMA = """CREATE TABLE IF NOT EXISTS smry_cache (
    url TEXT PRIMARY KEY, fetched TEXT NOT NULL, title TEXT, publisher TEXT, text TEXT, tokens INTEGER, error TEXT
);"""

_last_fresh = [0.0]


def key():
    return os.environ.get("SMRY_API_KEY", "").strip()


def enabled(cfg):
    return bool(key()) and (cfg.get("smry") or {}).get("enabled", True)


def skip_ids(cfg):
    return DEFAULT_SKIP | set((cfg.get("smry") or {}).get("skip") or [])


def usable(url, source_id, cfg):
    if not url or "news.google.com" in url:
        return False
    return source_id not in skip_ids(cfg)


def read(conn, cfg, url, max_tokens=2000):
    """Article text for `url` (cached). Returns {'text', 'title', 'publisher', 'tokens'} or {'error'}."""
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT * FROM smry_cache WHERE url=?", (url,)).fetchone()
    if row and row["text"]:
        return {"text": row["text"], "title": row["title"], "publisher": row["publisher"],
                "tokens": row["tokens"], "cached": True}
    # pace fresh reads: the free plan allows 10 a minute
    wait = 6.5 - (time.time() - _last_fresh[0])
    if wait > 0:
        time.sleep(wait)
    _last_fresh[0] = time.time()
    try:
        resp = requests.post(API, json={"url": url, "maxTokens": max_tokens}, timeout=60,
                             headers={"Authorization": f"Bearer {key()}", "User-Agent": cfg["user_agent"]})
        if resp.status_code == 429:
            return {"error": "smry rate limit reached"}
        if resp.status_code in (401, 403):
            return {"error": "smry rejected the API key"}
        resp.raise_for_status()
        d = resp.json()
    except Exception as exc:
        err = str(exc)[:200]
        conn.execute("INSERT OR REPLACE INTO smry_cache (url, fetched, error) VALUES (?,?,?)", (url, now(), err))
        conn.commit()
        return {"error": err}
    text = (d.get("text") or "").strip()
    if not text or d.get("contentQuality") in ("empty", "blocked"):
        return {"error": f"no readable text ({d.get('contentQuality')})"}
    conn.execute("INSERT OR REPLACE INTO smry_cache (url, fetched, title, publisher, text, tokens) VALUES (?,?,?,?,?,?)",
                 (url, now(), d.get("title"), d.get("publisher"), text, d.get("tokensReturned")))
    conn.commit()
    return {"text": text, "title": d.get("title"), "publisher": d.get("publisher"),
            "tokens": d.get("tokensReturned"), "cached": False}


def enrich(conn, cfg, b, srcs, max_articles=24, max_tokens=2000, log=lambda *_: None):
    """For each briefing story, read one free-to-read article of its coverage through smry.
    Adds story['article'] = {source_id, url, title, tokens} and returns {cid: text}."""
    texts, used = {}, 0
    for key_ in ("world", "usa", "europe"):
        for c in b["sections"].get(key_, [])[:7]:
            if used >= max_articles:
                break
            for sid, url in c.get("candidates", []):
                if not usable(url, sid, cfg):
                    continue
                r = read(conn, cfg, url, max_tokens)
                if r.get("error"):
                    log(f"smry: {url}: {r['error']}")
                    if "rate limit" in r["error"] or "API key" in r["error"]:
                        return texts
                    continue
                texts[c["cid"]] = r["text"]
                c["article"] = {"source_id": sid, "url": url, "title": r.get("title"), "tokens": r.get("tokens")}
                used += 1
                break
    lr = b.get("long_read")
    if lr and lr.get("piece") and usable(lr["piece"]["url"], lr["piece"].get("source_id"), cfg):
        r = read(conn, cfg, lr["piece"]["url"], 8000)
        if not r.get("error"):
            lr["piece_text"] = True
            texts["long_read"] = r["text"]
    return texts
