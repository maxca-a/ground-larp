"""Writes edits made in the web UI back to sources.yaml and config.yaml.

Uses ruamel.yaml in round-trip mode so your comments, key order and layout survive.
Each save keeps the previous version next to the file as <name>.bak and replaces the
file atomically, so a crash mid-write cannot leave a half-written file.
"""
import io
import os
import re
import shutil
from datetime import date

import yaml as pyyaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

SPECIAL = re.compile(r"[:?#&,{}\[\]'\"%@!*|>]")

OWNERSHIP_KEYS = ["owner", "parent", "type", "funding", "independence", "independence_note", "checked_on", "notes"]
LEAN_KEYS = ["rating", "rater", "url", "notes", "status"]


def _yaml():
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096          # never re-wrap long lines
    y.indent(mapping=2, sequence=2, offset=0)   # top-level "- id:" stays at column 0
    return y


def _load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        data = _yaml().load(fh)
    return default if data is None else data


def _save(path, data):
    buf = io.StringIO()
    _yaml().dump(data, buf)
    try:   # never write a file the app's own loader can't read back
        pyyaml.safe_load(buf.getvalue())
    except pyyaml.YAMLError as exc:
        raise ValueError(f"Not saved: the edit would produce a file that can't be read ({exc}).") from exc
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(buf.getvalue())
    os.replace(tmp, path)


def _flow(items):
    seq = CommentedSeq(_q(i) for i in items)
    seq.fa.set_flow_style()
    return seq


def _q(v):
    """Quote strings that would be ambiguous inside a {flow: mapping}."""
    return DoubleQuotedScalarString(v) if isinstance(v, str) and SPECIAL.search(v) else v


def _flow_map(d):
    m = CommentedMap((k, _q(v)) for k, v in d.items() if v not in (None, ""))
    m.fa.set_flow_style()
    return m


