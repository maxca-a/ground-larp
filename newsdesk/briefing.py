"""The daily briefing: the day's news in three sections plus one long read.

How it is put together (all of it is shown on the page as well):
- Stories are the same clusters as the front page, from the last `hours` hours.
  A story is ranked by how many outlets covered it, counting outlets you picked for
  the briefing double, plus their average reliability.
- Each story goes to USA, France & Europe, or World, by counting place words in its
  headlines and summaries (and the region of the outlets that covered it).
- The long read starts with a list of possible long reads on news and politics: analysis and
  long-form pieces from the outlets you marked "Long reads" on the Sources page, plus suggestions
  from other long-form outlets, a search of them, and long-form aggregators. One of them is then
  featured and cross-referenced with the other coverage, experts' pieces, Wikipedia background
  and World Bank numbers.
"""
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import ratings, research
from .db import dumps, loads, now

SECTIONS = [("world", "World"), ("usa", "USA"), ("europe", "France & Europe")]

US_TERMS = """us u.s. usa america american americans washington trump white house congress senate
senator republicans republican democrats democratic pentagon supreme court federal reserve fed
biden vance harris new york california texas florida chicago fbi ice medicare medicaid gop
wall street nasdaq dow""".split("\n")
US_WORDS = set(" ".join(US_TERMS).split()) - {"new", "york", "white", "house", "supreme", "court", "federal",
                                               "reserve", "wall", "street"}
US_PHRASES = ["white house", "supreme court", "federal reserve", "new york", "wall street", "u.s."]

EU_WORDS = set("""france french paris macron élysée elysee mélenchon melenchon le pen bardella lecornu
assemblée nationale sénat europe european eu brussels bruxelles commission germany german berlin merz
italy italian rome meloni spain spanish madrid sánchez sanchez poland polish warsaw netherlands dutch
belgium belgian switzerland swiss geneva austria vienna portugal lisbon greece athens ireland irish
sweden swedish denmark danish norway finland eurozone ecb lagarde von der leyen britain british uk
london starmer scotland""".split())
EU_PHRASES = ["le pen", "von der leyen", "european union", "assemblée nationale"]

LONG_FORM = ["economist.com", "ft.com", "theconversation.com", "monde-diplomatique.fr", "mediapart.fr",
             "propublica.org", "foreignaffairs.com", "foreignpolicy.com", "theatlantic.com",
             "newyorker.com", "lemonde.fr", "restofworld.org", "bellingcat.com", "icij.org",
             "thediplomat.com", "dailymaverick.co.za", "jacobin.com", "aeon.co", "alternatives-economiques.fr",
             "spiegel.de", "reuters.com", "apnews.com"]

LONG_FORM_CORE = ["economist.com", "ft.com", "theconversation.com", "monde-diplomatique.fr", "mediapart.fr",
                  "propublica.org", "foreignaffairs.com", "foreignpolicy.com", "theatlantic.com", "newyorker.com",
                  "restofworld.org", "bellingcat.com", "icij.org", "aeon.co", "jacobin.com", "alternatives-economiques.fr"]

DEFAULT_DATA = {"world": ["world-gdp-growth"],
                "usa": ["us-inflation-annual", "us-unemployment"],
                "europe": ["france-inflation", "euro-area-inflation"]}

SCHEMA = """CREATE TABLE IF NOT EXISTS briefings (
    day TEXT PRIMARY KEY, built TEXT NOT NULL, data TEXT NOT NULL, analysis TEXT
);"""


def ensure_schema(conn):
    conn.executescript(SCHEMA)


def _count(text, words, phrases):
    low = " " + text.lower() + " "
    n = sum(low.count(p) for p in phrases)
    n += sum(1 for w in re.findall(r"[a-zà-ÿ.]+", low) if w.strip(".") in words or w in words)
    return n


def section_of(arts, srcs):
    text = " ".join((a["title"] or "") + " " + (a["summary"] or "") for a in arts)
    us = _count(text, US_WORDS, US_PHRASES)
    eu = _count(text, EU_WORDS, EU_PHRASES)
    for a in arts:   # outlets' home region nudges the choice
        s = srcs.get(a["source_id"]) or {}
        if s.get("region") == "France" and eu:
            eu += 0.5
        elif s.get("country") == "US" and s.get("region") == "North America" and us:
            us += 0.5
    if max(us, eu) < 1:
        return "world"
    return "usa" if us > eu else "europe"


def _card(cid, arts, srcs, selected):
    outlets = list(dict.fromkeys(a["source_id"] for a in arts))
    picked = [o for o in outlets if o in selected]
    lead = next((a for a in arts if a["source_id"] in selected), arts[0])
    with_img = [a for a in arts if a["image"]]
    with_img.sort(key=lambda a: (a["source_id"] not in selected, not srcs.get(a["source_id"], {}).get("vetted")))
    rel = [srcs[o]["scores"]["reliability"]["pc1"] for o in outlets if srcs.get(o, {}).get("scores", {}).get("reliability")]
    topics = []
    for a in arts:
        topics += [t for t in loads(a["topics"], []) if t not in topics]
    return {
        "cid": cid, "title": lead["title"], "summary": next((a["summary"] for a in arts if a["summary"]), ""),
        "url": lead["url"], "article_id": lead["id"], "lead_outlet": lead["source_id"],
        "image": with_img[0]["image"] if with_img else None,
        "image_from": with_img[0]["source_id"] if with_img else None,
        "outlets": outlets, "picked": picked, "topics": topics,
        # Articles of this story, your outlets and the most reliable first (for reading the full text).
        "candidates": [(a["source_id"], a["url"]) for a in sorted(
            arts, key=lambda a: (a["source_id"] not in selected,
                                 -(((srcs.get(a["source_id"]) or {}).get("scores") or {}).get("reliability") or {}).get("pc1", 0)))],
        "avg_rel": round(sum(rel) / len(rel), 3) if rel else None,
        "when": arts[0]["published"] or arts[0]["fetched"],
        "score": len(outlets) + len(picked) + (sum(rel) / len(rel) if rel else 0),
    }


