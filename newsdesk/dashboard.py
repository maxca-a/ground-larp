"""Builds the Data page from newsdesk/dashboard.yaml and the stored series: charts, the latest
value of each series, and the source and method behind every number."""
import json
from datetime import date, timedelta

from . import charts, polls, registry


def _points(conn, did, since=None):
    q = "SELECT date, value FROM observations WHERE dataset_id=? AND value IS NOT NULL"
    args = [did]
    if since:
        q += " AND date >= ?"
        args.append(str(since))
    return [(r["date"], r["value"]) for r in conn.execute(q + " ORDER BY date", args)]


def _week(d):
    """Key of the week a date falls in: the date of that week's Friday."""
    return (d + timedelta(days=(4 - d.weekday()) % 7)).isoformat()


def _periods(start, end, how):
    """Every week (its Friday) or month ('YYYY-MM') from start to end, inclusive."""
    if how == "week":
        d, last = date.fromisoformat(_week(start)), date.fromisoformat(_week(end))
        while d <= last:
            yield d.isoformat()
            d += timedelta(days=7)
    else:
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            yield f"{y}-{m:02d}"
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def resample(points, how, until=None):
    """Last value of each week/month, on a regular grid, carried forward over gaps (a policy rate
    keeps its value until the next decision). until: extend the grid to this date."""
    if not points or how not in ("week", "month"):
        return points
    def key(d):
        return d[:7] if how == "month" else _week(date.fromisoformat(d[:10]))
    last = {}
    for d, v in points:
        last[key(d)] = v
    start = date.fromisoformat(points[0][0][:10] if len(points[0][0]) >= 10 else points[0][0][:7] + "-01")
    end = date.fromisoformat(points[-1][0][:10] if len(points[-1][0]) >= 10 else points[-1][0][:7] + "-01")
    if until and until > end:
        end = until
    out, val = [], None
    for k in _periods(start, end, how):
        val = last.get(k, val)
        if val is not None:
            out.append((k, val))
    return out


def _fmt(v, units=""):
    if v is None:
        return "—"
    if "dollars per euro" in units:
        return f"{v:.4f}"
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.2f}".rstrip("0").rstrip(".") if abs(v) < 10 else f"{v:.1f}"


def _spec(row):
    return json.loads(row["spec"] or "{}")


def tile(row, pts):
    """Latest value of a series, with the one before it."""
    if not pts:
        return {"id": row["id"], "name": row["name"] or _spec(row).get("name") or row["id"], "value": None,
                "error": row["last_error"]}
    (d, v) = pts[-1]
    prev = pts[-2] if len(pts) > 1 else None
    delta = None if prev is None else v - prev[1]
    return {"id": row["id"], "name": row["name"] or row["id"], "value": _fmt(v, row["units"] or ""), "date": d,
            "prev_date": prev[0] if prev else None,
            "delta": None if delta is None else (f"{delta:+.2f}" if abs(delta) < 10 else f"{delta:+,.0f}"),
            "dir": "flat" if not delta else ("up" if delta > 0 else "down"), "error": row["last_error"]}


def source(row):
    """Who made a series and how. Before its first download, the text from dashboard.yaml."""
    out = {k: row[k] for k in ("id", "name", "source_org", "methodology", "docs_url", "api_url", "retrieved",
                               "last_error", "units", "provider", "series")}
    spec = _spec(row)
    for k in ("name", "source_org", "methodology", "docs_url", "units"):
        if not out[k] and isinstance(spec.get(k), str):
            out[k] = spec[k].strip()
    return out


def econ_chart(conn, rows, ch):
    ids = [i for i in ch["series"] if i in rows]
    series, tiles, sources = [], [], []
    for i in ids:
        r = rows[i]
        spec = _spec(r)
        raw = _points(conn, i)
        tiles.append(tile(r, raw))
        sources.append(source(r))
        pts = [(d, v) for d, v in raw if not ch.get("since") or d >= str(ch["since"])]
        if ch.get("resample"):
            pts = resample(pts, ch["resample"], until=date.today() if spec.get("step") else None)
        series.append({"name": r["name"] or spec.get("name") or i, "label": spec.get("short"), "points": pts})
    svg = charts.line_chart(series, ch["title"], units=ch.get("units", ""), note=(ch.get("note") or "").strip(),
                            zero=True, show_title=False, legend=False)   # the tiles above are the key
    return {"kind": "line", "title": ch["title"], "units": ch.get("units", ""), "chart": svg, "tiles": tiles,
            "sources": sources, "empty": not any(s["points"] for s in series)}


def polls_chart(row, ch):
    if row is None:
        return {"kind": "polls", "title": "Polls", "empty": True, "sources": [], "tiles": []}
    extra = json.loads(row["extra"] or "null") or {}
    allp = polls.by_poll(extra.get("first", []))
    window = int(ch.get("window_days", 14))
    since = str(ch.get("since") or "")
    recent = [p for p in allp if p["end"] >= since] if since else allp
    tr = polls.trend(recent, window=window, since=since or None)
    # Candidates still polled: a point in the last week of the trend; ranked by that point.
    last_week = max((pts[-1][0] for pts in tr.values()), default="")
    current = sorted(((c, pts[-1][1]) for c, pts in tr.items() if pts[-1][0] == last_week), key=lambda cv: -cv[1])
    top = [c for c, _ in current[:int(ch.get("candidates", 6))]]
    svg = charts.line_chart([{"name": c, "points": tr[c]} for c in top],
                            f"First-round voting intentions, {window}-day average of polls",
                            units="%", max_series=len(top), show_title=True)
    h2h = polls.head_to_head(extra.get("second", {}))
    title = (row["name"] or "Polls").replace("Opinion polling for the ", "").replace("2027 French", "2027 French")
    return {"kind": "polls", "title": title, "chart": svg, "standings": current[:10], "top": top,
            "latest": allp[:12], "head_to_head": h2h, "n_polls": len(recent), "since": since,
            "first_date": recent[-1]["end"] if recent else None, "last_date": allp[0]["end"] if allp else None,
            "pollsters": sorted({p["pollster"] for p in recent}), "window": window,
            "sources": [source(row)], "tiles": [], "empty": not allp}


def build(conn, base_dir):
    """Sections of the Data page, then your own datasets.yaml series."""
    dash = registry.load_dashboard()
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM datasets")}
    sections = []
    for sec in dash.get("sections", []):
        cards = []
        for ch in sec.get("charts", []):
            if ch.get("kind") == "polls":
                cards.append(polls_chart(rows.get(ch["series"]), ch))
            else:
                cards.append(econ_chart(conn, rows, ch))
        sections.append({"title": sec["title"], "intro": (sec.get("intro") or "").strip(), "cards": cards})
    built_in = {s["id"] for s in dash.get("series", [])}
    mine = [d["id"] for d in registry.user_datasets(base_dir) if d["id"] not in built_in and d["id"] in rows]
    if mine:
        cards = [econ_chart(conn, rows, {"title": rows[i]["name"] or i, "series": [i], "units": rows[i]["units"] or ""})
                 for i in mine]
        sections.append({"title": "Your series", "intro": "From datasets.yaml in the project folder.", "cards": cards})
    return sections