def _date_or_text(v):
    v = (v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return date.fromisoformat(v)
    return v or None


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


# ---------------------------------------------------------------- sources.yaml

def sources_path(base_dir):
    return os.path.join(base_dir, "sources.yaml")


def get_source(base_dir, sid):
    for s in _load(sources_path(base_dir), []):
        if s.get("id") == sid:
            return s
    return None


def save_source(base_dir, original_id, form):
    """Create or update one outlet. `form` is a plain dict (see source_from_form).
    Returns the outlet's id. Raises ValueError with a readable message on bad input."""
    path = sources_path(base_dir)
    data = _load(path, CommentedSeq())
    new = form
    if not new["id"] or not new["name"]:
        raise ValueError("An outlet needs an id and a name.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", new["id"]):
        raise ValueError("The id may only use lowercase letters, digits, dots and dashes.")
    clash = [s for s in data if s.get("id") == new["id"] and s.get("id") != original_id]
    if clash:
        raise ValueError(f"Another outlet already uses the id '{new['id']}'.")

    entry = next((s for s in data if original_id and s.get("id") == original_id), None)
    if entry is None:
        entry = CommentedMap()
        data.append(entry)
        if len(data) > 1:   # blank line between outlets, like the rest of the file
            data.yaml_set_comment_before_after_key(len(data) - 1, before="\n")

    entry["id"] = new["id"]
    entry["name"] = new["name"]
    for key in ("homepage", "country", "region"):
        if new.get(key):
            entry[key] = new[key]
        elif key in entry:
            del entry[key]
    entry["domains"] = _flow(new["domains"])

    old_labels = {}
    for f in entry.get("feeds") or []:
        if isinstance(f, dict):
            old_labels[f.get("url")] = f.get("label")
    feeds = CommentedSeq()
    for url in new["feeds"]:
        feeds.append(_flow_map({"url": url, "label": old_labels[url]}) if old_labels.get(url) else url)
    entry["feeds"] = feeds

    own = entry.get("ownership")
    if not isinstance(own, CommentedMap):
        own = CommentedMap()
    for key in OWNERSHIP_KEYS:
        val = _date_or_text(new["ownership"].get(key)) if key == "checked_on" else new["ownership"].get(key)
        if val:
            own[key] = val
        elif key in own:
            del own[key]
    own["citations"] = CommentedSeq(_flow_map({"url": c["url"], "title": c.get("title"),
                                               "date": _date_or_text(c.get("date"))})
                                    for c in new["citations"])
    entry["ownership"] = own

    rel = CommentedSeq()
    for r in new["reliability"]:
        m = CommentedMap()
        for key in ("rater", "rating", "url", "notes", "status", "checked_on"):
            val = _date_or_text(r.get(key)) if key == "checked_on" else r.get(key)
            if val:
                m[key] = val
        rel.append(m)
    entry["reliability"] = rel
    lean = {k: v for k, v in (new.get("lean") or {}).items() if v}
    if lean.get("rating"):
        entry["lean"] = _flow_map(lean)
    elif "lean" in entry:
        del entry["lean"]
    _save(path, data)
    return new["id"]


def delete_source(base_dir, sid):
    path = sources_path(base_dir)
    data = _load(path, CommentedSeq())
    for i, s in enumerate(data):
        if s.get("id") == sid:
            del data[i]
            _save(path, data)
            return True
    return False


def source_from_form(f):
    """Turn the edit form (a werkzeug MultiDict) into the dict save_source expects."""
    def lines(name):
        return [x.strip() for x in re.split(r"[\n,]", f.get(name, "")) if x.strip()]

    def rows(prefix, fields):
        cols = {k: f.getlist(f"{prefix}_{k}") for k in fields}
        out = []
        for i in range(max((len(v) for v in cols.values()), default=0)):
            row = {k: (cols[k][i].strip() if i < len(cols[k]) else "") for k in fields}
            if any(row.values()):
                out.append(row)
        return out

    return {
        "id": f.get("id", "").strip().lower(),
        "name": f.get("name", "").strip(),
        "homepage": f.get("homepage", "").strip(),
        "country": f.get("country", "").strip().upper(),
        "region": f.get("region", "").strip(),
        "lean": {k: f.get(f"lean_{k}", "").strip() for k in LEAN_KEYS},
        "domains": [d.lower().removeprefix("www.") for d in lines("domains")],
        "feeds": [x.strip() for x in f.get("feeds", "").splitlines() if x.strip()],
        "ownership": {k: f.get(f"own_{k}", "").strip() for k in OWNERSHIP_KEYS},
        "citations": [c for c in rows("cit", ["url", "title", "date"]) if c["url"]],
        "reliability": [r for r in rows("rel", ["rater", "rating", "url", "notes", "status", "checked_on"])
                        if r["rater"] or r["rating"]],
    }


# ---------------------------------------------------------------- config.yaml tabs

def config_path(base_dir):
    return os.path.join(base_dir, "config.yaml")


def save_tab(base_dir, original_name, name, keywords, search):
    """Create, rename or update a tab. Stored as {keywords: [...], search: "..."}."""
    name = (name or "").strip().lower()
    if not name:
        raise ValueError("A tab needs a name.")
    if not re.fullmatch(r"[\w][\w &'-]*", name):
        raise ValueError("Tab names may use letters, digits, spaces, '&', apostrophes and dashes.")
    if not keywords and not search:
        raise ValueError("Give the tab some keywords, a search, or both.")
    path = config_path(base_dir)
    cfg = _load(path, CommentedMap())
    topics = cfg.get("topics")
    if not isinstance(topics, CommentedMap):
        topics = CommentedMap()
        cfg["topics"] = topics
    if name != original_name and name in topics:
        raise ValueError(f"There is already a tab called '{name}'.")
    spec = CommentedMap()
    spec["keywords"] = _flow(keywords)
    if search:
        spec["search"] = search
    if original_name and original_name in topics and original_name != name:
        pos = list(topics).index(original_name)
        del topics[original_name]
        topics.insert(pos, name, spec)
    elif name in topics:
        topics[name] = spec
    else:
        topics[name] = spec
    _save(path, cfg)
    return name


def delete_tab(base_dir, name):
    path = config_path(base_dir)
    cfg = _load(path, CommentedMap())
    if name in (cfg.get("topics") or {}):
        del cfg["topics"][name]
        _save(path, cfg)
        return True
    return False


def move_tab(base_dir, name, step):
    """Move a tab left (-1) or right (+1) in the tab bar."""
    path = config_path(base_dir)
    cfg = _load(path, CommentedMap())
    topics = cfg.get("topics") or CommentedMap()
    keys = list(topics)
    if name not in keys:
        return
    i = keys.index(name)
    j = max(0, min(len(keys) - 1, i + step))
    if i == j:
        return
    spec = topics[name]
    del topics[name]
    topics.insert(j, name, spec)
    _save(path, cfg)


# ---------------------------------------------------------------- journalists.yaml

def journalists_path(base_dir):
    return os.path.join(base_dir, "journalists.yaml")


def get_journalist(base_dir, jid):
    return next((p for p in _load(journalists_path(base_dir), []) if p.get("id") == jid), None)


def journalist_from_form(f):
    out = {k: f.get(k, "").strip() for k in
           ("id", "name", "outlet", "outlet_name", "role", "beat", "country", "bluesky", "mastodon", "x",
            "substack", "website", "notes")}
    out["id"] = out["id"].lower() or slug(out["name"])
    out["bluesky"] = out["bluesky"].lstrip("@").removeprefix("https://bsky.app/profile/")
    out["x"] = out["x"].lstrip("@")
    out["substack"] = re.sub(r"^https?://|\.substack\.com/?$|/$", "", out["substack"])
    out["lean"] = {k: f.get(f"lean_{k}", "").strip() for k in LEAN_KEYS}
    return out


def save_journalist(base_dir, original_id, p):
    if not p["name"]:
        raise ValueError("A journalist needs a name.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", p["id"]):
        raise ValueError("The id may only use lowercase letters, digits and dashes.")
    if p["mastodon"] and not re.fullmatch(r"@?[^@\s]+@[^@\s]+\.[^@\s]+", p["mastodon"]):
        raise ValueError("Mastodon accounts look like @user@server.social.")
    path = journalists_path(base_dir)
    data = _load(path, CommentedSeq())
    if any(x.get("id") == p["id"] and x.get("id") != original_id for x in data):
        raise ValueError(f"Another journalist already uses the id '{p['id']}'.")
    entry = next((x for x in data if original_id and x.get("id") == original_id), None)
    if entry is None:
        entry = CommentedMap()
        data.append(entry)
        if len(data) > 1:
            data.yaml_set_comment_before_after_key(len(data) - 1, before="\n")
    for k in ("id", "name", "outlet", "outlet_name", "role", "beat", "country", "bluesky", "mastodon", "x",
              "substack", "website", "notes"):
        if p.get(k):
            entry[k] = p[k]
        elif k in entry:
            del entry[k]
    lean = {k: v for k, v in (p.get("lean") or {}).items() if v}
    if lean.get("rating"):
        entry["lean"] = _flow_map(lean)
    elif "lean" in entry:
        del entry["lean"]
    _save(path, data)
    return p["id"]


def delete_journalist(base_dir, jid):
    path = journalists_path(base_dir)
    data = _load(path, CommentedSeq())
    for i, p in enumerate(data):
        if p.get("id") == jid:
            del data[i]
            _save(path, data)
            return True
    return False


# ---------------------------------------------------------------- config.yaml: other settings

def save_config_value(base_dir, key, value):
    """Set one top-level key in config.yaml (comments elsewhere are kept)."""
    path = config_path(base_dir)
    cfg = _load(path, CommentedMap())
    cfg[key] = value
    _save(path, cfg)


def briefing_outlets_value(ids):
    m = CommentedMap()
    m["outlets"] = _flow(sorted(ids))
    return m


def save_briefing_list(base_dir, key, ids):
    """Set one list inside config.yaml → briefing (e.g. long_reads), keeping its other keys."""
    path = config_path(base_dir)
    cfg = _load(path, CommentedMap())
    b = cfg.get("briefing")
    if not isinstance(b, dict):
        b = CommentedMap()
    b[key] = _flow(sorted(set(ids)))
    cfg["briefing"] = b
    _save(path, cfg)