def lean_counts(outlets, srcs):
    c = Counter()
    for o in outlets:
        s = srcs.get(o) or {}
        lean = (s.get("scores") or {}).get("lean")
        manual = (s.get("lean_manual") or {}).get("rating", "")
        if manual:   # map free-text ratings onto the same bands
            m = manual.lower()
            band = ("Left" if m.startswith("left") else "Lean left" if "centre-left" in m or "center-left" in m
                    else "Lean right" if "centre-right" in m or "center-right" in m
                    else "Right" if m.startswith("right") else "Centre" if "centre" in m or "center" in m else None)
            if band:
                c[band] += 1
                continue
        c[lean["band"]["label"] if lean else "No data"] += 1
    return dict(c)


def build(conn, cfg, srcs, selected, hours=30, research_fn=None, agg_fetch=None):
    """Assemble the briefing. Network calls happen only for the long read."""
    research_fn = research_fn or research
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
    rows = conn.execute("SELECT * FROM articles WHERE fetched >= ? OR published >= ? "
                        "ORDER BY COALESCE(published, fetched) DESC LIMIT 3000", (cutoff, cutoff)).fetchall()
    rows = [r for r in rows if srcs.get(r["source_id"], {}).get("included")]
    clusters = {}
    for r in rows:
        clusters.setdefault(r["cluster_id"] or r["id"], []).append(r)
    cards = []
    for cid, arts in clusters.items():
        card = _card(cid, arts, srcs, selected)
        if selected and not card["picked"] and len(card["outlets"]) < 3:
            continue   # prefer your outlets: a story none of them carried needs wider coverage to make it
        card["section"] = section_of(arts, srcs)
        cards.append(card)
    cards.sort(key=lambda c: (c["score"], c["when"]), reverse=True)

    sections = {k: [] for k, _ in SECTIONS}
    for c in cards:
        if len(sections[c["section"]]) < 7:
            sections[c["section"]].append(c)
    lead = next((c for c in cards[:6] if c["image"]), cards[0] if cards else None)

    lr_ids = long_read_ids(cfg)
    searched = search_long_form(cfg, cards, research_fn, srcs, lr_ids)
    try:
        agg_items = fetch_aggregators(cfg) if agg_fetch is None else agg_fetch(cfg)
    except Exception:
        agg_items = []
    long_reads = long_read_list(conn, cfg, srcs, cards, lr_ids, searched=searched, agg_items=agg_items)
    # The featured long read is chosen from that list (falling back to a wider pool if none fits).
    # Your long-read outlets first, then the suggestions, then the wider pool if nothing fits.
    long_read = None
    items = all_items(long_reads)
    for group in ([it for it in items if it["mine"]], [it for it in items if not it["mine"]]):
        pool = [dict(it, summary=it.get("summary") or "") for it in group]
        long_read = pool and pick_analysis(conn, cfg, srcs, cards, research_fn, lr_ids=lr_ids, pool=pool)
        if long_read:
            break
    long_read = long_read or pick_analysis(conn, cfg, srcs, cards, research_fn, searched=searched, lr_ids=lr_ids)

    most = [(c["title"][:60] + ("…" if len(c["title"]) > 60 else ""), len(c["outlets"])) for c in cards[:8]]
    return {"day": datetime.now().date().isoformat(), "built": now(), "hours": hours,
            "selected": sorted(selected), "lead": lead, "sections": sections, "most_covered": most,
            "long_read": long_read, "long_reads": long_reads, "n_stories": len(cards), "n_articles": len(rows)}


# ---------------------------------------------------------------- the long read

# Outlets whose pieces are mostly analysis, investigation or long-form, by source id.
ANALYSIS_SOURCES = {"economist", "financial-times", "the-conversation", "monde-diplomatique", "mediapart",
                    "propublica", "rest-of-world", "bellingcat", "icij", "occrp", "the-diplomat", "daily-maverick",
                    "jacobin", "alternatives-economiques", "der-spiegel", "inside-climate-news", "grist",
                    "kff-health-news", "the-markup", "reveal", "calmatters", "texas-tribune", "balkan-insight",
                    "euobserver", "csmonitor", "nature-news", "scroll", "the-wire", "newslaundry", "rappler",
                    "kyiv-independent", "meduza", "mongabay", "le-monde", "nytimes", "guardian", "new-yorker",
                    "foreign-affairs", "the-atlantic", "project-syndicate", "carbon-brief", "our-world-in-data",
                    "le-grand-continent", "lrb", "noema", "aeon"}
