"""The "My news" page: what one reader has been reading, set against what was published, and
the blindspots that follow from the comparison.

Reading = the reader's own history (profiles.reads): stories opened, links to outlets clicked,
full texts read in the app. It is kept for 90 days and only shown to that profile.
"Published" = every story in the reader's included outlets over the same period (articles are
kept for 14 days, so the comparison covers at most the last 14).
"""
from collections import Counter
from datetime import datetime, timedelta, timezone

from markupsafe import Markup, escape

from . import places
from .db import loads

LEANS = ["Left", "Lean left", "Centre", "Lean right", "Right"]


def lean_of(src):
    """An outlet's lean as one of LEANS (Robertson et al. audience score first, then the rating
    you entered), or None."""
    if not src:
        return None
    band = ((src.get("scores") or {}).get("lean") or {}).get("band")
    if band:
        return band["label"]
    text = ((src.get("lean_manual") or {}).get("rating") or "").lower()
    if not text:
        return None
    if "centre-left" in text or "center-left" in text or "lean left" in text:
        return "Lean left"
    if "centre-right" in text or "center-right" in text or "lean right" in text:
        return "Lean right"
    if "left" in text:
        return "Left"
    if "right" in text:
        return "Right"
    if "centre" in text or "center" in text:
        return "Centre"
    return None


def _side(lean):
    return "left" if lean in ("Left", "Lean left") else "right" if lean in ("Lean right", "Right") else "centre"


def _pct(n, total):
    return round(100 * n / total) if total else 0


