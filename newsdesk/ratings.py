"""Published, research-grade ratings looked up by domain (see ratings/README.md).

- Reliability: Lin et al. (2023), PNAS Nexus, aggregate "PC1" quality score, 0-1.
- Audience lean: Robertson et al. (2018), CSCW, US partisan audience score, -1..+1.

Both are loaded once into memory. An outlet's score comes from the first of its
domains found in a dataset (an exact domain match, then its parent domain).
"""
import csv
import os
from functools import lru_cache

LIN = {
    "name": "Lin et al. 2023 (PNAS Nexus)",
    "url": "https://doi.org/10.1093/pnasnexus/pgad286",
    "what": "Aggregate of 16 rating sets from NewsGuard, Media Bias/Fact Check, Ad Fontes Media, "
            "professional fact-checkers, Lasser et al. and the Iffy index; 0 = lowest quality, 1 = highest. "
            "Ratings from 2022; gaps imputed from the raters that covered the site.",
}
ROBERTSON = {
    "name": "Robertson et al. 2018 (CSCW)",
    "url": "https://doi.org/10.1145/3274417",
    "what": "Which US partisans share the site on Twitter (2017): -1 only Democrats, +1 only Republicans. "
            "Measures the US audience, not the content; weak signal for non-US outlets.",
}


def _dir(base_dir):
    return os.path.join(base_dir, "ratings")


@lru_cache(maxsize=4)
def _tables(base_dir):
    lin, lean = {}, {}
    p = os.path.join(_dir(base_dir), "lin2023_domain_quality.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lin[r["domain"]] = {
                    "pc1": float(r["pc1"]),
                    "afm_unbias": float(r["afm_unbias"]) if r["afm_unbias"] else None,
                    "mbfc_unbias": float(r["mbfc_unbias"]) if r["mbfc_unbias"] else None,
                }
    p = os.path.join(_dir(base_dir), "robertson2018_audience_lean.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lean[r["domain"]] = {
                    "score": float(r["score"]),
                    "accounts": int(r["n_accts"] or 0),
                    "allsides": float(r["allsides_score"]) if r["allsides_score"] else None,
                }
    return lin, lean


def _find(table, domains):
    for d in domains or []:
        d = d.lower().removeprefix("www.")
        parts = d.split(".")
        for i in range(len(parts) - 1):           # news.bbc.co.uk -> bbc.co.uk -> co.uk
            cand = ".".join(parts[i:])
            if cand.count(".") == 0:
                break
            if cand in table:
                return cand, table[cand]
    return None, None


def reliability_band(pc1):
    if pc1 is None:
        return None
    for limit, label, cls in ((0.85, "Very high", "vhigh"), (0.70, "High", "high"),
                              (0.50, "Mixed", "mixed"), (0.30, "Low", "low")):
        if pc1 >= limit:
            return {"label": label, "cls": cls}
    return {"label": "Very low", "cls": "vlow"}


def lean_band(score):
    if score is None:
        return None
    if score <= -0.6:
        return {"label": "Left", "cls": "left"}
    if score <= -0.2:
        return {"label": "Lean left", "cls": "lleft"}
    if score < 0.2:
        return {"label": "Centre", "cls": "centre"}
    if score < 0.6:
        return {"label": "Lean right", "cls": "lright"}
    return {"label": "Right", "cls": "right"}


def scores_for(base_dir, domains):
    """{'reliability': {...} or None, 'lean': {...} or None} for an outlet's domains."""
    lin, lean = _tables(base_dir)
    out = {"reliability": None, "lean": None}
    dom, r = _find(lin, domains)
    if r:
        out["reliability"] = dict(r, domain=dom, band=reliability_band(r["pc1"]), **{"source": LIN})
    dom, l = _find(lean, domains)
    if l:
        out["lean"] = dict(l, domain=dom, band=lean_band(l["score"]),
                           allsides_band=lean_band(l["allsides"]), **{"source": ROBERTSON})
    return out