# Of those, the ones whose output is mostly analysis/long-form (the rest are daily newspapers
# that also publish analysis, so their pieces need an analysis cue in the headline).
CORE_ANALYSIS = {"economist", "financial-times", "the-conversation", "monde-diplomatique", "mediapart", "propublica",
                 "rest-of-world", "bellingcat", "icij", "occrp", "the-diplomat", "jacobin", "alternatives-economiques",
                 "inside-climate-news", "the-markup", "reveal", "balkan-insight", "meduza", "kff-health-news", "csmonitor",
                 "new-yorker"}
WIRES = {"reuters", "ap", "afp"}
CUE = re.compile(r"\b(analysis|explainer|explained|why|how|what .{0,40} means|the case (for|against)|"
                 r"deep dive|lessons|future of|the real|behind|investigation|analyse|décryptage|pourquoi|comment|"
                 r"enquête)\b", re.I)


def _kwset(text):
    return {research._stem(w) for w in research.keywords(text, 14) if len(w) > 3}


def pick_analysis(conn, cfg, srcs, cards, research_fn=research, days=7, searched=None, lr_ids=(), pool=None):
    """Choose an in-depth piece on a topic in today's news (not simply today's top story).

    Candidates: (a) the last `days` days of articles in your feeds from analysis/long-form
    outlets, or with analysis cues in the headline; (b) a Google News search of long-form
    outlets and think tanks for today's main topics.
    Score = relevance to current news (how many of today's stories it shares 2+ keywords
    with, weighted by their coverage) + signs of analysis + outlet reliability − age.
    """
    current = [(c, _kwset(c["title"] + " " + (c["summary"] or ""))) for c in cards[:40]]
    # Words found in many of today's stories (trump, court, says...) don't show a real link.
    df = {}
    for _, ck in current:
        for w in ck:
            df[w] = df.get(w, 0) + 1
    common = {w for w, n in df.items() if n >= 4}
    current = [(c, ck - common) for c, ck in current]
    tab_words = {research._stem(k.lower()) for spec in (cfg.get("topics") or {}).values()
                 for k in (spec.get("keywords") if isinstance(spec, dict) else spec) or []}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    cands = []
    for a in ([] if pool else conn.execute("SELECT * FROM articles WHERE fetched >= ? ORDER BY fetched DESC LIMIT 5000",
                                           (cutoff,))):
        src = srcs.get(a["source_id"]) or {}
        if not src.get("included"):
            continue
        cue = bool(CUE.search(a["title"] or ""))
        if a["source_id"] in ANALYSIS_SOURCES or a["source_id"] in lr_ids or (cue and a["source_id"] not in WIRES):
            cands.append({"title": a["title"], "summary": a["summary"] or "", "url": a["url"], "article_id": a["id"],
                          "source_id": a["source_id"], "outlet": src.get("name"), "image": a["image"],
                          "published": a["published"] or a["fetched"],
                          "pc1": ((src.get("scores") or {}).get("reliability") or {}).get("pc1", 0.5),
                          "long_form": a["source_id"] in CORE_ANALYSIS or a["source_id"] in lr_ids, "cue": cue})
    # (b) a search of long-form outlets and think tanks for today's three biggest topics
    if pool:
        cands = [dict(it, pc1=it.get("pc1") or 0.5) for it in pool]
    else:
        if searched is None:
            searched = search_long_form(cfg, cards, research_fn, srcs, lr_ids)
        cands += [dict(it) for it in searched]

    now_dt = datetime.now(timezone.utc)
    # The day's top event is often split across several story groups: treat those sharing
    # 3+ keywords with the top story as the same event.
    top_kws = current[0][1] if current else set()
    same_event = {c["cid"] for c, ck in current if len(ck & top_kws) >= 3}
    best, seen = [], set()
    for cd in cands:
        key = cd["title"].lower()[:80]
        if key in seen or NOT_LONG.search(cd["title"]):
            continue
        seen.add(key)
        kws = _kwset(cd["title"] + " " + cd["summary"]) - common
        related = [(c, len(kws & ck)) for c, ck in current if len(kws & ck) >= 2]
        # Relevance to the news, but not just the day's biggest story: links to the top event
        # count for less, and links to several different stories count for more.
        heat = sum(len(c["outlets"]) * (0.3 if c["cid"] in same_event else 1) for c, _ in related)
        if not heat or all(c["cid"] in same_event for c, _ in related):
            continue          # must relate to today's news, beyond just the day's top event
        try:
            age = (now_dt - datetime.fromisoformat(cd["published"])).total_seconds() / 86400
        except (TypeError, ValueError):
            age = 3
        analysis = ((2.5 if cd["long_form"] else 0) + (1.5 if cd["cue"] else 0)
                    + (0.5 if cd["title"].rstrip().endswith("?") else 0) + min(len(cd["summary"]) / 400, 1))
        if analysis < 1.5:
            continue
        distinct = len({c["cid"] for c, _ in related if c["cid"] not in same_event}) + (1 if any(
            c["cid"] in same_event for c, _ in related) else 0)
        score = (2 * (heat ** 0.5) + 0.5 * min(distinct, 4) + analysis + 2 * cd["pc1"] - 0.15 * age
                 + (0.5 if kws & tab_words else 0) + (1.5 if cd.get("source_id") in lr_ids else 0)
                 + 0.4 * min(len(POLITICS.findall(cd["title"] + " " + cd["summary"])), 4))
        best.append((score, cd, related, heat, analysis, age))
    if not best:
        return None
    best.sort(key=lambda t: t[0], reverse=True)
    score, piece, related, heat, analysis, age = best[0]
    related.sort(key=lambda t: len(t[0]["outlets"]), reverse=True)
    query = " ".join(research_fn.keywords(piece["title"] + " " + piece["summary"], 6))
    try:
        rr = research_fn.run(cfg, query)
    except Exception as exc:
        rr = {"errors": {"all": str(exc)[:200]}}
    rel_outlets = list(dict.fromkeys(o for c, _ in related for o in c["outlets"]))
    return {
        "piece": piece, "query": query, "research": rr,
        "related": [c for c, _ in related[:6]],
        "lean": lean_counts(rel_outlets, srcs),
        "why": {"score": round(score, 2), "heat": round(heat), "related_n": len(related), "analysis": round(analysis, 1),
                "age_days": round(age, 1), "reliability": piece["pc1"]},
        "runners_up": [{"title": b[1]["title"], "outlet": b[1]["outlet"], "url": b[1]["url"]} for b in best[1:5]],
    }


