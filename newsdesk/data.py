"""Official statistics with their provenance: who produced the numbers, how, and from where.

Every series is fetched from the producer's own public API (no keys needed except FRED):

  worldbank  World Bank Indicators API (annual; definition and original producer included)
  eurostat   Eurostat dissemination API, JSON-stat (EU, euro area and member states)
  ecb        ECB Data Portal, SDMX CSV (policy rates, exchange rates, bond yields)
  bls        US Bureau of Labor Statistics public API v1 (CPI, jobs; 25 requests/day without a key)
  nyfed      Federal Reserve Bank of New York markets API (effective federal funds rate)
  treasury   US Treasury daily par yield curve rates (CSV, one file per year)
  oecd       OECD Data Explorer, SDMX CSV
  fred       FRED, St. Louis Fed (needs a free key in FRED_API_KEY)
  wikipolls  election polls from a Wikipedia "Opinion polling" page (see polls.py)
  spread     computed here: series `a` minus series `b`, on dates both have

A series is described in newsdesk/dashboard.yaml (the Data page's built-in charts) or in your
datasets.yaml. Text given there (name, units, source_org, methodology, docs_url) takes
precedence over what the API returns. `transform: yoy` turns an index into its % change on a
year earlier; `transform: diff` into its change on the previous period.
"""
import csv
import io
import json
import os
import time
from datetime import date, datetime, timedelta, timezone

import requests

from . import polls
from .db import now

STARTED_YEARS_AGO = 8


def _get_json(url, params, user_agent, method="GET", body=None, as_text=False):
    for attempt in range(3):              # data APIs return the odd 502/503: try again before giving up
        try:
            if method == "POST":
                resp = requests.post(url, json=body, headers={"User-Agent": user_agent}, timeout=40)
            else:
                resp = requests.get(url, params=params, headers={"User-Agent": user_agent}, timeout=40)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            resp.raise_for_status()
            return (resp.text if as_text else resp.json()), resp.url  # resp.url = the exact URL with its query
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def _start(spec, default_years=STARTED_YEARS_AGO):
    return str(spec.get("start") or date.today().year - default_years)


# ---------------------------------------------------------------- providers

def fetch_worldbank(ds, user_agent, get=_get_json):
    series, country = ds["series"], ds.get("country") or "WLD"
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


def fetch_eurostat(ds, user_agent, get=_get_json):
    """series: dataset code; params: dimension filters selecting exactly one series."""
    params = dict(ds.get("params") or {})
    params.setdefault("sinceTimePeriod", _start(ds))
    js, api_url = get(f"https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds['series']}",
                      params, user_agent)
    if js.get("error"):
        raise RuntimeError(f"Eurostat: {js['error']}")
    dims, sizes = js["id"], js["size"]
    if any(s != 1 for d, s in zip(dims, sizes) if d != "time"):
        raise RuntimeError(f"Eurostat filters select more than one series: {dict(zip(dims, sizes))}")
    times = js["dimension"]["time"]["category"]["index"]          # {'2026-11': 7, ...}
    vals = js.get("value") or {}
    rows = sorted((t, float(vals[str(i)])) for t, i in times.items() if str(i) in vals)
    geo = next(iter((js["dimension"].get("geo") or {}).get("category", {}).get("label", {}).values()), "")
    return {
        "name": f"{js.get('label', ds['series'])} — {geo}",
        "units": "",
        "source_org": "Eurostat, from the national statistical institutes",
        "methodology": "",
        "api_url": api_url,
        "docs_url": f"https://ec.europa.eu/eurostat/databrowser/view/{ds['series']}/default/table?lang=en",
        "rows": rows,
        "updated": js.get("updated"),
    }


def fetch_ecb(ds, user_agent, get=_get_json):
    """series: 'FLOW/KEY', e.g. 'EXR/D.USD.EUR.SP00.A'."""
    flow, key = ds["series"].split("/", 1)
    text, api_url = get(f"https://data-api.ecb.europa.eu/service/data/{flow}/{key}",
                        {"format": "csvdata", "startPeriod": _start(ds)}, user_agent, as_text=True)
    reader = list(csv.DictReader(io.StringIO(text)))
    if not reader:
        raise RuntimeError("ECB returned no observations")
    rows = [(r["TIME_PERIOD"], float(r["OBS_VALUE"])) for r in reader if r.get("OBS_VALUE") not in (None, "")]
    last = reader[-1]
    return {
        "name": last.get("TITLE") or ds["series"],
        "units": last.get("UNIT") or "",
        "source_org": "European Central Bank" + (f" ({last['SOURCE_AGENCY']})" if last.get("SOURCE_AGENCY") else ""),
        "methodology": " ".join(x for x in (last.get("TITLE_COMPL"), last.get("COMPILATION")) if x),
        "api_url": api_url,
        "docs_url": f"https://data.ecb.europa.eu/data/datasets/{flow}/{flow}.{key}",
        "rows": rows,
    }