def build(conn, cfg, p, srcs, days=30):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    reads = conn.execute("SELECT * FROM reads WHERE profile=? AND at >= ? ORDER BY at DESC", (p["id"], since)).fetchall()
    window = min(days, 14)
    base_since = (datetime.now(timezone.utc) - timedelta(days=window)).replace(microsecond=0).isoformat()
    arts = [a for a in conn.execute("SELECT id, cluster_id, source_id, title, topics, published, fetched, url "
                                    "FROM articles WHERE fetched >= ?", (base_since,))
            if (srcs.get(a["source_id"]) or {}).get("included")]
    stories = {}
    for a in arts:
        st = stories.setdefault(a["cluster_id"] or a["id"], {"cid": a["cluster_id"] or a["id"], "title": a["title"],
                                                          "outlets": set(), "topics": set(), "when": a["published"] or a["fetched"]})
        st["outlets"].add(a["source_id"])
        st["topics"].update(loads(a["topics"], []))
        st["when"] = max(st["when"] or "", a["published"] or a["fetched"] or "")
    for st in stories.values():
        st["regions"] = places.regions_in(st["title"])
        st["n"] = len(st["outlets"])

    # ---- what you read
    read_cids = {r["cid"] for r in reads if r["cid"]}
    read_outlets = Counter(r["source_id"] for r in reads if r["source_id"] and r["kind"] in ("article", "fulltext"))
    titles = {}
    if read_cids:
        q = ",".join("?" * len(read_cids))
        for row in conn.execute(f"SELECT cluster_id, title FROM articles WHERE cluster_id IN ({q}) GROUP BY cluster_id",
                                list(read_cids)):
            titles[row["cluster_id"]] = row["title"]
    for r in reads:
        if r["cid"] and r["cid"] not in titles and r["url"]:
            titles[r["cid"]] = r["url"]
    counts = {"stories": len({r["cid"] for r in reads if r["kind"] == "story"}),
              "articles": sum(1 for r in reads if r["kind"] == "article"),
              "fulltexts": sum(1 for r in reads if r["kind"] == "fulltext"),
              "outlets": len(read_outlets)}

    # ---- places: the regions of the stories you opened vs the news (weighted by coverage)
    mine_reg, news_reg = Counter(), Counter()
    for cid in read_cids:
        for reg in places.regions_in(titles.get(cid, "")):
            mine_reg[reg] += 1
    for st in stories.values():
        for reg in st["regions"]:
            news_reg[reg] += st["n"]
    tot_m, tot_n = sum(mine_reg.values()), sum(news_reg.values())
    regions = []
    for key, label, box in places.REGIONS:
        you, news = _pct(mine_reg[key], tot_m), _pct(news_reg[key], tot_n)
        regions.append({"key": key, "label": label, "box": box, "you": you, "news": news,
                        "n_you": mine_reg[key], "ratio": (you / news) if news else None})

    # ---- outlets: where they are based, their lean and ownership, yours vs everything included
    def mix(counter_fn, items_you, items_all):
        you, allc = Counter(), Counter()
        for sid, n in items_you.items():
            you[counter_fn(srcs.get(sid))] += n
        for sid, n in items_all.items():
            allc[counter_fn(srcs.get(sid))] += n
        return you, allc
    all_outlets = Counter(a["source_id"] for a in arts)
    lean_you, lean_all = mix(lambda s: lean_of(s) or "No data", read_outlets, all_outlets)
    own_you, own_all = mix(lambda s: ((s or {}).get("ownership") or {}).get("type") or "unknown", read_outlets, all_outlets)
    base_you, base_all = mix(lambda s: places.outlet_region(s) or "?", read_outlets, all_outlets)

    def rows(you, allc, order=None, labels=None):
        keys = order or sorted(set(you) | set(allc), key=lambda k: -(allc[k] + you[k]))
        ty, ta = sum(you.values()), sum(allc.values())
        return [{"label": (labels or {}).get(k, k), "you": _pct(you[k], ty), "all": _pct(allc[k], ta), "n": you[k]}
                for k in keys if you[k] or allc[k]]

    # ---- your tabs
    topic_you = Counter()
    for cid in read_cids:
        for t in stories.get(cid, {}).get("topics", ()):
            if t in (p["topics"] or {}):
                topic_you[t] += 1

    # ---- blindspots
    recent = (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0).isoformat()
    big_missed = sorted((st for st in stories.values() if st["cid"] not in read_cids and st["n"] >= 5
                         and (st["when"] or "") >= recent), key=lambda st: -st["n"])[:8]
    you_side = Counter(_side(lean_of(srcs.get(sid))) for sid in read_outlets.elements() if lean_of(srcs.get(sid)))
    one_sided = []
    for st in stories.values():
        leans = [lean_of(srcs.get(s)) for s in st["outlets"]]
        rated = [l for l in leans if l]
        if len(rated) < 4 or st["cid"] in read_cids:
            continue
        sides = Counter(_side(l) for l in rated)
        for side in ("left", "right"):
            if sides[side] / len(rated) >= 0.7:
                one_sided.append(dict(st, side=side, share=_pct(sides[side], len(rated)), rated=len(rated)))
    rarely = "left" if you_side["left"] < you_side["right"] else "right"
    one_sided.sort(key=lambda st: (st["side"] != rarely, -st["n"]))
    under = [r for r in regions if r["news"] >= 5 and r["you"] < r["news"] / 2]
    under_stories = {}
    for r in under:
        under_stories[r["key"]] = sorted((st for st in stories.values() if r["key"] in st["regions"]
                                          and st["cid"] not in read_cids), key=lambda st: -st["n"])[:4]
    latest = {}
    for a in sorted(arts, key=lambda a: a["published"] or a["fetched"] or ""):
        latest[a["source_id"]] = a
    never = []
    for sid, n in all_outlets.most_common():
        s = srcs.get(sid) or {}
        rel = ((s.get("scores") or {}).get("reliability") or {}).get("pc1")
        if sid not in read_outlets and (rel or 0) >= 0.8:
            never.append({"src": s, "n": n, "latest": latest.get(sid), "region": places.LABEL.get(places.outlet_region(s))})
        if len(never) >= 10:
            break

    recent_reads = []
    for r in reads[:15]:
        recent_reads.append(dict(r, title=titles.get(r["cid"]) or r["url"], outlet=(srcs.get(r["source_id"]) or {}).get("name")))
    return {"counts": counts, "regions": regions, "map": region_map(regions), "window": window, "days": days,
            "lean": rows(lean_you, lean_all, order=LEANS + ["No data"]),
            "ownership": rows(own_you, own_all), "based": rows(base_you, base_all, labels=dict(places.LABEL, **{"?": "Unknown"})),
            "topics": topic_you.most_common(), "big_missed": big_missed, "one_sided": one_sided[:8], "rarely": rarely,
            "you_side": you_side, "under": under, "under_stories": under_stories, "never": never,
            "recent": recent_reads, "empty": not reads}


def region_map(regions):
    """A schematic world map: one tile per region, shaded by how much of your reading is about
    it compared with how much of the news is."""
    out = ['<svg viewBox="0 0 640 340" class="regionmap" role="img" aria-label="Your reading by world region">']
    nothing_read = not any(r["you"] for r in regions)
    for r in regions:
        x, y, w, h = r["box"]
        if nothing_read or (r["news"] == 0 and r["you"] == 0):
            cls = "rm-none"
        elif r["ratio"] is None or r["ratio"] >= 1.5:
            cls = "rm-more"
        elif r["ratio"] >= 0.67:
            cls = "rm-even"
        elif r["you"] > 0:
            cls = "rm-less"
        else:
            cls = "rm-zero"
        out.append(f'<g class="{cls}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8">'
                   f'<title>{escape(r["label"])}: {r["you"]}% of the stories you opened, {r["news"]}% of the news</title></rect>'
                   f'<text x="{x + 8}" y="{y + 18}" class="rm-name">{escape(r["label"])}</text>'
                   f'<text x="{x + 8}" y="{y + h - 24}" class="rm-num">news {r["news"]}%</text>'
                   f'<text x="{x + 8}" y="{y + h - 9}" class="rm-num rm-you">you {r["you"]}%</text></g>')
    out.append("</svg>")
    return Markup("".join(out))