# ---------------------------------------------------------------- the list of possible long reads

# Long-form aggregators: curated lists of long reads from many publications.
AGGREGATORS = {
    "electric-typewriter": {"name": "The Electric Typewriter", "home": "https://tetw.org", "feed": "https://tetw.org/rss",
                            "about": "Curated collections of great journalism, by theme"},
    "sunday-long-read": {"name": "The Sunday Long Read", "home": "https://sundaylongread.com",
                         "feed": "https://sundaylongread.com/feed/",
                         "about": "Weekly long-form picks and original narrative journalism"},
    "longreads": {"name": "Longreads", "home": "https://longreads.com", "feed": "https://longreads.com/feed/",
                  "about": "Picks and originals from across long-form journalism"},
}

# News and politics: words that mark a piece as being about public affairs (English and French).
POLITICS = re.compile(r"\b(politic\w*|polic(?:y|ies)|government\w*|minist\w*|president\w*|elect\w*|vot\w*|parliament\w*|"
                      r"congress\w*|senat\w*|part(?:y|ies)|democra\w*|authoritarian\w*|autocra\w*|dictator\w*|war|wars|"
                      r"militar\w*|army|armies|ceasefire|sanction\w*|diploma\w*|nato|treat(?:y|ies)|border\w*|migra\w*|"
                      r"immigra\w*|refugee\w*|asylum|tariff\w*|trade|econom\w*|inflation|budget\w*|tax\w*|debt\w*|"
                      r"bank\w*|labou?r|unions?|strikes?|protest\w*|courts?|judges?|justice|laws?|police|prison\w*|"
                      r"corrupt\w*|fraud\w*|scandal\w*|lobb\w*|oligarch\w*|billionaire\w*|inequalit\w*|poverty|welfare|"
                      r"medicaid|medicare|health ?care|climate|energy|oil|china|chinese|russia\w*|ukrain\w*|gaza|israel\w*|"
                      r"palestin\w*|iran\w*|syria\w*|sudan\w*|trump\w*|macron\w*|europe\w*|brexit|coloni\w*|empire|"
                      r"geopoliti\w*|intelligence|spies|spy|surveillance|regulat\w*|capitalis\w*|socialis\w*|"
                      r"fascis\w*|populis\w*|nationalis\w*|gouvernement\w*|ministre\w*|élection\w*|électora\w*|"
                      r"député\w*|assemblée|sénat\w*|guerre\w*|armée\w*|économi\w*|impôt\w*|dette\w*|retraite\w*|"
                      r"syndica\w*|grève\w*|procès|tribunal|réforme\w*|droite|gauche|extrême|frontière\w*|écologi\w*|"
                      r"inégalit\w*|pauvreté|chômage|emploi\w*|salaire\w*|travail|états?|politique\w*|pension\w*|retire\w*|"
                      r"wages?|growth|gdp|recession|interest rates?|markets?|invest\w*|productiv\w*|stocks?|bonds?|"
                      r"central banks?|fiscal|monetary|deficit\w*|croissance|marchés?|banque centrale|retraites?)\b", re.I)
# Culture and lifestyle sections, left out of a news-and-politics list.
OFF_TOPIC_PATH = re.compile(r"/(culture|books?|arts?|style|food|travel|sports?|lifestyle|fashion|music|film|movies?|"
                            r"cinema|livres|podcasts?|crossword|puzzles?|humou?r|goings-on|recipes?|magazine/\d{4}/\d\d/\d\d/"
                            r"(?:the-critics|poems?))/", re.I)
OFF_TOPIC = re.compile(r"\b(recipe|novel|novelist|poem|poetry|film|movie|album|song|painter|painting|fashion|restaurant|"
                       r"chef|wine|football|soccer|tennis|crossword|horoscope|roman|cinéma|musique|exposition)\b", re.I)


# Outlets that publish almost only analysis, investigation or long-form: all their pieces qualify.
LONG_FORM_ONLY = {"monde-diplomatique", "mediapart", "alternatives-economiques", "propublica", "jacobin",
                  "the-conversation", "rest-of-world", "bellingcat", "icij", "occrp", "the-markup", "reveal",
                  "inside-climate-news", "new-yorker", "economist", "the-diplomat", "foreign-affairs",
                  "project-syndicate", "carbon-brief", "our-world-in-data", "le-grand-continent", "lrb", "noema", "aeon"}
