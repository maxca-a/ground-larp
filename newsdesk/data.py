"""Official statistics with their provenance: who produced the numbers, how, and from where.

Providers:
  worldbank  World Bank Indicators API (no key). Indicator metadata includes the
             definition ("sourceNote") and the original producer ("sourceOrganization").
             Docs: https://datahelpdesk.worldbank.org/knowledgebase/articles/889392
  fred       FRED, St. Louis Fed (needs a free key in env var FRED_API_KEY). Series
             metadata includes units, frequency, seasonal adjustment and notes; FRED
             republishes data from the original agency (e.g. BLS, BEA), named in the notes.
             Docs: https://fred.stlouisfed.org/docs/api/fred/
"""
import os

import requests

from .db import now


def _get_json(url, params, user_agent):
    resp = requests.get(url, params=params, headers={"User-Agent": user_agent}, timeout=30)
    resp.raise_for_status()
    return resp.json(), resp.url  # resp.url = the exact URL including query string


def fetch_worldbank(ds, user_agent, get=_get_json):
    series, country = ds["series"], ds["country"] or "WLD"
    meta_json, _ = get(f"https://api.worldbank.org/v2/indicator/{series}",
                       {"format": "json"}, user_agent)
    meta = meta_json[1][0]
    data_json, api_url = get(f"https://api.worldbank.org/v2/country/{country}/indicator/{series}",
                             {"format": "json", "per_page": 100}, user_agent)
    rows = [(r["date"], r["value"]) for r in (data_json[1] or []) if r["value"] is not None]
    country_name = data_json[1][0]["country"]["value"] if data_json[1] else country
    return {
        "name": f"{meta['name']} — {country_name}",
        "units": meta["name"].split("(")[-1].rstrip(")") if "(" in meta["name"] else "",
        "source_org": meta.get("sourceOrganization") or "",
        "methodology": meta.get("sourceNote") or "",
        "api_url": api_url,
        "docs_url": f"https://data.worldbank.org/indicator/{series}?locations={country}",
        "rows": rows,
    }


def fetch_fred(ds, user_agent, get=_get_json):
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise RuntimeError("FRED_API_KEY is not set (free key: https://fred.stlouisfed.org/docs/api/api_key.html)")
    base = {"series_id": ds["series"], "api_key": key, "file_type": "json"}
    meta_json, _ = get("https://api.stlouisfed.org/fred/series", base, user_agent)
    m = meta_json["seriess"][0]
    obs_json, api_url = get("https://api.stlouisfed.org/fred/series/observations",
                            {**base, "sort_order": "desc", "limit": 120}, user_agent)
    rows = [(o["date"], float(o["value"])) for o in obs_json["observations"] if o["value"] != "."]
    return {
        "name": m["title"],
        "units": f"{m.get('units', '')}, {m.get('frequency', '')}, {m.get('seasonal_adjustment', '')}",
        "source_org": "FRED, Federal Reserve Bank of St. Louis (republishing; original agency in notes)",
        "methodology": m.get("notes") or "",
        "api_url": api_url.replace(key, "<FRED_API_KEY>"),  # never store your key
        "docs_url": f"https://fred.stlouisfed.org/series/{ds['series']}",
        "rows": rows,
    }


PROVIDERS = {"worldbank": fetch_worldbank, "fred": fetch_fred}


def refresh_datasets(conn, cfg, log=print, get=_get_json):
    for ds in conn.execute("SELECT * FROM datasets").fetchall():
        try:
            res = PROVIDERS[ds["provider"]](ds, cfg["user_agent"], get)
            conn.execute(
                """UPDATE datasets SET name=?, units=?, source_org=?, methodology=?, api_url=?,
                   docs_url=?, retrieved=?, last_error=NULL WHERE id=?""",
                (res["name"], res["units"], res["source_org"], res["methodology"], res["api_url"],
                 res["docs_url"], now(), ds["id"]))
            conn.executemany("INSERT OR REPLACE INTO observations (dataset_id, date, value) VALUES (?,?,?)",
                             [(ds["id"], d, v) for d, v in res["rows"]])
            log(f"  [ok]    {ds['id']}: {len(res['rows'])} observations")
        except Exception as exc:
            conn.execute("UPDATE datasets SET last_error=?, retrieved=? WHERE id=?",
                         (str(exc)[:500], now(), ds["id"]))
            log(f"  [error] {ds['id']}: {exc}")
        conn.commit()
