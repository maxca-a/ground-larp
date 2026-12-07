"""Script versions of features that otherwise need Claude.

- story(): a cross-check of one story's coverage, built by comparing the numbers, names and
  dates each outlet's text contains. Same shape as ai.write_story's output, so the same
  template shows it.
- page_author() / fill_bylines(): bylines the feeds left out, read from the article page's
  own metadata (JSON-LD, <meta name="author">, article:author).
"""
import html
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

SCRIPT_MODEL = "a script (no AI)"

# ---------------------------------------------------------------- story cross-check

NUM = re.compile(r"(?<![\w.])(\$|€|£)?(\d{1,3}(?:[,\u202f ]\d{3})+|\d+(?:\.\d+)?)(?!st\b|nd\b|rd\b|th\b)\s?"
                 r"(%|percent|per cent|million|billion|trillion|bn|m\b)?\s*([A-Za-zÀ-ÿ]+)?")
WORD_NUMS = dict(zip("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                     "sixteen seventeen eighteen nineteen twenty".split(), map(str, range(1, 21))))
WORD_NUM = re.compile(r"\b(" + "|".join(WORD_NUMS) + r")\b", re.I)
MONTHS = ("January February March April May June July August September October November December "
          "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec").split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
NAME = re.compile(r"[A-ZÀ-Þ][\w\-]+(?:[ \t]+(?:(?:of|de|du|la|le|von|van|al|bin)[ \t]+)?[A-ZÀ-Þ][\w\-]+){0,3}")
STOP_NAMES = set("""The A An This That These Those It Its He She They We I In On At By For From With As
But And Or If When While After Before Since Until Why How What Who Where Here There Read More Watch Listen
Live Update Photo Video Opinion Analysis Explainer Breaking Exclusive Mr Mrs Ms Dr Sir""".split()) \
    | set(MONTHS) | set(DAYS)
UNIT_WORDS = {"%": "percent", "per cent": "percent", "bn": "billion", "m": "million"}
NOT_NOUNS = {"and", "or", "the", "a", "an", "of", "to", "in", "on", "at", "for", "by", "from", "with", "as", "is",
             "was", "were", "are", "has", "had", "have", "s"}


def _clean(text):
    text = (text or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"'s\b", "", text)                       # possessives: Nolan's -> Nolan
    return WORD_NUM.sub(lambda m: WORD_NUMS[m.group(1).lower()], text)


def _norm_num(s):
    return s.replace(",", "").replace("\u202f", "").replace(" ", "")


def _figures(text):
    """{what is counted: {values}}: '120 people', '40 percent', '$3 billion'. Bare numbers and years are skipped."""
    nums = {}
    for cur, n, scale, noun in NUM.findall(text):
        v = _norm_num(n)
        if len(v) == 4 and v.startswith(("19", "20")) and not cur and not scale:
            continue
        scale = UNIT_WORDS.get(scale.lower(), scale.lower()) if scale else ""
        noun = (noun or "").lower()
        if scale == "percent" or noun in NOT_NOUNS or len(noun) < 3:
            noun = ""
        what = " ".join(x for x in (cur, scale, noun) if x).strip()
        if what:
            nums.setdefault(what, set()).add(v)
    return nums


def _names(text):
    """Capitalised names, one segment (sentence, headline) at a time; a lone word opening a sentence is skipped."""
    out = set()
    for seg in re.split(r"(?<=[.!?:;])\s+|\n|\s[-–—|]\s|\"", text):
        for m in NAME.finditer(seg):
            words = [w for w in m.group(0).split() if w not in STOP_NAMES]
            if not words or (len(words) == 1 and (m.start() == 0 or m.group(0).split()[0] in STOP_NAMES)):
                continue
            nm = " ".join(words)
            if len(nm) >= 3 and not nm.isupper():
                out.add(nm)
    return out


def story(title, items):
    """items: [{'ref','outlet','title','summary','text'?, 'reliability'}] (most reliable first)."""
    texts = {it["ref"]: _clean(" \n".join([it.get("title") or "", it.get("summary") or "", it.get("text") or ""]))
             for it in items}
    n = len(items)

    # Names: every candidate, then which outlets' texts contain it (so "Nolan" in one and
    # "Christopher Nolan" in another still match on "Nolan").
    cands = set().union(*(_names(t) for t in texts.values())) if texts else set()
    low = {r: t.lower() for r, t in texts.items()}
    name_refs = {}
    for nm in cands:
        pat = re.compile(r"\b" + re.escape(nm.lower()) + r"\b")
        refs = {r for r, t in low.items() if pat.search(t)}
        if refs:
            name_refs[nm] = refs
    for nm in list(name_refs):        # drop "Nolan" when "Christopher Nolan" covers the same outlets
        if any(nm != o and nm in o and name_refs[o] == name_refs[nm] for o in name_refs):
            del name_refs[nm]
    label = {k: k for k in name_refs}
    fig = defaultdict(lambda: defaultdict(set))         # what -> value -> refs
    for ref, t in texts.items():
        for what, vals in _figures(t).items():
            for v in vals:
                fig[what][v].add(ref)

    agree, differ, single = [], [], []
    for what, vals in fig.items():
        refs_all = set().union(*vals.values())
        if len(vals) > 1 and len(refs_all) > 1:
            parts = "; ".join(f"{v} {what} ({', '.join(sorted(r))})" for v, r in
                              sorted(vals.items(), key=lambda kv: -len(kv[1])))
            differ.append({"text": f"Figures for “{what}” differ: {parts}.", "sources": sorted(refs_all), "_w": len(refs_all)})
        elif len(refs_all) > 1:
            v = next(iter(vals))
            agree.append({"text": f"{v} {what}", "sources": sorted(refs_all), "_w": len(refs_all) + 1})
        else:
            v = next(iter(vals))
            single.append({"text": f"{v} {what}", "sources": sorted(refs_all), "_w": 1})
    shared_names = sorted((k for k, r in name_refs.items() if len(r) > 1), key=lambda k: -len(name_refs[k]))
    if shared_names:
        agree.append({"text": "Named by several outlets: " + ", ".join(
            f"{label[k]} ({len(name_refs[k])})" for k in shared_names[:15]) + ".",
            "sources": sorted(set().union(*(name_refs[k] for k in shared_names[:15]))), "_w": 0})
    lone = defaultdict(list)
    for k, r in name_refs.items():
        if len(r) == 1 and n > 1:
            lone[next(iter(r))].append(label[k])
    for ref, nm in sorted(lone.items()):
        single.append({"text": "Names only this outlet mentions: " + ", ".join(sorted(nm)[:10]) + ".",
                       "sources": [ref], "_w": 0})

    def top(lst, k):
        lst = sorted(lst, key=lambda p: -p["_w"])[:k]
        return [{x: y for x, y in p.items() if x != "_w"} for p in lst]

    summary = []
    for it in items[:3]:       # each of the most reliable outlets' own standfirst, attributed
        s = (it.get("summary") or "").strip()
        if s:
            summary.append({"text": f"{it['outlet']}: {s[:400]}{'…' if len(s) > 400 else ''}", "sources": [it["ref"]]})
    if not summary:
        summary = [{"text": it["title"], "sources": [it["ref"]]} for it in items[:3]]
    unknown = []
    if n < 2:
        unknown.append({"text": "Only one outlet covers this story so far, so nothing can be cross-checked.", "sources": []})
    return {"sections": {"summary": summary, "agree": top(agree, 12), "differ": top(differ, 10),
                         "single_source": top(single, 12), "unknown": unknown},
            "model": SCRIPT_MODEL, "script": True, "usage": {}}


# ---------------------------------------------------------------- bylines from page metadata

META_AUTHOR = re.compile(r"<meta[^>]+(?:name|property)=[\"'](?:author|article:author|parsely-author|"
                         r"sailthru\.author|dc\.creator|byl)[\"'][^>]*>", re.I)
JSONLD = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.I | re.S)


def _ld_authors(node, out):
    if isinstance(node, list):
        for x in node:
            _ld_authors(x, out)
    elif isinstance(node, dict):
        if "@graph" in node:
            _ld_authors(node["@graph"], out)
        a = node.get("author") or node.get("creator")
        for x in (a if isinstance(a, list) else [a] if a else []):
            name = x.get("name") if isinstance(x, dict) else x
            if isinstance(name, str) and name.strip():
                out.append(name.strip())


def page_author(page_html):
    """The byline an article page declares about itself, or ''."""
    names = []
    for block in JSONLD.findall(page_html):
        try:
            _ld_authors(json.loads(block.strip()), names)
        except ValueError:
            continue
    if not names:
        for tag in META_AUTHOR.findall(page_html):
            m = re.search(r"content=[\"']([^\"']+)", tag, re.I)
            if m:
                names.append(html.unescape(m.group(1)).strip())
    clean = []
    for nm in names:
        nm = re.sub(r"^by\s+", "", html.unescape(nm), flags=re.I).strip()
        if not nm or nm.startswith("http") or len(nm) > 80 or nm.lower() in ("staff", "admin", "editor", "editorial"):
            continue
        if nm not in clean:
            clean.append(nm)
    return ", ".join(clean[:3])


def fill_bylines(items, getter, user_agent, limit=30):
    """Set it['author'] (author_by='page') for items whose feed gave none. Returns how many were found."""
    todo = [it for it in items if not it.get("author") and it.get("url", "").startswith("http")
            and "news.google.com" not in it["url"]][:limit]

    def one(it):
        try:
            return it, page_author(getter(it["url"], user_agent)[:600_000].decode("utf-8", "ignore"))
        except Exception:
            return it, ""
    found = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for it, name in pool.map(one, todo):
            if name:
                it["author"], it["author_by"] = name, "page"
                found += 1
    return found
