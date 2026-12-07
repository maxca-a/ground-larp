"""Small, dependency-free SVG charts rendered on the server.

Colours come from CSS custom properties (--series-1 … --series-6, --grid, --muted,
--ink), so every theme recolours the charts. Each mark carries a <title>, which the
browser shows on hover, and every chart comes with a table view (<details>).
"""
from html import escape
from markupsafe import Markup

W, H = 640, 240
PAD_L, PAD_R, PAD_T, PAD_B = 48, 16, 16, 34


def _fmt(v):
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e12:
        return f"{v/1e12:.1f}T"
    if a >= 1e9:
        return f"{v/1e9:.1f}B"
    if a >= 1e6:
        return f"{v/1e6:.1f}M"
    if a >= 1e4:
        return f"{v/1e3:.0f}k"
    if a >= 100:
        return f"{v:.0f}"
    return f"{v:.1f}"


def _tick(v, step):
    """Axis label with as many decimals as the step needs (1.05, not 1.0)."""
    if abs(v) >= 1e4:
        return _fmt(v)
    dec = len(f"{step:.4f}".rstrip("0").split(".")[1])
    return f"{v:.{dec}f}"


def _fmtv(v):
    """A value for a tooltip or table: more precision than an axis tick."""
    if v is None:
        return "—"
    return _fmt(v) if abs(v) >= 100 else f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else f"{v:.0f}"


