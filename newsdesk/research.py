"""Answering a question from public sources, each with its provenance.

For a query this gathers, in parallel:
  articles   your own stored articles + a Google News search (outlet ratings attached)
  experts    pieces from think tanks, universities and international bodies listed in
             experts.yaml (country, type, funding and a cited lean for each)
  background the Wikipedia summary for the best-matching article, with its picture
  pictures   freely licensed images from Wikimedia Commons, with author and licence
  numbers    World Bank indicators whose names match the query, for the countries the
             query names (or the world), each with the producer's definition/methodology

Nothing is invented: every item links to where it came from. An optional written
answer from Claude (ai.py) can be added on top, on request.
"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, quote_plus

import feedparser
import requests

from . import ratings
from .db import dumps, now
from .fetcher import STOPWORDS, clean_text, strip_outlet_suffix, to_iso
from .registry import domain_of, load_yaml

TIMEOUT = 15


def _session(cfg):
    s = requests.Session()
    s.headers["User-Agent"] = cfg["user_agent"]
    return s


def keywords(text, limit=8):
    words = re.findall(r"[a-zà-ÿ0-9][a-zà-ÿ0-9'-]+", (text or "").lower())
    seen, out = set(), []
    for w in words:
        w = w.strip("'-")
        if len(w) > 2 and w not in STOPWORDS and w not in seen:
            seen.add(w)
            out.append(w)
    return out[:limit]


# ---------------------------------------------------------------- articles

def local_articles(conn, query, srcs, limit=12):
    kws = keywords(query, 5)
    if not kws:
        return []
    where = " AND ".join("(LOWER(title) LIKE ? OR LOWER(COALESCE(summary,'')) LIKE ?)" for _ in kws)
    params = [p for k in kws for p in (f"%{k}%", f"%{k}%")]
    rows = conn.execute(f"SELECT * FROM articles WHERE {where} ORDER BY COALESCE(published, fetched) DESC LIMIT 200",
                        params).fetchall()
    rows = [r for r in rows if srcs.get(r["source_id"], {}).get("included")]
    return rows[:limit]


def google_news(cfg, query, lang="en-US", country="US", limit=15, session=None):
    """Google News RSS search. Each item names the real outlet in <source>."""
    s = session or _session(cfg)
    url = (f"https://news.google.com/rss/search?q={quote_plus(query)}"
           f"&hl={lang}&gl={country}&ceid={country}:{lang.split('-')[0]}")
    parsed = feedparser.parse(s.get(url, timeout=TIMEOUT).content)
    out = []
    for e in parsed.entries[:limit]:
        src = e.get("source") or {}
        dom = domain_of(src.get("href")) if src.get("href") else None
        out.append({
            "title": strip_outlet_suffix(clean_text(e.get("title"), 300), src.get("title")),
            "url": e.get("link"), "outlet": src.get("title") or dom, "domain": dom,
            "published": to_iso(e.get("published_parsed")),
            "scores": ratings.scores_for(cfg["base_dir"], [dom] if dom else []),
        })
    return out, url


# ---------------------------------------------------------------- experts

def experts_registry(base_dir):
    return load_yaml(os.path.join(base_dir, "experts.yaml"), [])


def expert_pieces(cfg, query, limit=12, session=None):
    """Search Google News within the domains of the organisations in experts.yaml."""
    orgs = experts_registry(cfg["base_dir"])
    by_domain = {d: o for o in orgs for d in o.get("domains", [])}
    if not by_domain:
        return []
    s = session or _session(cfg)
    domains = list(by_domain)
    groups = [domains[i:i + 8] for i in range(0, len(domains), 8)]

    def one(group):
        q = f"{query} (" + " OR ".join(f"site:{d}" for d in group) + ")"
        try:
            items, _ = google_news(cfg, q, limit=10, session=s)
            return items
        except Exception:
            return []

    items = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(one, groups):
            items += chunk
    kws = {_stem(k) for k in keywords(query, 10) if len(k) > 3}
    out, seen = [], set()
    for it in items:
        if kws and not kws & {_stem(w) for w in re.findall(r"[a-zà-ÿ]+", it["title"].lower())}:
            continue   # the OR'd site search is loose: keep pieces whose headline shares a keyword
        org = None
        for d, o in by_domain.items():
            if it["domain"] and (it["domain"] == d or it["domain"].endswith("." + d)):
                org = o
                break
        if not org or it["url"] in seen:
            continue
        seen.add(it["url"])
        out.append(dict(it, org=org))
    out.sort(key=lambda x: x["published"] or "", reverse=True)
    return out[:limit]


# ---------------------------------------------------------------- Wikipedia / Commons

def wikipedia(cfg, query, lang="en", session=None):
    s = session or _session(cfg)
    r = s.get(f"https://{lang}.wikipedia.org/w/api.php",
              params={"action": "query", "list": "search", "srsearch": query, "srlimit": 10,
                      "format": "json"}, timeout=TIMEOUT).json()
    hits = r.get("query", {}).get("search", [])
    # Pick the article whose title shares the most words with the query ("French" counts as "France").
    alias = {"french": "france", "american": "united", "british": "britain", "german": "germany",
             "indian": "india", "chinese": "china", "russian": "russia", "european": "europe"}
    kws = {_stem(alias.get(k, k)) for k in keywords(query, 10)}
    scored = [(len(kws & {_stem(w) for w in re.findall(r"[a-zà-ÿ]+", h["title"].lower())}), -i, h)
              for i, h in enumerate(hits)]
    scored = [t for t in scored if t[0] > 0]
    if not scored:
        return None
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    hits = [t[2] for t in scored]
    title = hits[0]["title"]
    summ = s.get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'))}",
                 timeout=TIMEOUT).json()
    return {
        "title": summ.get("title", title), "extract": summ.get("extract", ""),
        "description": summ.get("description", ""),
        "url": summ.get("content_urls", {}).get("desktop", {}).get("page",
                                                                    f"https://{lang}.wikipedia.org/wiki/{quote(title)}"),
        "image": (summ.get("originalimage") or summ.get("thumbnail") or {}).get("source"),
        "image_page": f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
        "others": [h["title"] for h in hits[1:]],
    }


def commons_images(cfg, query, limit=6, session=None):
    """Freely licensed pictures from Wikimedia Commons, with author and licence."""
    s = session or _session(cfg)
    r = s.get("https://commons.wikimedia.org/w/api.php", params={
        "action": "query", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": 6, "gsrlimit": limit * 2, "prop": "imageinfo",
        "iiprop": "url|extmetadata", "iiurlwidth": 640, "format": "json"}, timeout=TIMEOUT).json()
    pages = sorted(r.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    out = []
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})

        def m(key):
            return clean_text((meta.get(key) or {}).get("value", ""), 160)
        if not info.get("thumburl"):
            continue
        out.append({"thumb": info["thumburl"], "page": info.get("descriptionurl"),
                    "title": re.sub(r"^File:|\.\w+$", "", p.get("title", "")),
                    "author": m("Artist") or "unknown author", "license": m("LicenseShortName") or "see file page",
                    "date": m("DateTimeOriginal")[:10]})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- World Bank numbers

def _cache_dir(cfg):
    d = os.path.join(cfg["base_dir"], "cache")
    os.makedirs(d, exist_ok=True)
    return d


def _cached_json(cfg, name, url, params, max_age_days=30, session=None):
    path = os.path.join(_cache_dir(cfg), name)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_days * 86400:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    s = session or _session(cfg)
    data = s.get(url, params=params, timeout=60).json()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return data


def wb_indicators(cfg, session=None):
    """World Development Indicators (~1,500 series), cached for a month."""
    data = _cached_json(cfg, "wb_indicators.json", "https://api.worldbank.org/v2/indicator",
                        {"source": 2, "format": "json", "per_page": 3000}, session=session)
    return data[1] if isinstance(data, list) and len(data) > 1 else []


DEMONYMS = {"american": "USA", "us": "USA", "u.s.": "USA", "america": "USA", "french": "FRA", "german": "DEU",
            "british": "GBR", "uk": "GBR", "britain": "GBR", "england": "GBR", "chinese": "CHN", "russian": "RUS",
            "ukrainian": "UKR", "indian": "IND", "japanese": "JPN", "italian": "ITA", "spanish": "ESP",
            "israeli": "ISR", "iranian": "IRN", "brazilian": "BRA", "mexican": "MEX", "canadian": "CAN",
            "european": "EUU", "europe": "EUU", "eu": "EUU", "eurozone": "EMU", "euro": "EMU", "african": "SSF",
            "pakistani": "PAK", "turkish": "TUR", "korean": "KOR", "australian": "AUS", "nigerian": "NGA",
            "palestinian": "PSE", "gaza": "PSE", "saudi": "SAU", "polish": "POL", "dutch": "NLD", "swiss": "CHE"}


def wb_countries(cfg, session=None):
    data = _cached_json(cfg, "wb_countries.json", "https://api.worldbank.org/v2/country",
                        {"format": "json", "per_page": 400}, session=session)
    return data[1] if isinstance(data, list) and len(data) > 1 else []


def countries_in(cfg, text, session=None):
    low = " " + (text or "").lower() + " "
    found = []
    for c in wb_countries(cfg, session):
        name = c["name"].lower()
        if len(name) > 3 and re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", low):
            found.append(c["id"])
    for w, code in DEMONYMS.items():
        if re.search(r"(?<![a-z.])" + re.escape(w) + r"(?![a-z])", low) and code not in found:
            found.append(code)
    return found[:3]


def _stem(w):
    return w[:-1] if w.endswith("s") and len(w) > 4 else w


def match_indicators(cfg, query, limit=2, session=None):
    """Indicators whose name shares the most keywords with the query (simple, transparent)."""
    kws = {_stem(k) for k in keywords(query, 10) if len(k) > 3}
    if not kws:
        return []
    scored = []
    for ind in wb_indicators(cfg, session):
        name = ind.get("name", "")
        words = {_stem(w) for w in re.findall(r"[a-z]+", name.lower())}
        hit = len(kws & words)
        if hit:
            scored.append((hit, -len(name), ind))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [ind for _, _, ind in scored[:limit]]


def wb_series(cfg, indicator, countries, session=None):
    """Last ~25 years of an indicator for up to 3 countries, plus its methodology."""
    s = session or _session(cfg)
    codes = ";".join(countries or ["WLD"])
    url = f"https://api.worldbank.org/v2/country/{codes}/indicator/{indicator['id']}"
    resp = s.get(url, params={"format": "json", "per_page": 300, "date": "2000:2026"}, timeout=TIMEOUT)
    data = resp.json()
    rows = data[1] if isinstance(data, list) and len(data) > 1 and data[1] else []
    series = {}
    for r in rows:
        if r["value"] is None:
            continue
        series.setdefault(r["country"]["value"], []).append((r["date"], r["value"]))
    return {
        "id": indicator["id"], "name": indicator["name"],
        "source_org": indicator.get("sourceOrganization") or "World Bank",
        "methodology": indicator.get("sourceNote") or "",
        "api_url": resp.url,
        "docs_url": f"https://data.worldbank.org/indicator/{indicator['id']}",
        "series": [{"name": k, "points": sorted(v)} for k, v in series.items()],
    }


# ---------------------------------------------------------------- the whole thing

SCHEMA = """CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY, query TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL,
    answer TEXT
);"""


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(searches)")}
    if "answer" not in cols:
        conn.execute("ALTER TABLE searches ADD COLUMN answer TEXT")


def run(cfg, query, lang="en"):
    """Gather everything for a query. Each part fails on its own without stopping the rest."""
    s = _session(cfg)
    gl = {"en": ("en-US", "US"), "fr": ("fr", "FR")}.get(lang, ("en-US", "US"))
    jobs = {
        "news": lambda: google_news(cfg, query, gl[0], gl[1], 15, s)[0],
        "experts": lambda: expert_pieces(cfg, query, 12, s),
        "wiki": lambda: wikipedia(cfg, query, lang, s),
        "pictures": lambda: commons_images(cfg, query, 6, s),
        "indicators": lambda: match_indicators(cfg, query, 2, s),
        "countries": lambda: countries_in(cfg, query, s),
    }
    res, errors = {}, {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {k: pool.submit(f) for k, f in jobs.items()}
        for k, f in futs.items():
            try:
                res[k] = f.result()
            except Exception as exc:
                res[k] = [] if k != "wiki" else None
                errors[k] = str(exc)[:200]
    numbers = []
    for ind in res.get("indicators") or []:
        try:
            ser = wb_series(cfg, ind, res.get("countries") or ["WLD"], s)
            if ser["series"]:
                numbers.append(ser)
        except Exception as exc:
            errors["numbers"] = str(exc)[:200]
    res["numbers"] = numbers
    res["errors"] = errors
    res["query"] = query
    res["lang"] = lang
    res["created"] = now()
    res.pop("indicators", None)
    return res


def save(conn, query, result):
    ensure_schema(conn)
    cur = conn.execute("INSERT INTO searches (query, created, result) VALUES (?,?,?)",
                       (query, now(), dumps(result)))
    conn.commit()
    return cur.lastrowid
