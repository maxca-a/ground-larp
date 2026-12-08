"""Offline machine translation into English: headlines, summaries and full texts.

Outlets whose `language:` in sources.yaml is not in `translation.keep` (config.yaml) are translated
on this machine with the open OPUS-MT / Argos Translate models, run by CTranslate2 on the CPU.
Nothing is sent anywhere and it costs nothing; a language's model is ~300 MB on disk and as much in
memory once used (at most two are kept loaded).

Optional. It needs the packages in requirements.txt (ctranslate2, sentencepiece, sacremoses,
subword-nmt) and each language's model, installed with `python -m newsdesk translation install es`.
Without them, articles stay in their original language and nothing breaks.

Headlines are translated after each fetch (`pending`): the English headline replaces the original
in `articles.title` (the original moves to `title_orig`), so story grouping, tabs and the map work
on English words. Full texts are translated when you open them in the reader, and cached.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from collections import OrderedDict
from datetime import datetime, timezone

import requests

INDEX = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
PACKAGES = ("ctranslate2", "sentencepiece", "sacremoses", "subword_nmt")
NAMES = {"ar": "Arabic", "az": "Azerbaijani", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan",
         "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek", "es": "Spanish", "et": "Estonian",
         "fa": "Persian", "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian",
         "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean", "lt": "Lithuanian",
         "lv": "Latvian", "ms": "Malay", "nb": "Norwegian", "nl": "Dutch", "pl": "Polish", "pt": "Portuguese",
         "ro": "Romanian", "ru": "Russian", "sk": "Slovak", "sl": "Slovenian", "sq": "Albanian",
         "sv": "Swedish", "sw": "Swahili", "th": "Thai", "tl": "Tagalog", "tr": "Turkish", "uk": "Ukrainian",
         "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese", "en": "English"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS translations (
    key      TEXT PRIMARY KEY,      -- sha1 of language + original text
    lang     TEXT NOT NULL,
    created  TEXT NOT NULL,
    text     TEXT NOT NULL          -- the English translation
);
"""

_lock = threading.Lock()            # one translation at a time: it uses the CPU fully
_loaded = OrderedDict()             # lang -> (translator, encode, decode); at most 2 in memory


def name(lang):
    return NAMES.get(lang or "", lang or "")


def settings(cfg):
    t = cfg.get("translation") or {}
    return {"enabled": t.get("enabled", True), "keep": set(t.get("keep") or ["en"]),
            "threads": int(t.get("threads", 2)), "per_run": int(t.get("per_run", 400))}


def model_root(cfg):
    return os.path.join(cfg.get("base_dir", "."), "models", "translate")


def model_dir(cfg, lang):
    return os.path.join(model_root(cfg), f"{lang}_en")


def packages_missing():
    return [p for p in PACKAGES if importlib.util.find_spec(p) is None]


def installed(cfg):
    root = model_root(cfg)
    if not os.path.isdir(root):
        return []
    return sorted(d[:-3] for d in os.listdir(root)
                  if d.endswith("_en") and os.path.isdir(os.path.join(root, d, "model")))


def wanted(cfg, lang):
    """Should text in this language be translated (setting on, not kept as published)?"""
    s = settings(cfg)
    return bool(lang) and s["enabled"] and lang not in s["keep"]


def can_translate(cfg, lang):
    return wanted(cfg, lang) and os.path.isdir(os.path.join(model_dir(cfg, lang), "model")) \
        and not packages_missing()


# ---------------------------------------------------------------- the model