# Other outlets' pieces qualify from an analysis section (URL or feed) or with an analysis cue in the headline.
ANALYSIS_PATH = re.compile(r"/(opinions?|idees|analysis|analyses?|long-?reads?|the-big-read|big-read|magazine|"
                           r"decryptages?|enquetes?|features?|essays?|ideas|comment|commentisfree|daily-comment|"
                           r"the-lede|investigations?|briefing|leaders|by-invitation|interactive|series)/", re.I)
ANALYSIS_FEED = re.compile(r"big read|opinion|comment|idées|analys|magazine|long read|feature|essay", re.I)
NOT_LONG = re.compile(r"^(?:the )?(world in brief|the world this week|world this week|live\b|newsletter|morning briefing|evening briefing|"
                      r"first thing|the week in|podcast|watch:|video:|quiz|help us report|tell us|share your)", re.I)


# Two kinds of piece. Long reads: narrative, investigative or essay-length journalism. Analysis: pieces that
# explain or argue, often with data (columns, explainers, economic and policy analysis, data journalism).
NARRATIVE_SOURCES = {"new-yorker", "propublica", "lrb", "the-atlantic", "reveal", "icij", "occrp", "bellingcat",
                     "rest-of-world", "the-markup", "inside-climate-news", "noema", "aeon", "monde-diplomatique"}
# (The FT Big Read and similar data-driven features count as analysis, not as long reads.)
LONG_FEED = re.compile(r"long read|magazine|feature", re.I)
LONG_PATH = re.compile(r"/(magazine|long-?reads?|features?|enquetes?|investigations?)/", re.I)
DATA_CUE = re.compile(r"\b(data|chart\w*|numbers|figures|statistic\w*|gdp|growth|inflation|rates?|per ?cent|percent|"
                      r"\d+(?:\.\d+)? ?(?:%|bn|tn|billion|trillion)|survey\w*|poll\w*|model\w*|données|chiffres|"
                      r"sondage\w*|économistes?|economists?|incomes?|wealth\w*|affluen\w*|richer|poorer|spending|prices?|"
                      r"costs?|productivity|deficits?|debts?|revenus?|richesse|dépenses?|prix)\b", re.I)
TOPICS = [
    ("Economy & finance", re.compile(r"\b(econom\w*|inflation|growth|gdp|recession|bank\w*|debt\w*|deficit\w*|budget\w*|"
                                     r"tax\w*|pension\w*|wages?|jobs?|labou?r|markets?|stocks?|bonds?|trade|tariff\w*|"
                                     r"invest\w*|fiscal|monetary|interest|économi\w*|dette|impôt\w*|retraite\w*|salaire\w*|"
                                     r"croissance|chômage|marchés?)\b", re.I)),
    ("Geopolitics & war", re.compile(r"\b(war|wars|military|army|nato|ceasefire|sanction\w*|diploma\w*|nuclear|missile\w*|"
                                     r"drone\w*|invasion|geopoliti\w*|china|russia\w*|ukrain\w*|gaza|israel\w*|iran\w*|"
                                     r"guerre|armée|défense)\b", re.I)),
    ("Politics & elections", re.compile(r"\b(elect\w*|vot\w*|part(?:y|ies)|parliament\w*|congress|senat\w*|president\w*|"
                                        r"prime minister|populis\w*|democra\w*|far[- ]right|left|campaign\w*|"
                                        r"élection\w*|présidentielle|député\w*|gauche|droite)\b", re.I)),
    ("Society, law & rights", re.compile(r"\b(court\w*|law\w*|justice|police|prison\w*|migra\w*|immigra\w*|asylum|"
                                         r"rights|abortion|racis\w*|gender|women|education|schools?|housing|poverty|"
                                         r"inequalit\w*|welfare|health\w*|medicaid|corrupt\w*|fraud|justice|procès|"
                                         r"inégalit\w*|santé|logement)\b", re.I)),
    ("Climate & energy", re.compile(r"\b(climat\w*|emission\w*|carbon|energy|oil|gas|renewable\w*|solar|wind|coal|"
                                    r"warming|drought|flood\w*|wildfire\w*|cop\d+|énergie|écologi\w*)\b", re.I)),
    ("Tech & science", re.compile(r"\b(ai|artificial intelligence|tech\w*|digital|internet|platform\w*|social media|"
                                  r"algorithm\w*|chips?|semiconductor\w*|science|research\w*|data centres?|robot\w*|"
                                  r"numérique|intelligence artificielle)\b", re.I)),
]


# Economic and data analysis gets twice the places of other topics.
TOPIC_WEIGHT = {"Economy & finance": 2}


def topic_of(text, title=""):
    """The topic whose words appear most, headline words counting three times."""
    counts = [(len(rx.findall(text)) + 2 * len(rx.findall(title)), name) for name, rx in TOPICS]
    n, name = max(counts)
    return name if n else "Other"


WIRE_BYLINE = re.compile(r"agence france[- ]presse|\bafp\b|reuters|associated press|\bap\b", re.I)


def long_read_ids(cfg):
    return set(((cfg.get("briefing") or {}).get("long_reads")) or [])


def aggregator_ids(cfg):
    b = cfg.get("briefing") or {}
    return set(AGGREGATORS) if "long_read_aggregators" not in b else set(b.get("long_read_aggregators") or [])