def fetch_bls(ds, user_agent, get=_get_json):
    """series: BLS series id. API v1 (no key) returns at most 10 years per request."""
    end = date.today().year
    start = max(int(_start(ds)[:4]) - 1, end - 9)       # one more year, so a yoy change has a base
    url = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
    js, _ = get(url, None, user_agent, method="POST",
                body={"seriesid": [ds["series"]], "startyear": str(start), "endyear": str(end)})
    if js.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS: {js.get('status')} {' '.join(js.get('message') or [])[:300]}")
    data = js["Results"]["series"][0]["data"]
    rows = sorted((f"{o['year']}-{o['period'][1:]}", float(o["value"])) for o in data
                  if o["period"].startswith("M") and o["period"] != "M13" and o["value"] not in ("-", ""))
    return {
        "name": ds["series"], "units": "", "source_org": "US Bureau of Labor Statistics", "methodology": "",
        "api_url": f"{url} (POST seriesid={ds['series']}, startyear={start}, endyear={end})",
        "docs_url": f"https://data.bls.gov/timeseries/{ds['series']}",
        "rows": rows,
    }


def fetch_nyfed(ds, user_agent, get=_get_json):
    """series: rate type in the unsecured family, e.g. 'effr'."""
    kind = ds["series"].lower()
    js, api_url = get(f"https://markets.newyorkfed.org/api/rates/unsecured/{kind}/search.json",
                      {"startDate": f"{_start(ds, 3)}-01-01" if len(_start(ds, 3)) == 4 else _start(ds, 3),
                       "endDate": date.today().isoformat()}, user_agent)
    rows = sorted((r["effectiveDate"], float(r["percentRate"])) for r in js.get("refRates", [])
                  if r.get("percentRate") is not None)
    return {
        "name": f"{kind.upper()}", "units": "percent", "source_org": "Federal Reserve Bank of New York",
        "methodology": "", "api_url": api_url,
        "docs_url": f"https://www.newyorkfed.org/markets/reference-rates/{kind}", "rows": rows,
    }


def fetch_treasury(ds, user_agent, get=_get_json, last_date=None):
    """series: column of the daily par yield curve CSV, e.g. '10 Yr'. One file per year: only the
    years not stored yet (and the current one) are downloaded."""
    first = int(_start(ds, 3)[:4])
    if last_date:
        first = max(first, int(last_date[:4]))
    rows, api_url = [], ""
    for year in range(first, date.today().year + 1):
        text, api_url = get(
            f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all",
            {"type": "daily_treasury_yield_curve", "field_tdr_date_value": year, "page": "", "_format": "csv"},
            user_agent, as_text=True)
        for r in csv.DictReader(io.StringIO(text)):
            v = r.get(ds["series"])
            if v not in (None, ""):
                m, d, y = r["Date"].split("/")
                rows.append((f"{y}-{m}-{d}", float(v)))
    return {
        "name": f"Treasury par yield, {ds['series']}", "units": "percent", "source_org": "US Department of the Treasury",
        "methodology": "", "api_url": api_url,
        "docs_url": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve",
        "rows": sorted(rows),
    }