def _load(cfg, lang):
    if lang in _loaded:
        _loaded.move_to_end(lang)
        return _loaded[lang]
    import ctranslate2
    d = model_dir(cfg, lang)
    # compute_type "default": the model as published. int8 compression breaks some of these models
    # (the Spanish one answers "mainstremainstre…").
    tr = ctranslate2.Translator(os.path.join(d, "model"), device="cpu", compute_type="default",
                                inter_threads=1, intra_threads=settings(cfg)["threads"])
    if os.path.exists(os.path.join(d, "sentencepiece.model")):
        import sentencepiece
        sp = sentencepiece.SentencePieceProcessor(model_file=os.path.join(d, "sentencepiece.model"))
        encode = lambda s: sp.encode(s, out_type=str)
        decode = lambda toks: "".join(toks).replace("\u2581", " ").strip()   # target pieces aren't in sp's vocabulary
    else:      # older OPUS-MT packages: Moses tokenizer + BPE codes (bpe.model)
        from sacremoses import MosesDetokenizer, MosesPunctNormalizer, MosesTokenizer
        from subword_nmt.apply_bpe import BPE
        norm, tok, detok = MosesPunctNormalizer(lang), MosesTokenizer(lang), MosesDetokenizer("en")
        with open(os.path.join(d, "bpe.model"), encoding="utf-8") as fh:
            bpe = BPE(fh)
        # as the model was trained: XML-escaped quotes, hyphens split into @-@
        encode = lambda s: bpe.segment_tokens(tok.tokenize(norm.normalize(s), escape=True,
                                                           aggressive_dash_splits=True))
        decode = lambda toks: detok.detokenize(" ".join(toks).replace("@@ ", "").split())
    _loaded[lang] = (tr, encode, decode)
    while len(_loaded) > 2:
        _loaded.popitem(last=False)
    return _loaded[lang]


SENTENCE = re.compile(r"(?<=[.!?。！？؟])\s+")


def _sentences(text):
    """Models are trained on single sentences: split, and cut very long ones."""
    out = []
    for s in SENTENCE.split(text.strip()):
        words = s.split()
        for i in range(0, len(words), 120):
            out.append(" ".join(words[i:i + 120]))
    return [s for s in out if s]


def translate_many(cfg, texts, lang):
    """Translate a list of texts (headlines or paragraphs). Returns None if it can't."""
    if not texts or not can_translate(cfg, lang):
        return None
    with _lock:
        tr, encode, decode = _load(cfg, lang)
        pieces, spans = [], []
        for t in texts:
            sents = _sentences(t or "")
            spans.append((len(pieces), len(pieces) + len(sents)))
            pieces += sents
        out = []
        for i in range(0, len(pieces), 32):
            batch = [encode(s) for s in pieces[i:i + 32]]
            res = tr.translate_batch(batch, beam_size=2, max_decoding_length=300)
            out += [decode(r.hypotheses[0]) for r in res]
    bad = [i for i, (src, dst) in enumerate(zip(pieces, out)) if _garbled(src, dst)]
    if len(bad) > len(out) // 2:
        return None             # a broken model: better to keep the originals than show nonsense
    for i in bad:
        out[i] = pieces[i]      # one odd sentence: keep it as it was
    return [" ".join(out[a:b]) for a, b in spans]


def _garbled(src, dst):
    """Output much longer than the input, or one short chunk repeated over and over."""
    if len(dst) > 3 * len(src) + 40:
        return True
    words = dst.split()
    return len(words) >= 8 and len(set(words)) <= len(words) // 4


def _key(lang, text):
    return hashlib.sha1(f"{lang}\n{text}".encode()).hexdigest()


def full_text(conn, cfg, text, lang):
    """Translate an article's full text paragraph by paragraph, cached. None if it can't."""
    if not text or not can_translate(cfg, lang):
        return None
    k = _key(lang, text)
    row = conn.execute("SELECT text FROM translations WHERE key=?", (k,)).fetchone()
    if row:
        return row["text"]
    paras = [p for p in text.split("\n") if p.strip()]
    done = translate_many(cfg, paras, lang)
    if done is None:
        return None
    out = "\n".join(done)
    conn.execute("INSERT OR REPLACE INTO translations (key, lang, created, text) VALUES (?,?,?,?)",
                 (k, lang, datetime.now(timezone.utc).replace(microsecond=0).isoformat(), out))
    conn.commit()
    return out