def search_long_form(cfg, cards, research_fn=research, srcs=None, lr_ids=()):
    """Google News search of long-form outlets (yours first) and think tanks for today's three biggest topics."""
    srcs = srcs or {}
    by_domain = {d: sid for sid, s in srcs.items() for d in s.get("domains") or []}
    mine = [d for sid in sorted(lr_ids) for d in (srcs.get(sid) or {}).get("domains", [])[:1]]
    out = []
    try:
        expert_domains = [d for o in research_fn.experts_registry(cfg["base_dir"]) for d in o.get("domains", [])]
        sites = list(dict.fromkeys(mine + LONG_FORM[:10] + expert_domains[:6]))[:20]
        core_domains = set(LONG_FORM_CORE) | set(expert_domains) | set(mine)
        for c in cards[:3]:
            q = " ".join(research_fn.keywords(c["title"], 4)) + " when:7d"
            items, _ = research_fn.google_news(cfg, q + " (" + " OR ".join(f"site:{d}" for d in sites) + ")", limit=10)
            for it in items:
                dom = it.get("domain") or ""
                sid = by_domain.get(dom)
                out.append({"title": it["title"], "summary": "", "url": it["url"], "article_id": None,
                            "source_id": sid, "outlet": it["outlet"], "image": None, "published": it["published"],
                            "author": "", "domain": dom,
                            "pc1": ((it.get("scores") or {}).get("reliability") or {}).get("pc1", 0.5),
                            "long_form": any(dom == d or dom.endswith("." + d) for d in core_domains),
                            "cue": bool(CUE.search(it["title"])), "via": "a search of long-form outlets"})
    except Exception:
        pass
    return out


TETW_ITEM = re.compile(r'<a href="(https?://[^"]+)"[^>]*>([^<]+?)</a>\s*(?:-|–|—)\s*([^<]+)', re.I)


def parse_aggregator(agg_id, parsed):
    """Articles listed by an aggregator feed (feedparser result) -> candidate dicts."""
    from .fetcher import clean_text, to_iso
    from .registry import domain_of
    agg = AGGREGATORS[agg_id]
    out = []
    for e in parsed.entries[:30]:
        when = to_iso(e.get("published_parsed"))
        if agg_id == "electric-typewriter":
            # Each post is a themed collection: "<a href=URL>Title by Author</a> - what it is about".
            body = " ".join(c.get("value", "") for c in e.get("content") or []) or e.get("summary", "")
            for url, label, about in TETW_ITEM.findall(body):
                label = clean_text(label, 300)
                title, _, author = label.rpartition(" by ") if " by " in label else (label, "", "")
                if "tetw.org" in url:
                    continue
                out.append({"title": title.strip(), "author": author.strip(), "summary": clean_text(about, 400),
                            "url": url, "outlet": domain_of(url), "domain": domain_of(url), "published": None,
                            "collection": clean_text(e.get("title"), 120), "listed": when})
        else:
            out.append({"title": clean_text(e.get("title"), 300), "author": e.get("author") or "",
                        "summary": clean_text(e.get("summary"), 400).split(" The post ")[0], "url": e.get("link"),
                        "outlet": agg["name"], "domain": domain_of(e.get("link")), "published": when})
    for it in out:
        it.update({"aggregator": agg_id, "via": agg["name"], "article_id": None, "image": None})
    return out


def fetch_aggregators(cfg, getter=None):
    import feedparser
    from .fetcher import http_get
    getter = getter or http_get
    out = []
    for agg_id in sorted(aggregator_ids(cfg)):
        if agg_id not in AGGREGATORS:
            continue
        try:
            raw = getter(AGGREGATORS[agg_id]["feed"], "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0")
            out += parse_aggregator(agg_id, feedparser.parse(raw))
        except Exception:
            continue
    return out


def first_sentence(text, words=32):
    text = re.sub(r"\s+", " ", text or "").strip()
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    sent = (m.group(1) if m else text).split()
    return " ".join(sent[:words]) + ("…" if len(sent) > words else "")


def all_items(lrs):
    """Every piece in a list (both the current and the older stored format)."""
    lrs = lrs or {}
    return (lrs.get("analysis") or []) + (lrs.get("long") or []) + (lrs.get("mine") or []) + (lrs.get("more") or [])