def fetch_oecd(ds, user_agent, get=_get_json):
    """series: 'AGENCY,DATAFLOW,/KEY' as in the OECD Data Explorer's API link."""
    flow, key = ds["series"].split("/", 1)
    text, api_url = get(f"https://sdmx.oecd.org/public/rest/data/{flow}/{key}",
                        {"startPeriod": _start(ds), "format": "csvfilewithlabels"}, user_agent, as_text=True)
    reader = list(csv.DictReader(io.StringIO(text)))
    if not reader:
        raise RuntimeError("OECD returned no observations")
    rows = sorted((r["TIME_PERIOD"], float(r["OBS_VALUE"])) for r in reader if r.get("OBS_VALUE"))
    return {
        "name": reader[-1].get("STRUCTURE_NAME") or ds["series"], "units": "", "source_org": "OECD",
        "methodology": "", "api_url": api_url,
        "docs_url": "https://data-explorer.oecd.org/", "rows": rows,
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


PROVIDERS = {"worldbank": fetch_worldbank, "eurostat": fetch_eurostat, "ecb": fetch_ecb, "bls": fetch_bls,
             "nyfed": fetch_nyfed, "treasury": fetch_treasury, "oecd": fetch_oecd, "fred": fetch_fred,
             "wikipolls": polls.fetch}

# How old (hours) a series may get before the background refresh fetches it again.
MAX_AGE = {"daily": 6, "monthly": 24, "quarterly": 24, "annual": 24 * 7, "polls": 6}


# ---------------------------------------------------------------- transforms

def _shift_period(p, back):
    """'2026-03' -> '2025-03' (back=12 months), '2026-Q3' -> '2025-Q3' (back=4 quarters)."""
    if "-Q" in p:
        y, q = p.split("-Q")
        n = int(y) * 4 + int(q) - 1 - back
        return f"{n // 4}-Q{n % 4 + 1}"
    y, m = p[:7].split("-")
    n = int(y) * 12 + int(m) - 1 - back
    return f"{n // 12}-{n % 12 + 1:02d}"


def transform(rows, how):
    if not how or not rows:
        return rows
    vals = dict(rows)
    out = []
    if how == "yoy":
        back = 4 if "-Q" in rows[0][0] else 12
        for p, v in rows:
            base = vals.get(_shift_period(p, back))
            if base:
                out.append((p, round((v / base - 1) * 100, 2)))
    elif how == "diff":
        for (_, a), (p, b) in zip(rows, rows[1:]):
            out.append((p, round(b - a, 3)))
    else:
        raise ValueError(f"unknown transform {how!r}")
    return out


# ---------------------------------------------------------------- refresh

def _spec(row):
    try:
        spec = json.loads(row["spec"] or "{}")
    except (ValueError, IndexError, KeyError):
        spec = {}
    return {"id": row["id"], "provider": row["provider"], "series": row["series"], "country": row["country"], **spec}


def max_age_hours(spec):
    return spec.get("max_age_hours") or MAX_AGE.get(spec.get("frequency"), 24)


def _store(conn, ds_id, res):
    conn.execute(
        """UPDATE datasets SET name=?, units=?, source_org=?, methodology=?, api_url=?,
           docs_url=?, retrieved=?, last_error=NULL, extra=? WHERE id=?""",
        (res["name"], res["units"], res["source_org"], res["methodology"], res["api_url"],
         res["docs_url"], now(), json.dumps(res["extra"]) if res.get("extra") is not None else None, ds_id))
    conn.executemany("INSERT OR REPLACE INTO observations (dataset_id, date, value) VALUES (?,?,?)",
                     [(ds_id, d, v) for d, v in res["rows"]])


def refresh_one(conn, row, cfg, get=_get_json):
    spec = _spec(row)
    if spec["provider"] == "spread":
        a, b = (dict((r["date"], r["value"]) for r in conn.execute(
            "SELECT date, value FROM observations WHERE dataset_id=?", (spec[k],))) for k in ("a", "b"))
        res = {"name": spec["id"], "units": "", "source_org": "", "methodology": "", "api_url": "",
               "docs_url": "", "rows": sorted((d, round(a[d] - b[d], 3)) for d in a.keys() & b.keys())}
    elif spec["provider"] == "treasury":
        last = conn.execute("SELECT MAX(date) FROM observations WHERE dataset_id=?", (spec["id"],)).fetchone()[0]
        res = fetch_treasury(spec, cfg["user_agent"], get, last_date=last)
    else:
        res = PROVIDERS[spec["provider"]](spec, cfg["user_agent"], get)
    res["rows"] = transform(res["rows"], spec.get("transform"))
    for k in ("name", "units", "source_org", "methodology", "docs_url"):   # your text first
        if spec.get(k):
            res[k] = spec[k].strip() if isinstance(spec[k], str) else spec[k]
    _store(conn, spec["id"], res)
    return len(res["rows"])


def refresh_datasets(conn, cfg, log=print, get=_get_json, only=None):
    rows = conn.execute("SELECT * FROM datasets").fetchall()
    if only is not None:
        rows = [r for r in rows if r["id"] in only]
    rows.sort(key=lambda r: r["provider"] == "spread")          # computed series last
    for ds in rows:
        try:
            n = refresh_one(conn, ds, cfg, get)
            log(f"  [ok]    {ds['id']}: {n} observations")
        except Exception as exc:
            conn.execute("UPDATE datasets SET last_error=?, retrieved=? WHERE id=?",
                         (str(exc)[:500], now(), ds["id"]))
            log(f"  [error] {ds['id']}: {exc}")
        conn.commit()


def refresh_due(conn, cfg, log=lambda *_: None, get=_get_json):
    """Refresh the series older than their max age (run by the background scheduler)."""
    t = datetime.now(timezone.utc)
    due = set()
    for r in conn.execute("SELECT * FROM datasets").fetchall():
        spec = _spec(r)
        try:
            age = t - datetime.fromisoformat(r["retrieved"]) if r["retrieved"] else None
        except ValueError:
            age = None
        # a failed attempt is retried after an hour, not at its full max age
        wait = timedelta(hours=1 if r["last_error"] else max_age_hours(spec))
        if age is None or age > wait:
            due.add(r["id"])
    for r in conn.execute("SELECT * FROM datasets WHERE provider='spread'").fetchall():
        spec = _spec(r)
        if due & {spec.get("a"), spec.get("b")}:
            due.add(r["id"])
    if due:
        refresh_datasets(conn, cfg, log=log, get=get, only=due)
    return due