def pending(conn, cfg, log=print):
    """Translate the headlines and summaries of articles fetched in another language."""
    from . import fetcher
    from .db import dumps
    s = settings(cfg)
    if not s["enabled"] or packages_missing():
        return 0
    langs = [l for l in installed(cfg) if wanted(cfg, l)]
    if not langs:
        return 0
    done = 0
    for lang in langs:
        rows = conn.execute(
            f"""SELECT a.id, a.title, a.summary, a.via_feed FROM articles a JOIN sources s ON s.id=a.source_id
                WHERE s.language=? AND a.title_orig IS NULL ORDER BY a.id DESC LIMIT ?""",
            (lang, s["per_run"])).fetchall()
        if not rows:
            continue
        texts = [r["title"] for r in rows] + [r["summary"] or "" for r in rows]
        out = translate_many(cfg, texts, lang)
        if out is None:
            continue
        titles, summaries = out[:len(rows)], out[len(rows):]
        for r, t, sm in zip(rows, titles, summaries):
            feed = conn.execute("SELECT * FROM feeds WHERE url=?", (r["via_feed"],)).fetchone()
            toks = fetcher.tokens(t)
            conn.execute("""UPDATE articles SET title_orig=title, summary_orig=summary, title=?, summary=?,
                            title_tokens=?, topics=? WHERE id=?""",
                         (t, sm if r["summary"] else r["summary"], " ".join(toks),
                          dumps(fetcher.tags_for(t + " " + (sm or ""), feed or {}, cfg)), r["id"]))
            # it was grouped on foreign words: group it again on the English headline,
            # unless other articles have already joined its story
            alone = conn.execute("SELECT COUNT(*) FROM articles WHERE cluster_id=(SELECT cluster_id FROM articles "
                                 "WHERE id=?) AND id!=?", (r["id"], r["id"])).fetchone()[0] == 0
            if alone:
                fetcher.assign_cluster(conn, r["id"], toks, cfg.get("cluster_window_hours", 72))
        conn.commit()
        done += len(rows)
        log(f"  [ok] {len(rows)} headlines translated from {name(lang)}")
    return done


# ---------------------------------------------------------------- installing models

def available_models():
    idx = requests.get(INDEX, timeout=30).json()
    return {p["from_code"]: p for p in idx if p.get("to_code") == "en"}


def install(cfg, lang, log=print):
    """Download a language's model into models/translate/<lang>_en (keeps only what is used)."""
    pkg = available_models().get(lang)
    if not pkg:
        raise SystemExit(f"no offline model for '{lang}' into English")
    dest = model_dir(cfg, lang)
    os.makedirs(model_root(cfg), exist_ok=True)
    with tempfile.TemporaryDirectory(dir=model_root(cfg)) as tmp:
        zpath = os.path.join(tmp, "pkg.zip")
        log(f"downloading {name(lang)} → English ({pkg['links'][0]}) …")
        with requests.get(pkg["links"][0], stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(zpath, "wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    fh.write(chunk)
        new = os.path.join(tmp, "new")
        with zipfile.ZipFile(zpath) as z:
            for m in z.namelist():
                parts = m.split("/", 1)
                rel = parts[1] if len(parts) == 2 else ""
                if not rel or m.endswith("/") or ".." in rel.split("/"):
                    continue
                if rel.startswith("model/") or rel in ("sentencepiece.model", "bpe.model", "metadata.json",
                                                         "README.md"):
                    target = os.path.join(new, rel)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(m) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
        if not os.path.isdir(os.path.join(new, "model")):
            raise SystemExit("unexpected package layout: no model/ folder")
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        os.rename(new, dest)
    log(f"installed in {dest}")


def remove(cfg, lang):
    shutil.rmtree(model_dir(cfg, lang), ignore_errors=True)


def status(conn, cfg):
    """Languages your outlets publish in, and whether each is translated here."""
    rows = conn.execute("SELECT language, COUNT(*) n, GROUP_CONCAT(name, ', ') names FROM sources "
                        "WHERE vetted=1 AND language IS NOT NULL AND language!='en' GROUP BY language").fetchall()
    have = set(installed(cfg))
    return [{"lang": r["language"], "name": name(r["language"]), "outlets": r["names"], "n": r["n"],
             "keep": not wanted(cfg, r["language"]), "installed": r["language"] in have} for r in rows]