def long_read_list(conn, cfg, srcs, cards, lr_ids, searched=(), agg_items=(), days=14, n_each=12, n_analysis=15):
    """Possible reads on news and politics, in two sections: analysis and long reads.

    Candidates: pieces from the last `days` days from the outlets you marked "Long reads" on the
    Sources page and, as suggestions, other analysis and long-form outlets in your feeds, a search
    of long-form outlets, and the aggregators you turned on. A piece qualifies if it shows analysis
    (an analysis or long-form outlet, an analysis section or feed, or analysis words in the headline),
    is about news, politics or the economy, and is not from a culture or lifestyle section.
    Score: your outlets, signs of analysis and data, outlet reliability, link to today's stories,
    minus a little per day of age. The list is then spread across topics (economy, geopolitics,
    politics, society, climate, tech) and outlets: at most 3 pieces from each of your outlets and 1 from
    each other outlet per section, with at least 4 places kept for those suggestions.
    """
    current = [(c, _kwset(c["title"] + " " + (c["summary"] or ""))) for c in cards[:40]]
    df = Counter(w for _, ck in current for w in ck)
    common = {w for w, n in df.items() if n >= 4}
    current = [(c, ck - common) for c, ck in current]
    by_domain = {d: sid for sid, s in srcs.items() for d in s.get("domains") or []}

    labels = {r["url"]: r["label"] or "" for r in conn.execute("SELECT url, label FROM feeds WHERE label IS NOT NULL")}
    cands = []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    for a in conn.execute("SELECT * FROM articles WHERE fetched >= ? ORDER BY fetched DESC LIMIT 8000", (cutoff,)):
        sid = a["source_id"]
        src = srcs.get(sid) or {}
        mine = sid in lr_ids
        if not mine and not (src.get("included") and sid in ANALYSIS_SOURCES):
            continue
        cue = bool(CUE.search(a["title"] or ""))
        label = labels.get(a["via_feed"], "")
        if not (sid in LONG_FORM_ONLY or cue or ANALYSIS_FEED.search(label) or ANALYSIS_PATH.search(a["url"])):
            continue           # a daily outlet's news report, not an analysis or long read
        long_ = sid in NARRATIVE_SOURCES or bool(LONG_FEED.search(label)) or bool(LONG_PATH.search(a["url"]))
        summary = re.sub(r"\s*The post .{0,300} appeared first on .{0,60}$", "", a["summary"] or "")
        cands.append({"title": a["title"], "summary": summary, "url": a["url"], "article_id": a["id"],
                      "source_id": sid, "outlet": src.get("name") or sid, "author": a["author"] or "",
                      "published": a["published"] or a["fetched"], "cue": cue, "via": "your feeds", "image": a["image"],
                      "long_form": mine or sid in CORE_ANALYSIS or sid in LONG_FORM_ONLY,
                      "kind": "long" if long_ else "analysis", "feed_label": label})
    for it in list(searched) + list(agg_items):
        sid = it.get("source_id") or by_domain.get(it.get("domain") or "")
        if (not it.get("aggregator") and sid and sid not in LONG_FORM_ONLY and not CUE.search(it["title"] or "")
                and not ANALYSIS_PATH.search(it["url"] or "")):
            continue           # a search hit from a daily outlet with no sign of analysis
        long_ = bool(it.get("aggregator")) or sid in NARRATIVE_SOURCES
        cands.append(dict(it, source_id=sid, outlet=(srcs.get(sid) or {}).get("name") or it.get("outlet"),
                          cue=bool(CUE.search(it["title"] or "")), long_form=True,
                          kind="long" if long_ else "analysis"))

    now_dt = datetime.now(timezone.utc)
    seen, scored = set(), []
    for cd in cands:
        key = re.sub(r"\W+", " ", (cd["title"] or "").lower())[:70]
        if not cd["title"] or not cd["url"] or key in seen or cd["url"] in seen or NOT_LONG.search(cd["title"]):
            continue
        seen.update((key, cd["url"]))
        text = cd["title"] + " " + cd["summary"]
        if OFF_TOPIC_PATH.search(cd["url"]) or WIRE_BYLINE.search(cd.get("author") or ""):
            continue           # a culture section, or a news agency dispatch republished by the outlet
        pol = len(POLITICS.findall(text))
        off = len(OFF_TOPIC.findall(text))
        data = len(DATA_CUE.findall(text))
        kws = _kwset(text) - common
        related = [c for c, ck in current if len(kws & ck) >= 2]
        heat = sum(len(c["outlets"]) for c in related)
        if cd.get("aggregator") == "electric-typewriter" and not any(len(kws & ck) >= 3 for _, ck in current):
            continue           # a classic from a themed collection: only when it clearly bears on today's news
        if (pol == 0 and not related) or off > pol:
            continue           # not news, politics or the economy
        try:
            age = (now_dt - datetime.fromisoformat(cd["published"])).total_seconds() / 86400 if cd.get("published") else 3
        except (TypeError, ValueError):
            age = 3
        if age > days and not cd.get("aggregator"):
            continue           # an old piece still sitting in a feed
        topic = topic_of(text, cd["title"])
        src = srcs.get(cd["source_id"]) or {}
        pc1 = ((src.get("scores") or {}).get("reliability") or {}).get("pc1") or cd.get("pc1") or 0.5
        mine = cd["source_id"] in lr_ids
        score = (0.5 if cd["title"].rstrip().endswith("?") else 0) + (1.2 * heat ** 0.5 + 0.4 * min(pol, 4) + (1.5 if cd["long_form"] else 0) + (0.8 if cd["cue"] else 0)
                 + (0.6 * min(data, 3) if cd["kind"] == "analysis" else 0) + min(len(cd["summary"]) / 300, 1)
                 + (0.8 if cd["kind"] == "analysis" and topic == "Economy & finance" else 0)
                 + 2 * pc1 - 0.08 * min(age, days) + (2 if mine else 0))
        scored.append((score, dict(cd, mine=mine, pc1=pc1, score=round(score, 2), topic=topic,
                                   related=[c["title"] for c in related[:2]],
                                   related_cids=[c["cid"] for c in related[:2]], pol=pol, data=data)))
    scored.sort(key=lambda t: t[0], reverse=True)

    def pick(items, n, per_outlet=1, per_mine=3, min_suggested=4):
        """Best first, spread across outlets and topics. Your outlets get one piece each first; then each
        round takes the best remaining piece of each topic, keeping room for at least `min_suggested`
        pieces from other outlets (when there are any)."""
        pool = [it for _, it in items]
        n_sugg = sum(1 for it in pool if not it["mine"])
        max_mine = n - min(min_suggested, n_sugg)
        out, taken, outlets, topics = [], set(), Counter(), Counter()

        def ok(it):
            o = it["outlet"] or it["url"]
            if id(it) in taken or outlets[o] >= (per_mine if it["mine"] else per_outlet):
                return False
            return not (it["mine"] and sum(x["mine"] for x in out) >= max_mine)

        def add(it):
            out.append(it); taken.add(id(it)); outlets[it["outlet"] or it["url"]] += 1; topics[it["topic"]] += 1
        for it in pool:                                     # one piece from each of your outlets
            if it["mine"] and not outlets[it["outlet"] or it["url"]] and ok(it) and len(out) < n // 2:
                add(it)
        while len(out) < n:
            added = False
            for name in sorted({it["topic"] for it in pool}, key=lambda t: topics[t] / TOPIC_WEIGHT.get(t, 1)):
                for _ in range(TOPIC_WEIGHT.get(name, 1)):
                    it = next((x for x in pool if x["topic"] == name and ok(x)), None)
                    if it and len(out) < n:
                        add(it); added = True
            if not added:
                break
        return sorted(out, key=lambda it: -it["score"])
    sections = {}
    for kind in ("analysis", "long"):
        sections[kind] = pick([t for t in scored if t[1]["kind"] == kind], n_analysis if kind == "analysis" else n_each)
        for it in sections[kind]:
            it["explainer"] = first_sentence(it["summary"]) or (
                f"Relates to today's story “{it['related'][0]}”." if it["related"] else "")
            it["explainer_by"] = "outlet" if it["summary"] else ("related" if it["related"] else "")
    return {"analysis": sections["analysis"], "long": sections["long"], "lr_ids": sorted(lr_ids),
            "aggregators": sorted(aggregator_ids(cfg)), "n_candidates": len(cands), "days": days}


