"""Election polls from a Wikipedia "Opinion polling for …" page.

Wikipedia's editors list every published poll with its polling firm, fieldwork dates and
sample, and link each one to the pollster's own release. This module reads those tables
(through the MediaWiki API) and computes a plain running average: it is a summary of what the
polls say, not a forecast.
"""
import html
import re
from datetime import date, timedelta

API = "https://{lang}.wikipedia.org/w/api.php"
META_COLS = ("polling firm", "fieldwork", "sample", "abs", "lead", "others", "other", "undecided", "date",
             "publisher", "commissioner", "client", "margin", "ref")
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}

METHOD = ("Every poll comes from the Wikipedia page named below, where editors list each published poll "
          "with its polling firm, fieldwork dates and sample size and link it to the pollster's release. "
          "French election polls must also be filed with the Commission des sondages, which publishes "
          "each poll's methodology notice. When a poll tests several line-ups of candidates (scenarios), "
          "Ground Larp averages a candidate's score over the scenarios that include them. The trend line "
          "is, for each week, the plain average of every poll whose fieldwork ended in the {window} days "
          "before it; firms that poll often therefore count more. Most French polls are online quota "
          "samples of 1,000 to 2,000 adults registered to vote; with that size the margin of error is "
          "around ±2 to 3 points for a candidate near 20%. This is a summary of the polls, not a forecast.")


def _text(cell):
    cell = re.sub(r"<style.*?</style>|<sup.*?</sup>", "", cell, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cell))).strip()


def _grid(table_html):
    """Table rows as lists of cell texts, with rowspan/colspan expanded. Rows whose cells
    span much of the table (events such as 'Third debate') are returned as ('event', text)."""
    rows, pending = [], {}          # pending[col] = [rows_left, text]
    for tr in re.findall(r"<tr.*?</tr>", table_html, re.S):
        cells = re.findall(r"<t([hd])([^>]*)>(.*?)</t[hd]>", tr, re.S)
        out, col = [], 0
        wide = None
        queue = list(cells)
        while queue or col in pending:
            if col in pending:
                left, txt = pending[col]
                out.append(txt)
                if left <= 1:
                    del pending[col]
                else:
                    pending[col][0] = left - 1
                col += 1
                continue
            _, attrs, body = queue.pop(0)
            txt = _text(body)
            cs = int((re.search(r'colspan="(\d+)"', attrs) or [0, 1])[1])
            rs = int((re.search(r'rowspan="(\d+)"', attrs) or [0, 1])[1])
            if cs >= 5:
                wide = txt
            for k in range(cs):
                out.append(txt)
                if rs > 1:
                    pending[col + k] = [rs - 1, txt]
            col += cs
        rows.append(("event", wide) if wide else out)
    return rows


def end_date(fieldwork):
    """'27– 30 Nov 2026' / '28 Nov – 1 Dec 2026' / '30 Dec 2025 – 2 Jan 2026' -> date of the last day."""
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?\s+(\d{4})\s*$", fieldwork.strip())
    if not m or m.group(2).lower() not in MONTHS:
        return None
    try:
        return date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
    except ValueError:
        return None


def _num(s):
    s = s.replace("%", "").replace("<", "").replace(",", ".").strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_table(table_html):
    """-> [{'pollster','fieldwork','end','sample','scores': {candidate: value}}], one per scenario row."""
    rows = _grid(table_html)
    if not rows or rows[0][0] == "event":
        return []
    # Header: the leading rows before the first dated row; per column, the first non-empty text.
    n_head = 1
    while n_head < len(rows) and rows[n_head][0] != "event" and not any(end_date(c) for c in rows[n_head]):
        n_head += 1
    width = len(rows[0])
    header = [next((r[i] for r in rows[:n_head] if r[0] != "event" and i < len(r) and r[i]), "") for i in range(width)]
    header = [re.sub(r"\s+[A-Z]{2,6}$", "", h) for h in header]     # 'Philippe HOR' -> 'Philippe'
    cols = {}
    for i, h in enumerate(header):
        low = h.lower()
        if not h or any(low.startswith(m) for m in META_COLS):
            continue
        cols[i] = h
    idx = {k: next((i for i, h in enumerate(header) if h.lower().startswith(k)), None)
           for k in ("polling firm", "fieldwork", "sample")}
    if idx["polling firm"] is None or idx["fieldwork"] is None or not cols:
        return []
    out = []
    for r in rows[n_head:]:
        if r[0] == "event" or len(r) < len(header) or "election" in r[idx["polling firm"]].lower():
            continue          # events, and rows giving a past election's result
        end = end_date(r[idx["fieldwork"]])
        scores = {c: v for i, c in cols.items() if (v := _num(r[i])) is not None}
        if not end or not scores:
            continue
        sample = r[idx["sample"]].replace(",", "").replace(" ", "") if idx["sample"] is not None else ""
        out.append({"pollster": r[idx["polling firm"]], "fieldwork": r[idx["fieldwork"]], "end": end.isoformat(),
                    "sample": int(sample) if sample.isdigit() else None, "scores": scores})
    return out