def _nice_range(lo, hi):
    """Axis bounds and a round step giving about four to six gridlines."""
    import math
    if lo == hi:
        lo, hi = lo - 1, hi + 1
    lo = min(lo, 0) if lo >= 0 and lo < (hi - lo) * 0.6 else lo   # start at zero when it's close
    raw = (hi - lo) / 5
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def _table(headers, rows):
    head = "".join(f"<th>{escape(str(h))}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f'<details class="chart-table"><summary>Table view</summary><table><tr>{head}</tr>{body}</table></details>'


def line_chart(series, title, units="", note="", max_series=4, zero=False, show_title=True, legend=True):
    """series: [{'name': str, 'points': [(label, value), ...]}] with labels in time order.
    One axis only; up to `max_series` series (at most 6 colours). zero: draw the 0 line darker
    when the values cross it. Long series get no visible dots, only hover targets."""
    series = [s for s in series if s["points"]][:min(max_series, 6)]
    if not series:
        return Markup("")
    labels = sorted({p[0] for s in series for p in s["points"]})
    vals = [p[1] for s in series for p in s["points"] if p[1] is not None]
    lo, hi, step = _nice_range(min(vals), max(vals))
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def x(label):
        return PAD_L + (labels.index(label) / max(1, len(labels) - 1)) * pw

    def y(v):
        return PAD_T + ph - (v - lo) / (hi - lo) * ph

    out = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="{escape(title)}">']
    t = lo
    while t <= hi + 1e-9:
        out.append(f'<line x1="{PAD_L}" x2="{W-PAD_R}" y1="{y(t):.1f}" y2="{y(t):.1f}" class="grid"/>'
                   f'<text x="{PAD_L-6}" y="{y(t)+4:.1f}" class="tick" text-anchor="end">{_tick(t, step)}</text>')
        t += step
    if zero and lo < 0 < hi:
        out.append(f'<line x1="{PAD_L}" x2="{W-PAD_R}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="zero"/>')
    every = max(1, len(labels) // 6)
    last_i = len(labels) - 1
    for i, lab in enumerate(labels):
        if (i % every == 0 and last_i - i >= every * 0.7) or i == last_i:   # the last tick never collides
            out.append(f'<text x="{x(lab):.1f}" y="{H-12}" class="tick" text-anchor="middle">{escape(str(lab))}</text>')
    ends = []
    for i, s in enumerate(series):
        pts = [(x(lab), y(v), lab, v) for lab, v in s["points"] if v is not None]
        d = " ".join(f"{'M' if j == 0 else 'L'}{px:.1f},{py:.1f}" for j, (px, py, _, _) in enumerate(pts))
        cls = f"s{i+1}"
        out.append(f'<path d="{d}" class="line {cls}"/>')
        dense = len(pts) > 60
        for px, py, lab, v in pts:
            out.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{4 if dense else 9}" class="hit"><title>{escape(s["name"])} · {escape(str(lab))}: {_fmtv(v)} {escape(units)}</title></circle>'
                       + ("" if dense else f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.5" class="dot {cls}"/>'))
        if dense and pts:      # mark the latest value
            px, py, _, _ = pts[-1]
            out.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3" class="dot {cls}"/>')
        if len(series) > 1 and pts:   # direct label at the line's end (placed below, apart)
            px, py, _, _ = pts[-1]
            ends.append([py - 8, min(px, W - PAD_R - 4), s.get("label") or s["name"][:28]])
    ends.sort()
    for k in range(1, len(ends)):         # keep end labels at least 12px apart
        ends[k][0] = max(ends[k][0], ends[k - 1][0] + 12)
    shift = max(0, ends[-1][0] - (H - PAD_B - 2)) if ends else 0
    for ly, lx, text in ends:
        out.append(f'<text x="{lx:.1f}" y="{ly - shift:.1f}" class="dlabel" text-anchor="end">{escape(text)}</text>')
    out.append("</svg>")
    legend_html = ""
    if legend and len(series) > 1:
        legend_html = '<div class="legend">' + "".join(
            f'<span><i class="sw s{i+1}"></i>{escape(s["name"])}</span>' for i, s in enumerate(series)) + "</div>"
    rows = [[lab] + [next((_fmtv(v) for l2, v in s["points"] if l2 == lab), "—") for s in series] for lab in labels]
    table = _table(["", *[s["name"] for s in series]], rows)
    head = f'<b>{escape(title)}</b>' + (" · " if units else "") if show_title else ""
    cap = f'<figcaption>{head}{escape(units) if units else ""}{"<br>" + escape(note) if note else ""}</figcaption>'
    return Markup(f'<figure class="chartfig">{cap}{legend_html}{"".join(out)}{table}</figure>')


def bar_chart(items, title, units="", note="", max_items=10):
    """Horizontal bars. items: [(label, value)] or [(label, value, series_index)]."""
    items = [it for it in items if it[1] is not None][:max_items]
    if not items:
        return Markup("")
    row_h, label_w = 26, 190
    h = PAD_T + row_h * len(items) + 8
    top = max(v for _, v, *rest in items) or 1
    out = [f'<svg viewBox="0 0 {W} {h}" class="chart bars" role="img" aria-label="{escape(title)}">']
    for i, it in enumerate(items):
        label, v = it[0], it[1]
        s = it[2] if len(it) > 2 else 1
        yy = PAD_T + i * row_h
        bw = max(2, (W - label_w - 60) * v / top)
        out.append(f'<text x="{label_w-8}" y="{yy+16}" class="blabel" text-anchor="end">{escape(str(label)[:30])}</text>'
                   f'<rect x="{label_w}" y="{yy+5}" width="{bw:.1f}" height="16" rx="3" class="bar s{s}"><title>{escape(str(label))}: {_fmt(v)} {escape(units)}</title></rect>'
                   f'<text x="{label_w+bw+6:.1f}" y="{yy+17}" class="tick">{_fmt(v)}</text>')
    out.append("</svg>")
    cap = f'<figcaption><b>{escape(title)}</b>{" · " + escape(units) if units else ""}{"<br>" + escape(note) if note else ""}</figcaption>'
    return Markup(f'<figure class="chartfig">{cap}{"".join(out)}{_table(["", units or "value"], [[it[0], _fmt(it[1])] for it in items])}</figure>')


LEAN_ORDER = [("Left", "lean-l"), ("Lean left", "lean-ll"), ("Centre", "lean-c"),
              ("Lean right", "lean-lr"), ("Right", "lean-r"), ("No data", "lean-na")]


def lean_strip(counts, title, note=""):
    """One stacked 100% bar of outlets by lean band (diverging blue <-> red, grey centre)."""
    total = sum(counts.get(k, 0) for k, _ in LEAN_ORDER)
    if not total:
        return Markup("")
    x, parts, legend = 0.0, [], []
    for name, cls in LEAN_ORDER:
        n = counts.get(name, 0)
        if not n:
            continue
        w = (W - 2) * n / total
        parts.append(f'<rect x="{x+1:.1f}" y="4" width="{max(w-2, 1):.1f}" height="22" rx="3" class="{cls}"><title>{name}: {n} outlet{"s" if n != 1 else ""}</title></rect>')
        if w > 60:
            parts.append(f'<text x="{x + w/2:.1f}" y="19" class="seglabel" text-anchor="middle">{name} {n}</text>')
        legend.append(f'<span><i class="sw {cls}"></i>{name} ({n})</span>')
        x += w
    svg = f'<svg viewBox="0 0 {W} 30" class="chart strip" role="img" aria-label="{escape(title)}">{"".join(parts)}</svg>'
    cap = f'<figcaption><b>{escape(title)}</b>{"<br>" + escape(note) if note else ""}</figcaption>'
    return Markup(f'<figure class="chartfig">{cap}{svg}<div class="legend">{"".join(legend)}</div></figure>')