def apply_written_list(lrs, out):
    """Merge Claude's one-sentence explainers (and authors it found) into the list."""
    if not lrs or not out or out.get("error"):
        return lrs
    items = all_items(lrs)
    drop = set()
    for w in out.get("items", []):
        i = w.get("i")
        if not isinstance(i, int) or not 0 <= i < len(items):
            continue
        it = items[i]
        if w.get("explainer"):
            it["explainer"], it["explainer_by"] = w["explainer"].strip(), "claude"
        if not it.get("author") and (w.get("author") or "").strip():
            it["author"], it["author_by"] = w["author"].strip(), "web search"
        if w.get("news_politics") is False:
            drop.add(id(it))
    for k in ("analysis", "long", "mine", "more"):
        if k in lrs:
            lrs[k] = [it for it in lrs[k] if id(it) not in drop]
    lrs["written_by"] = out.get("model")
    return lrs


# ---------------------------------------------------------------- written text

def material(b, figures):
    """Numbered references for the writer: S# = stories, D# = data series."""
    refs, stories, data = {}, [], []
    i = 0
    for key, label in SECTIONS:
        for c in b["sections"][key][:7]:
            i += 1
            ref = f"S{i}"
            refs[ref] = {"kind": "story", "title": c["title"], "url": c["url"], "cid": c["cid"],
                         "outlets": c["outlets"], "section": key}
            stories.append((ref, key, c))
    j = 0
    for key, figs in figures.items():
        for f in figs:
            j += 1
            ref = f"D{j}"
            refs[ref] = {"kind": "data", "title": f["name"], "url": f["docs_url"], "id": f["id"], "section": key}
            data.append((ref, key, f))
    return refs, stories, data


def fallback_text(b, refs, srcs):
    """Without Claude: short paragraphs assembled from headlines and the outlets' own summaries."""
    out = {}
    by_section = {}
    for ref, r in refs.items():
        if r["kind"] == "story":
            by_section.setdefault(r["section"], []).append(ref)
    for key, _ in SECTIONS:
        paras = []
        stories = by_section.get(key, [])
        cards = {c["cid"]: c for c in b["sections"][key]}
        for n, ref in enumerate(stories[:4]):
            r = refs[ref]
            c = cards.get(r["cid"]) or {}
            names = [srcs[o]["name"] for o in r["outlets"] if o in srcs]
            who = ", ".join(names[:3]) + (f" and {len(names) - 3} other outlets" if len(names) > 3 else "")
            lead = ("The most widely reported story" if n == 0 else "Also reported") + f": {r['title']}"
            words = (c.get("summary") or "").split(". ")[0].strip().split()
            summ = " ".join(words[:25]) + ("…" if len(words) > 25 else "")   # keep the outlet's own words short
            text = f"{lead} ({who})." + (f" {summ.rstrip('.')}." if summ and len(summ) > 30 else "")
            paras.append({"text": text, "sources": [ref]})
        out[key] = {"headline": "", "paragraphs": paras}
    return out


def save(conn, data):
    ensure_schema(conn)
    conn.execute("INSERT INTO briefings (day, built, data) VALUES (?,?,?) "
                 "ON CONFLICT(day) DO UPDATE SET built=excluded.built, data=excluded.data, analysis=NULL",
                 (data["day"], data["built"], dumps(data)))
    conn.commit()


def load(conn, day):
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM briefings WHERE day=?", (day,)).fetchone()
    if not row:
        return None, None
    return json.loads(row["data"]), (json.loads(row["analysis"]) if row["analysis"] else None)