def parse_page(page_html):
    """Tables grouped by section: {'first': [rows], 'second': {'A vs. B': [rows]}}.
    First round: tables under the 'First round' heading. Second round: tables under each
    'X vs. Y' heading of the 'Second round' section, except 'No longer candidates'."""
    first, second = [], {}
    h2 = h3 = h4 = ""
    for m in re.finditer(r"<h([234])[^>]*>(.*?)</h\1>|(<table class=\"wikitable.*?</table>)", page_html, re.S):
        if m.group(1):
            level, title = m.group(1), _text(m.group(2))
            if level == "2":
                h2, h3, h4 = title, "", ""
            elif level == "3":
                h3, h4 = title, ""
            else:
                h4 = title
            continue
        if h2 == "First round":
            first += parse_table(m.group(3))
        elif h2 == "Second round" and " vs" in h3 and not h4:
            second.setdefault(h3, []).extend(parse_table(m.group(3)))
    return {"first": first, "second": second}


def by_poll(rows):
    """Merge scenario rows of the same poll: each candidate's score averaged over the scenarios
    that include them. Also keeps each candidate's min-max range."""
    polls = {}
    for r in rows:
        key = (r["pollster"], r["end"])
        p = polls.setdefault(key, {"pollster": r["pollster"], "fieldwork": r["fieldwork"], "end": r["end"],
                                   "sample": r["sample"], "_all": {}, "scenarios": 0})
        p["scenarios"] += 1
        for c, v in r["scores"].items():
            p["_all"].setdefault(c, []).append(v)
    out = []
    for p in polls.values():
        allv = p.pop("_all")
        p["scores"] = {c: round(sum(v) / len(v), 2) for c, v in allv.items()}
        p["range"] = {c: [min(v), max(v)] for c, v in allv.items() if min(v) != max(v)}
        out.append(p)
    return sorted(out, key=lambda p: p["end"], reverse=True)


def trend(polls, window=14, since=None, step=7):
    """{candidate: [(date_iso, average)]}: points every `step` days, ending on the latest poll;
    each is the mean of the polls whose fieldwork ended in the `window` days up to it."""
    if not polls:
        return {}
    ends = sorted(date.fromisoformat(p["end"]) for p in polls)
    first = max(ends[0], date.fromisoformat(since)) if since else ends[0]
    last = ends[-1]
    points, d = [], last
    while True:
        points.append(d)
        d -= timedelta(days=step)
        if d < first + timedelta(days=window - 1):
            break
    out = {}
    for d in reversed(points):
        lo = d - timedelta(days=window)
        sums = {}
        for p in polls:
            if lo < date.fromisoformat(p["end"]) <= d:
                for c, v in p["scores"].items():
                    sums.setdefault(c, []).append(v)
        for c, v in sums.items():
            out.setdefault(c, []).append((d.isoformat(), round(sum(v) / len(v), 1)))
    return out


def head_to_head(second, days=45):
    """Average of each second-round pairing's polls whose fieldwork ended in the last `days`
    days before that pairing's latest poll."""
    out = []
    for title, rows in second.items():
        polls = by_poll(rows)
        if not polls:
            continue
        latest = date.fromisoformat(polls[0]["end"])
        recent = [p for p in polls if (latest - date.fromisoformat(p["end"])).days <= days]
        cands = {}
        for p in recent:
            for c, v in p["scores"].items():
                cands.setdefault(c, []).append(v)
        avg = sorted(((c, round(sum(v) / len(v), 1)) for c, v in cands.items()), key=lambda cv: -cv[1])[:2]
        if len(avg) == 2:
            out.append({"title": title, "a": avg[0], "b": avg[1], "n": len(recent), "latest": polls[0]["end"],
                        "first": recent[-1]["end"]})
    return sorted(out, key=lambda h: (h["latest"], h["n"]), reverse=True)   # most recently polled first


def fetch(spec, user_agent, get):
    """Provider for data.py: reads the page and stores the parsed polls (no observations)."""
    lang, page = spec.get("lang", "en"), spec["series"]
    js, api_url = get(API.format(lang=lang), {"action": "parse", "page": page, "prop": "text|revid",
                                              "format": "json", "formatversion": 2}, user_agent)
    parsed = parse_page(js["parse"]["text"])
    window = int(spec.get("window_days", 14))
    return {
        "name": js["parse"].get("title") or page.replace("_", " "),
        "units": "% of voting intentions, first round",
        "source_org": "Polling firms (each poll linked on the page), compiled by Wikipedia editors",
        "methodology": METHOD.format(window=window),
        "api_url": api_url,
        "docs_url": f"https://{lang}.wikipedia.org/wiki/{page}",
        "rows": [],
        "extra": {"first": parsed["first"], "second": parsed["second"], "revid": js["parse"].get("revid")},
    }
