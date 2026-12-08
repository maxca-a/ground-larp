"""Flask web interface. On the laptop it listens on 127.0.0.1 only; the home server runs it on
every interface (serve --host 0.0.0.0 --server), see deploy/."""
import json
import os
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from flask import Flask, abort, g, redirect, render_template, request, url_for

from . import ai, briefing as bf, dashboard, retention, smry, xcheck, charts, data, editor, fetcher, journalists as jn, ratings, registry, research
from .db import connect, loads, now

OWNERSHIP_LABELS = {
    "public_broadcaster": "Public broadcaster",
    "state_owned": "State-owned / state-funded",
    "nonprofit": "Nonprofit",
    "cooperative": "Cooperative",
    "public_company": "Publicly traded company",
    "family_controlled": "Family-controlled company",
    "private_company": "Private company",
    "trust": "Trust-owned",
    "endowment_fund": "Endowment fund / foundation",
    "journalist_owned": "Owned by its journalists",
    "employee_owned": "Majority employee-owned",
    "reader_funded": "Reader-funded company",
}
INDEPENDENCE = {
    "independent": "Independent",
    "partial": "Partly independent",
    "not": "Not independent",
}


def create_app(base_dir, server_mode=False):
    """server_mode: running on the home server (see deploy/): no Stop button, and Claude may
    not fetch web pages itself. Whether Claude is used at all is set in config(.local).yaml."""
    cfg = registry.load_config(base_dir)
    cfg["server_mode"] = server_mode
    app = Flask(__name__)
    app.config["NEWSDESK"] = cfg
    app.jinja_env.globals["server_mode"] = server_mode
    state = {"fetching": False, "last_run": None, "last_new": None}

    conn = connect(cfg["database"])
    registry.sync_sources(conn, base_dir, cfg)
    registry.sync_datasets(conn, base_dir)
    jn.sync(conn, base_dir)
    conn.close()

    def db():
        if "db" not in g:
            g.db = connect(cfg["database"])
        return g.db

    @app.teardown_appcontext
    def _close(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def run_fetch():
        """Runs in a background thread with its own DB connection."""
        if state["fetching"]:
            return
        state["fetching"] = True
        try:
            conn = connect(cfg["database"])
            registry.sync_sources(conn, base_dir, cfg)
            state["last_new"] = fetcher.fetch_all(conn, cfg, log=lambda *_: None)
            jn.sync(conn, base_dir)
            jn.fetch_posts(conn, cfg)
            state["last_run"] = now()
            conn.close()
        finally:
            state["fetching"] = False

    data_state = {"refreshing": False}

    def run_data_refresh(everything=False):
        """Data page series: those past their max age (or all), in a background thread."""
        if data_state["refreshing"]:
            return
        data_state["refreshing"] = True
        try:
            conn = connect(cfg["database"])
            registry.sync_datasets(conn, base_dir)
            if everything:
                data.refresh_datasets(conn, cfg, log=lambda *_: None)
            else:
                data.refresh_due(conn, cfg)
            conn.close()
        except Exception as exc:          # never let a data API stop the scheduler
            print(f"data refresh failed: {exc}", flush=True)
        finally:
            data_state["refreshing"] = False

    prune_daily = retention.Daily()

    def run_prune():
        try:
            conn = connect(cfg["database"])
            prune_daily(conn, cfg, log=lambda m: print(m, flush=True))
            conn.close()
        except Exception as exc:          # never let cleanup stop the scheduler
            print(f"retention failed: {exc}", flush=True)

    def scheduler():
        while True:
            run_fetch()
            run_data_refresh()
            run_prune()
            time.sleep(max(5, cfg["fetch_interval_minutes"]) * 60)

    app.start_scheduler = lambda: threading.Thread(target=scheduler, daemon=True).start()

    # ---------- template helpers ----------
    @app.template_filter("json")
    def _json(v, default=None):
        return loads(v, default if default is not None else [])

    @app.template_filter("ago")
    def _ago(iso):
        """'5 min ago' / '3 hours ago' / 'Dec 2' for a stored UTC timestamp."""
        try:
            t = datetime.fromisoformat(iso)
        except (TypeError, ValueError):
            return ""
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        mins = int((datetime.now(timezone.utc) - t).total_seconds() // 60)
        if mins < 1:
            return "just now"
        if mins < 60:
            return f"{mins} min ago"
        if mins < 24 * 60:
            h = mins // 60
            return f"{h} hour{'s' if h != 1 else ''} ago"
        return f"{t:%b} {t.day}"

    app.jinja_env.globals.update(line_chart=charts.line_chart, bar_chart=charts.bar_chart,
                                 lean_strip=charts.lean_strip)

    @app.template_filter("extract")
    def _extract(key, container):
        return container.get(key) or {"name": key}

    @app.template_filter("markdownish")
    def _markdownish(text):
        """Safe, minimal formatting for Claude's text: escape, then ## headings, **bold**, paragraphs."""
        from markupsafe import Markup, escape
        out = []
        for para in re.split(r"\n\s*\n", str(escape(text or ""))):
            para = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", para.strip())
            para = re.sub(r"\[([^\]]{1,200})\]\((https?://[^\s)]+)\)",
                          r'<a href="\2" target="_blank" rel="noreferrer" class="srclink">\1</a>', para)
            m = re.match(r"^#{1,4}\s*(.+)$", para)
            if m:
                out.append(f"<h4>{m.group(1)}</h4>")
            elif para.startswith("- "):
                out.append("<ul>" + "".join(f"<li>{li[2:]}</li>" for li in para.split("\n") if li.startswith("- ")) + "</ul>")
            elif para:
                out.append(f"<p>{para}</p>".replace("\n", "<br>"))
        return Markup("".join(out))

    @app.template_filter("short")
    def _short(iso):
        return (iso or "")[:16].replace("T", " ")

    @app.context_processor
    def _ctx():
        d = datetime.now()
        return {"state": state, "OWN": OWNERSHIP_LABELS, "INDEP": INDEPENDENCE,
                "LIN": ratings.LIN, "ROBERTSON": ratings.ROBERTSON,
                "topics_all": list(cfg.get("topics", {})),
                "today": f"{d:%A}, {d:%B} {d.day}, {d.year}"}

    def inclusion_of(d):
        """(included?, reason) for an outlet: your choice wins, then the defaults."""
        rel = d["scores"]["reliability"]
        if d["inclusion"] == "include":
            return True, "included by you"
        if d["inclusion"] == "exclude":
            return False, "excluded by you"
        if d["vetted"]:
            return True, "in your sources"
        floor = cfg.get("min_reliability", 0.7)
        if rel is None:
            return False, "found by a search; not rated by Lin et al. 2023"
        if rel["pc1"] < floor:
            return False, f"found by a search; reliability {rel['pc1']:.2f} is below your minimum {floor:.2f}"
        return True, f"found by a search; reliability {rel['pc1']:.2f} meets your minimum {floor:.2f}"

    def source_map(conn):
        out = {}
        for r in conn.execute("SELECT * FROM sources"):
            d = dict(r)
            d["ownership"] = loads(r["ownership"], {})
            d["reliability"] = loads(r["reliability"], [])
            d["domains"] = loads(r["domains"], [])
            d["lean_manual"] = loads(r["lean"], {})
            d["scores"] = ratings.scores_for(base_dir, d["domains"])
            d["independence"] = d["ownership"].get("independence")
            d["included"], d["inclusion_reason"] = inclusion_of(d)
            out[r["id"]] = d
        return out

    # ---------- routes ----------
    @app.route("/")
    def index():
        conn = db()
        topic = request.args.get("topic", "")
        outlets = request.args.get("outlets") or ("vetted" if request.args.get("vetted") == "1" else "included")
        vetted_only = outlets == "vetted"
        days = int(request.args.get("days", 2))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
        sql = ("SELECT a.* FROM articles a JOIN sources s ON s.id=a.source_id WHERE a.fetched >= ?")
        params = [cutoff]
        if topic:
            sql += " AND a.topics LIKE ?"
            params.append(f'%"{topic}"%')
        if vetted_only:
            sql += " AND s.vetted=1"
        sql += " ORDER BY COALESCE(a.published, a.fetched) DESC LIMIT 2000"
        rows = conn.execute(sql, params).fetchall()
        srcs = source_map(conn)
        if outlets == "included":
            rows = [r for r in rows if srcs[r["source_id"]]["included"]]
        hidden = sum(1 for s_ in srcs.values() if not s_["included"])
        clusters = {}
        for r in rows:
            cid = r["cluster_id"] or r["id"]
            clusters.setdefault(cid, []).append(r)
        stories = [story_card(cid, arts, srcs) for cid, arts in clusters.items()]
        # Rank: stories covered by more distinct outlets first, then most recent.
        stories.sort(key=lambda st: (len(st["outlets"]), st["when"]), reverse=True)
        stories = stories[:150]
        layout = front_page(stories, None if topic else list(cfg.get("topics", {})))
        return render_template("index.html", stories=stories, layout=layout, sources=srcs,
                               topic=topic, vetted_only=vetted_only, days=days, outlets=outlets,
                               hidden=hidden, total=len(rows))

    def story_card(cid, arts, srcs):
        """One front-page entry: a story cluster summarised for display."""
        outlets = list(dict.fromkeys(a["source_id"] for a in arts))
        # Picture: prefer one from a vetted outlet, then any article in the story that has one.
        with_img = sorted((a for a in arts if a["image"]),
                          key=lambda a: not srcs.get(a["source_id"], {}).get("vetted"))
        topics = []
        for a in arts:
            topics += [t for t in loads(a["topics"], []) if t not in topics]
        return {
            "cid": cid, "arts": arts, "lead": arts[0], "title": arts[0]["title"],
            "summary": next((a["summary"] for a in arts if a["summary"]), ""),
            "image": with_img[0]["image"] if with_img else None,
            "image_from": with_img[0]["source_id"] if with_img else None,
            "outlets": outlets, "topics": topics,
            "when": arts[0]["published"] or arts[0]["fetched"],
        }

    def front_page(stories, section_topics):
        """Split ranked stories into the blocks of a newspaper-style front page.

        lead: the top-ranked story with a picture (from the top five), shown large.
        side: the next four. grid: eight more. sections: per-topic rows of four
        (only when no topic filter is set). rest: everything not yet shown.
        """
        if not stories:
            return None
        pool = list(stories)
        lead = next((st for st in pool[:5] if st["image"]), pool[0])
        pool.remove(lead)
        side, grid, pool = pool[:4], pool[4:12], pool[12:]
        sections = []
        for t in section_topics or []:
            picks = [st for st in pool if t in st["topics"]][:4]
            if picks:
                sections.append((t, picks))
                pool = [st for st in pool if st not in picks]
        return {"lead": lead, "side": side, "grid": grid, "sections": sections, "rest": pool}

    @app.route("/story/<int:cid>")
    def story(cid):
        conn = db()
        arts = conn.execute("SELECT * FROM articles WHERE cluster_id=? ORDER BY published",
                            (cid,)).fetchall()
        if not arts:
            abort(404)
        srcs = source_map(conn)
        outlets = {a["source_id"] for a in arts}
        breakdown = {
            "Ownership type": Counter(OWNERSHIP_LABELS.get(srcs[s]["ownership"].get("type"), "Unknown / unvetted")
                                      for s in outlets),
            "Country": Counter(srcs[s]["country"] or "Unknown" for s in outlets),
            "Parent company": Counter(srcs[s]["ownership"].get("parent") or srcs[s]["ownership"].get("owner")
                                      or "Unknown" for s in outlets),
        }
        return render_template("story.html", arts=arts, sources=srcs, breakdown=breakdown,
                               sb=story_brief_view(cid))

    @app.route("/article/<int:aid>")
    def article(aid):
        conn = db()
        a = conn.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone() or abort(404)
        sb = story_brief_view(a["cluster_id"] or a["id"]) if a["cluster_id"] else None
        return render_template("article.html", a=a, src=source_map(conn)[a["source_id"]],
                               sb=sb, sources=source_map(conn))

    @app.route("/sources")
    def sources():
        conn = db()
        feeds = {}
        for f in conn.execute("SELECT * FROM feeds"):
            feeds.setdefault(f["source_id"], []).append(f)
        counts = dict(conn.execute("SELECT source_id, COUNT(*) FROM articles GROUP BY source_id").fetchall())
        show = request.args.get("show", "included")
        region = request.args.get("region", "")
        sort = request.args.get("sort", "reliability")
        every = list(source_map(conn).values())
        lr_ids = bf.long_read_ids(cfg)
        regions = sorted({s_["region"] for s_ in every if s_["region"]})
        srcs = [s_ for s_ in every
                if (show == "all" or (show == "included" and s_["included"])
                    or (show == "excluded" and not s_["included"]) or (show == "independent" and s_["independence"] == "independent")
                    or (show == "long_reads" and s_["id"] in lr_ids))
                and (not region or s_["region"] == region)]

        def pc1(s_):
            r = s_["scores"]["reliability"]
            return r["pc1"] if r else -1
        if sort == "name":
            srcs.sort(key=lambda s_: s_["name"].lower())
        elif sort == "articles":
            srcs.sort(key=lambda s_: -counts.get(s_["id"], 0))
        else:
            srcs.sort(key=lambda s_: (-pc1(s_), s_["name"].lower()))
        tally = {"all": len(every), "included": sum(s_["included"] for s_ in every),
                 "excluded": sum(not s_["included"] for s_ in every),
                 "independent": sum(s_["independence"] == "independent" for s_ in every),
                 "long_reads": sum(s_["id"] in lr_ids for s_ in every)}
        return render_template("sources.html", srcs=srcs, feeds=feeds, counts=counts, lr_ids=lr_ids,
                               aggregators=bf.AGGREGATORS, agg_on=bf.aggregator_ids(cfg),
                               discovery=feeds.get(None, []), show=show, region=region, sort=sort,
                               regions=regions, tally=tally, floor=cfg.get("min_reliability", 0.7))

    @app.post("/inclusion/<path:sid>")
    def set_inclusion(sid):
        choice = request.form.get("inclusion")
        if choice not in ("auto", "include", "exclude"):
            abort(400)
        conn = db()
        conn.execute("UPDATE sources SET inclusion=? WHERE id=?", (choice, sid))
        conn.commit()
        return redirect(request.referrer or url_for("source", sid=sid))

    def reload_briefing_cfg():
        cfg["briefing"] = registry.load_config(base_dir).get("briefing") or {}

    @app.post("/long-reads/<path:sid>")
    def set_long_read(sid):
        """The "Long reads" button on Sources: this outlet's analysis pieces go in the long-read list."""
        if sid not in source_map(db()):
            abort(404)
        ids = bf.long_read_ids(cfg)
        ids = ids | {sid} if request.form.get("on") == "1" else ids - {sid}
        editor.save_briefing_list(base_dir, "long_reads", ids)
        reload_briefing_cfg()
        return redirect(request.referrer or url_for("sources"))

    @app.post("/long-reads-aggregator/<agg>")
    def set_long_read_aggregator(agg):
        if agg not in bf.AGGREGATORS:
            abort(404)
        ids = bf.aggregator_ids(cfg)
        ids = ids | {agg} if request.form.get("on") == "1" else ids - {agg}
        editor.save_briefing_list(base_dir, "long_read_aggregators", ids)
        reload_briefing_cfg()
        return redirect(request.referrer or url_for("sources"))

    @app.route("/source/<path:sid>")
    def source(sid):
        conn = db()
        s = source_map(conn).get(sid) or abort(404)
        arts = conn.execute("SELECT * FROM articles WHERE source_id=? ORDER BY fetched DESC LIMIT 50",
                            (sid,)).fetchall()
        feeds = conn.execute("SELECT * FROM feeds WHERE source_id=?", (sid,)).fetchall()
        return render_template("source.html", s=s, arts=arts, feeds=feeds, lr_ids=bf.long_read_ids(cfg))

    @app.route("/data")
    def datasets():
        conn = db()
        registry.sync_datasets(conn, base_dir)
        rows = conn.execute("""SELECT d.*, (SELECT COUNT(*) FROM observations o WHERE o.dataset_id=d.id) n,
                               (SELECT MAX(date) FROM observations o WHERE o.dataset_id=d.id) latest
                               FROM datasets d ORDER BY d.id""").fetchall()
        never = any(r["retrieved"] is None for r in rows)
        if never and not data_state["refreshing"] and not app.config.get("TESTING"):
            threading.Thread(target=run_data_refresh, daemon=True).start()
        return render_template("datasets.html", rows=rows, sections=dashboard.build(conn, base_dir),
                               loading=never or data_state["refreshing"])

    @app.route("/data/<path:did>")
    def dataset(did):
        conn = db()
        d = conn.execute("SELECT * FROM datasets WHERE id=?", (did,)).fetchone() or abort(404)
        obs = conn.execute("SELECT date, value FROM observations WHERE dataset_id=? ORDER BY date DESC",
                           (did,)).fetchall()
        pts = [(o["date"], o["value"]) for o in reversed(obs) if o["value"] is not None]
        if len(pts) > 400:            # daily series: one point a week keeps the chart readable
            pts = dashboard.resample(pts, "week")
        chart = charts.line_chart([{"name": d["name"] or did, "points": pts}], d["name"] or did,
                                  units=d["units"] or "", zero=True)
        return render_template("dataset.html", d=d, obs=obs, chart=chart)

    # ---------- editing sources (writes sources.yaml) ----------
    def entry_to_form(e):
        """sources.yaml entry (or a discovered stub) -> the shape the edit form uses."""
        own = dict(e.get("ownership") or {})
        return {
            "id": e.get("id", ""), "name": e.get("name", ""), "homepage": e.get("homepage") or "",
            "country": e.get("country") or "", "domains": list(e.get("domains") or []),
            "region": e.get("region") or "",
            "lean": {k: str((e.get("lean") or {}).get(k) or "") for k in editor.LEAN_KEYS},
            "feeds": [f if isinstance(f, str) else f["url"] for f in e.get("feeds") or []],
            "ownership": {k: str(own.get(k) or "") for k in editor.OWNERSHIP_KEYS},
            "citations": [{k: str(c.get(k) or "") for k in ("url", "title", "date")}
                          for c in own.get("citations") or []],
            "reliability": [{k: str(r.get(k) or "") for k in
                             ("rater", "rating", "url", "notes", "status", "checked_on")}
                            for r in e.get("reliability") or []],
        }

    def resync():
        conn = db()
        registry.sync_sources(conn, base_dir, cfg)

    def source_form(original_id, initial, error=None, discovered=None):
        regions = sorted({r for r in (s_.get("region") for s_ in registry.load_yaml(
            editor.sources_path(base_dir), [])) if r})
        return render_template("source_edit.html", e=initial, original_id=original_id,
                               error=error, discovered=discovered, regions=regions)

    @app.route("/edit/source/<path:sid>", methods=["GET", "POST"])
    def edit_source(sid):
        entry = editor.get_source(base_dir, sid)
        stub = source_map(db()).get(sid)
        if entry is None and stub is None:
            abort(404)
        original = sid if entry is not None else None
        if request.method == "POST":
            form = editor.source_from_form(request.form)
            try:
                new_id = editor.save_source(base_dir, original, form)
            except ValueError as exc:
                return source_form(original, form, str(exc), discovered=None if entry else stub), 400
            resync()
            return redirect(url_for("source", sid=new_id, saved=1))
        if entry is not None:
            return source_form(original, entry_to_form(entry))
        # Vetting a discovered outlet: start from what discovery knows about it.
        initial = entry_to_form({"id": editor.slug(stub["name"]) or editor.slug(sid), "name": stub["name"],
                                 "homepage": stub["homepage"], "domains": stub["domains"]})
        return source_form(None, initial, discovered=stub)

    @app.route("/sources/new", methods=["GET", "POST"])
    def new_source():
        if request.method == "POST":
            form = editor.source_from_form(request.form)
            try:
                new_id = editor.save_source(base_dir, None, form)
            except ValueError as exc:
                return source_form(None, form, str(exc)), 400
            resync()
            return redirect(url_for("source", sid=new_id, saved=1))
        return source_form(None, entry_to_form({}))

    @app.post("/remove/source/<path:sid>")
    def remove_source(sid):
        editor.delete_source(base_dir, sid)
        resync()
        return redirect(url_for("source", sid=sid))

    # ---------- tabs (writes config.yaml) ----------
    def reload_tabs(fetch_tab=None):
        fresh = registry.load_config(base_dir)
        cfg["topics"] = fresh.get("topics", {})
        cfg["discovery"] = fresh.get("discovery", cfg.get("discovery"))
        conn = db()
        registry.sync_sources(conn, base_dir, cfg)
        registry.retag_articles(conn, cfg)
        if fetch_tab:   # fill a new or changed tab right away instead of waiting for the next fetch
            feeds = conn.execute("SELECT * FROM feeds WHERE topic=?", (fetch_tab,)).fetchall()

            getter = app.config.get("NEWSDESK_GETTER", fetcher.http_get)   # tests swap in a fake

            def job():
                c = connect(cfg["database"])
                for f in feeds:
                    fetcher.fetch_feed(c, f, cfg, getter)
                fetcher.lookup_images(c, cfg, getter)
                c.close()
            threading.Thread(target=job, daemon=True).start()

    @app.route("/tabs", methods=["GET", "POST"])
    def tabs():
        error, form = None, None
        if request.method == "POST":
            form = request.form
            keywords = [k.strip() for k in form.get("keywords", "").split(",") if k.strip()]
            try:
                name = editor.save_tab(base_dir, form.get("original") or None, form.get("name"),
                                       keywords, form.get("search", "").strip())
                reload_tabs(fetch_tab=name)
                return redirect(url_for("index", topic=name))
            except ValueError as exc:
                error = str(exc)
        conn = db()
        counts = Counter()
        for (t,) in conn.execute("SELECT topics FROM articles"):
            counts.update(loads(t, []))
        tab_feeds = {f["topic"]: f for f in conn.execute("SELECT * FROM feeds WHERE topic IS NOT NULL")}
        rows = []
        for name, spec in (cfg.get("topics") or {}).items():
            rows.append({"name": name, "keywords": registry.topic_keywords({name: spec})[name],
                         "search": spec.get("search", "") if isinstance(spec, dict) else "",
                         "count": counts.get(name, 0), "feed": tab_feeds.get(name)})
        return render_template("tabs.html", rows=rows, error=error, form=form), (400 if error else 200)

    @app.post("/tabs/<name>/delete")
    def delete_tab(name):
        editor.delete_tab(base_dir, name)
        reload_tabs()
        return redirect(url_for("tabs"))

    @app.post("/tabs/<name>/move")
    def move_tab(name):
        editor.move_tab(base_dir, name, -1 if request.form.get("dir") == "left" else 1)
        reload_tabs()
        return redirect(url_for("tabs"))

    # ---------- journalists (journalists.yaml) ----------
    def person_view(conn, row, srcs, n_posts=3):
        p = json.loads(row["data"])
        posts = conn.execute("SELECT * FROM posts WHERE journalist_id=? AND platform!='substack' "
                             "ORDER BY published DESC LIMIT 60", (p["id"],)).fetchall()
        subs = conn.execute("SELECT * FROM posts WHERE journalist_id=? AND platform='substack' "
                            "ORDER BY published DESC LIMIT 20", (p["id"],)).fetchall()
        arts = jn.author_articles(conn, p["name"])
        tp = jn.talking_points([x["text"] for x in posts[:40]] + [x["text"] for x in subs[:10]]
                               + [a["title"] for a in arts], cfg.get("topics"))
        p.setdefault("lean", {})
        return {"p": p, "outlet": srcs.get(p.get("outlet")), "posts": posts[:n_posts] if n_posts else posts,
                "substack": subs[:2] if n_posts else subs,
                "n_posts": len(posts), "articles": arts, "talk": tp,
                "feed_status": row["feed_status"], "feed_error": row["feed_error"],
                "feed_checked": row["feed_checked"]}

    @app.route("/journalists")
    def journalists():
        conn = db()
        jn.ensure_schema(conn)
        srcs = source_map(conn)
        beat = request.args.get("beat", "")
        people = [person_view(conn, r, srcs) for r in conn.execute("SELECT * FROM journalists")]
        if beat:
            people = [x for x in people if beat in x["talk"]["tabs"] or beat.lower() in (x["p"].get("beat") or "").lower()]
        people.sort(key=lambda x: (x["posts"][0]["published"] or "") if x["posts"] else "", reverse=True)
        return render_template("journalists.html", people=people, beat=beat)

    @app.route("/journalist/<jid>")
    def journalist(jid):
        conn = db()
        jn.ensure_schema(conn)
        row = conn.execute("SELECT * FROM journalists WHERE id=?", (jid,)).fetchone() or abort(404)
        return render_template("journalist.html", j=person_view(conn, row, source_map(conn), n_posts=None))

    def journalist_form(original_id, initial, error=None):
        outlets = sorted(source_map(db()).values(), key=lambda s_: s_["name"].lower())
        return render_template("journalist_edit.html", e=initial, original_id=original_id, error=error,
                               outlets=outlets)

    def refresh_people():
        conn = db()
        jn.sync(conn, base_dir)
        getter = app.config.get("NEWSDESK_GETTER", fetcher.http_get)

        def job():
            c = connect(cfg["database"])
            jn.fetch_posts(c, cfg, getter)
            c.close()
        threading.Thread(target=job, daemon=True).start()

    @app.route("/journalists/find")
    def find_journalist():
        """Name only: look up the rest, then show the form filled in for a check and one click."""
        name = (request.args.get("name") or "").strip()
        if not name:
            return redirect(url_for("journalists"))
        srcs = source_map(db())
        res = jn.lookup(cfg, name, srcs)
        f = res["fields"]
        e = {k: str(f.get(k) or "") for k in jn.FIELDS}
        e["id"] = editor.slug(name)
        if f.get("bio"):
            e["notes"] = f"Bio: {f['bio']}"
        if f.get("employers") and not f.get("outlet_name"):
            e["notes"] = (e["notes"] + " · " if e["notes"] else "") + \
                "Wikidata employers (may include past ones): " + ", ".join(f["employers"])
        e["lean"] = {}
        outlets = sorted(srcs.values(), key=lambda s_: s_["name"].lower())
        return render_template("journalist_edit.html", e=e, original_id=None, error=None, outlets=outlets,
                               found=res["found"], lookup=f)

    @app.route("/journalists/new", methods=["GET", "POST"])
    def new_journalist():
        if request.method == "POST":
            form = editor.journalist_from_form(request.form)
            try:
                jid = editor.save_journalist(base_dir, None, form)
            except ValueError as exc:
                return journalist_form(None, form, str(exc)), 400
            refresh_people()
            return redirect(url_for("journalist", jid=jid))
        return journalist_form(None, {"lean": {}})

    @app.route("/edit/journalist/<jid>", methods=["GET", "POST"])
    def edit_journalist(jid):
        entry = editor.get_journalist(base_dir, jid) or abort(404)
        if request.method == "POST":
            form = editor.journalist_from_form(request.form)
            try:
                new_id = editor.save_journalist(base_dir, jid, form)
            except ValueError as exc:
                return journalist_form(jid, form, str(exc)), 400
            refresh_people()
            return redirect(url_for("journalist", jid=new_id))
        e = {k: str(entry.get(k) or "") for k in jn.FIELDS}
        e["lean"] = {k: str((entry.get("lean") or {}).get(k) or "") for k in editor.LEAN_KEYS}
        return journalist_form(jid, e)

    @app.post("/remove/journalist/<jid>")
    def remove_journalist(jid):
        editor.delete_journalist(base_dir, jid)
        jn.sync(db(), base_dir)
        return redirect(url_for("journalists"))

    # ---------- daily briefing ----------
    building = {}

    def briefing_selected():
        return set(((cfg.get("briefing") or {}).get("outlets")) or [])

    def dataset_figure(did, years=20, conn=None):
        conn = conn or db()
        d = conn.execute("SELECT * FROM datasets WHERE id=?", (did,)).fetchone()
        if not d:
            return None
        obs = conn.execute("SELECT date, value FROM observations WHERE dataset_id=? ORDER BY date", (did,)).fetchall()
        obs = [(o["date"], o["value"]) for o in obs if o["value"] is not None][-years:]
        if not obs:
            return None
        return {"id": did, "name": d["name"] or did, "source_org": d["source_org"], "methodology": d["methodology"],
                "docs_url": d["docs_url"], "api_url": d["api_url"], "retrieved": d["retrieved"], "units": d["units"],
                "latest": f"{obs[-1][1]:.2f} ({obs[-1][0]}); previous {obs[-2][1]:.2f} ({obs[-2][0]})" if len(obs) > 1
                          else f"{obs[-1][1]:.2f} ({obs[-1][0]})",
                "points": obs}

    def briefing_figures(conn=None):
        data_cfg = (cfg.get("briefing") or {}).get("data") or bf.DEFAULT_DATA
        return {k: [f for f in (dataset_figure(d, conn=conn) for d in data_cfg.get(k, [])) if f] for k, _ in bf.SECTIONS}

    def start_build(day, write=True):
        if building.get(day):
            return
        building[day] = "building"
        selected = briefing_selected()

        def job():
            c = connect(cfg["database"])
            try:
                srcs = source_map(c)
                b = bf.build(c, cfg, srcs, selected)
                figs = briefing_figures(c)
                refs, stories, data_ = bf.material(b, figs)
                b["refs"] = refs
                b["written"] = {"by": "digest", "sections": bf.fallback_text(b, refs, srcs)}
                if b.get("long_reads"):      # bylines the feeds left out, from each page's metadata
                    xcheck.fill_bylines(bf.all_items(b["long_reads"]),
                                        app.config.get("NEWSDESK_GETTER", fetcher.http_get), cfg["user_agent"])
                bf.save(c, b)
                auto = (cfg.get("ai") or {}).get("briefing_auto", True)
                if write and auto and ai.available(cfg)[0]:
                    texts = {}
                    if smry.enabled(cfg):
                        building[day] = "reading"
                        texts = smry.enrich(c, cfg, b, srcs, log=lambda m: print(m, flush=True))
                        b["smry"] = {"read": sum(1 for k in texts if k != "long_read"),
                                     "stories": sum(len(b["sections"][k][:7]) for k, _ in bf.SECTIONS)}
                        bf.save(c, b)
                    building[day] = "writing"
                    out = ai.write_briefing(cfg, b, refs, stories, data_, srcs, texts)
                    if out.get("sections"):
                        b["written"] = {"by": "claude", "model": out["model"], "usage": out["usage"],
                                        "sections": out["sections"]}
                    else:
                        b["written"]["error"] = out.get("error")
                    if b.get("long_read"):
                        b["long_read"]["written"] = ai.write_longread(cfg, b["long_read"], srcs,
                                                                      texts.get("long_read"))
                    bf.save(c, b)
            finally:
                building.pop(day, None)
                c.close()
        threading.Thread(target=job, daemon=True).start()

    @app.route("/briefing")
    def briefing():
        conn = db()
        day = datetime.now().date().isoformat()
        b, analysis = bf.load(conn, day)
        if b is None and not building.get(day):
            start_build(day)
        if request.args.get("rebuild") and not building.get(day):
            start_build(day)
        if b is None or (request.args.get("rebuild") and building.get(day) == "building"):
            return render_template("briefing_building.html", day=day)
        srcs = source_map(conn)
        figures = briefing_figures()
        for figs in figures.values():
            for f in figs:
                f["chart"] = charts.line_chart([{"name": f["name"], "points": f["points"]}], f["name"],
                                               units=f["units"] or "")
        ok, why = ai.available(cfg)
        return render_template("briefing.html", b=b, sources=srcs, SECTIONS=bf.SECTIONS,
                               figures=figures, status=building.get(day), ai_ok=ok, ai_why=why,
                               selected=briefing_selected())

    @app.route("/briefing/settings", methods=["GET", "POST"])
    def briefing_settings():
        conn = db()
        srcs = source_map(conn)
        if request.method == "POST":
            ids = [i for i in request.form.getlist("outlet") if i in srcs]
            current = dict(cfg.get("briefing") or {})
            value = editor.briefing_outlets_value(ids)
            for k, v in current.items():
                if k != "outlets":
                    value[k] = v
            editor.save_config_value(base_dir, "briefing", value)
            cfg["briefing"] = registry.load_config(base_dir).get("briefing") or {}
            start_build(datetime.now().date().isoformat())
            return redirect(url_for("briefing", rebuild=1))
        included = [s_ for s_ in srcs.values() if s_["included"]]
        groups = {}
        for s_ in sorted(included, key=lambda s_: -((s_["scores"]["reliability"] or {}).get("pc1") or 0)):
            groups.setdefault(s_["region"] or ("Found by searches" if not s_["vetted"] else "Other"), []).append(s_)
        order = sorted(groups, key=lambda g: (g == "Found by searches", g))
        return render_template("briefing_settings.html", groups=[(g, groups[g]) for g in order],
                               selected=briefing_selected())

    @app.post("/briefing/write")
    def briefing_write():
        """Rebuild today's briefing and have Claude write it (when available)."""
        day = datetime.now().date().isoformat()
        start_build(day, write=True)
        return redirect(url_for("briefing", rebuild=1))

    # ---------- long reads: the list, and one piece read in full and cross-checked ----------
    read_jobs = {}

    def reads_schema(conn):
        conn.executescript("""CREATE TABLE IF NOT EXISTS longread_reads (
            rid TEXT PRIMARY KEY, url TEXT NOT NULL, created TEXT NOT NULL, built TEXT, data TEXT NOT NULL)""")

    def read_id(url):
        import hashlib
        return hashlib.sha1(url.encode()).hexdigest()[:12]

    def todays_list(conn):
        b, _ = bf.load(conn, datetime.now().date().isoformat())
        return b, (b or {}).get("long_reads")

    def start_read(rid):
        if read_jobs.get(rid):
            return
        read_jobs[rid] = "reading" if smry.enabled(cfg) else "searching"

        def job():
            c = connect(cfg["database"])
            try:
                reads_schema(c)
                row = c.execute("SELECT * FROM longread_reads WHERE rid=?", (rid,)).fetchone()
                d = json.loads(row["data"])
                it = d["item"]
                srcs = source_map(c)
                text, note = None, ""
                if not smry.enabled(cfg):
                    note = "smry is off (no SMRY_API_KEY), so the full text was not read."
                elif not smry.usable(it["url"], it.get("source_id"), cfg) or not smry.usable(
                        it["url"], registry.domain_of(it["url"]), cfg):
                    note = (f"{it.get('outlet') or 'This outlet'} is paywalled, so it is not sent to smry "
                            "(smry.skip in config.yaml). Claude read only what is public, plus searches.")
                else:
                    r = smry.read(c, cfg, it["url"], 8000)
                    if r.get("error"):
                        note = f"smry could not read it: {r['error']}."
                    else:
                        text = r["text"]
                d["full_text"], d["read_note"], d["words"] = bool(text), note, len((text or "").split())
                read_jobs[rid] = "searching"
                src = srcs.get(it.get("source_id")) or {}
                french = src.get("country") == "FR" and "/en/" not in it["url"]
                query = " ".join(research.keywords(it["title"] + " " + (it.get("summary") or ""), 6))
                try:
                    rr = research.run(cfg, query, "fr" if french else "en")
                except Exception as exc:
                    rr = {"errors": {"all": str(exc)[:200]}}
                d["research"], d["query"] = rr, query
                read_jobs[rid] = "writing"
                d["out"] = ai.write_read(cfg, it, text, rr)
                d["refs"] = ai.read_refs(it, rr)
                c.execute("UPDATE longread_reads SET built=?, data=? WHERE rid=?", (now(), json.dumps(d, default=str), rid))
                c.commit()
            finally:
                read_jobs.pop(rid, None)
                c.close()
        threading.Thread(target=job, daemon=True).start()

    @app.route("/long-reads")
    def long_reads():
        conn = db()
        day = datetime.now().date().isoformat()
        b, lrs = todays_list(conn)
        if b is None:
            if not building.get(day):
                start_build(day)
            return render_template("briefing_building.html", day=day)
        reads_schema(conn)
        done = {r["rid"]: dict(r) for r in conn.execute("SELECT rid, url, built FROM longread_reads")}
        recent = [dict(json.loads(r["data"])["item"], rid=r["rid"], built=r["built"]) for r in conn.execute(
            "SELECT * FROM longread_reads WHERE built IS NOT NULL ORDER BY built DESC LIMIT 12")]
        ok, why = ai.available(cfg)
        return render_template("longreads.html", b=b, lrs=lrs, sources=source_map(conn), done=done,
                               read_id=read_id, recent=recent, ai_ok=ok, ai_why=why,
                               status=building.get(day), smry_on=smry.enabled(cfg))

    @app.post("/long-reads/open")
    def open_long_read():
        conn = db()
        url = request.form.get("url") or abort(400)
        _, lrs = todays_list(conn)
        item = next((it for it in bf.all_items(lrs) if it["url"] == url), None)
        if item is None:
            abort(404)
        rid = read_id(url)
        reads_schema(conn)
        if not conn.execute("SELECT 1 FROM longread_reads WHERE rid=?", (rid,)).fetchone():
            keep = ("title", "url", "author", "author_by", "outlet", "source_id", "summary", "explainer", "published",
                    "via", "related", "kind", "topic")
            conn.execute("INSERT INTO longread_reads (rid, url, created, data) VALUES (?,?,?,?)",
                         (rid, url, now(), json.dumps({"item": {k: item.get(k) for k in keep}}, default=str)))
            conn.commit()
            start_read(rid)
        return redirect(url_for("long_read", rid=rid))

    @app.route("/long-reads/read/<rid>")
    def long_read(rid):
        conn = db()
        reads_schema(conn)
        row = conn.execute("SELECT * FROM longread_reads WHERE rid=?", (rid,)).fetchone() or abort(404)
        d = json.loads(row["data"])
        ok, why = ai.available(cfg)
        if row["built"] is None and not read_jobs.get(rid) and ok:
            start_read(rid)          # e.g. the server restarted mid-job
        return render_template("longread.html", d=d, row=row, rid=rid, status=read_jobs.get(rid),
                               sources=source_map(conn), ai_ok=ok, ai_why=why)

    @app.post("/long-reads/read/<rid>/redo")
    def long_read_redo(rid):
        conn = db()
        reads_schema(conn)
        conn.execute("UPDATE longread_reads SET built=NULL WHERE rid=?", (rid,))
        conn.commit()
        start_read(rid)
        return redirect(url_for("long_read", rid=rid))

    # ---------- one story: summary and cross-check (smry + Claude) ----------
    story_jobs = {}

    def story_brief_schema(conn):
        conn.executescript("""CREATE TABLE IF NOT EXISTS story_briefs (
            cid INTEGER PRIMARY KEY, built TEXT NOT NULL, data TEXT NOT NULL)""")

    def pick_items(arts, srcs, max_read=4):
        """Every outlet's article once (most reliable first); full text for up to `max_read`,
        chosen to span different leans."""
        seen, items = set(), []
        def rel(a):
            r = ((srcs.get(a["source_id"]) or {}).get("scores") or {}).get("reliability")
            return r["pc1"] if r else 0
        for a in sorted(arts, key=rel, reverse=True):
            if a["source_id"] in seen:
                continue
            seen.add(a["source_id"])
            src = srcs.get(a["source_id"]) or {}
            sc = src.get("scores") or {}
            lean = (src.get("lean_manual") or {}).get("rating") or ((sc.get("lean") or {}).get("band") or {}).get("label") or "no data"
            items.append({"ref": f"A{len(items) + 1}", "id": a["id"], "url": a["url"], "source_id": a["source_id"],
                          "outlet": src.get("name", a["source_id"]), "title": a["title"], "summary": a["summary"] or "",
                          "reliability": f"{rel(a):.2f}" if rel(a) else "unrated", "lean": lean})
        chosen, leans = [], set()
        for it in items:          # first pass: one per lean
            if len(chosen) < max_read and it["lean"] not in leans and smry.usable(it["url"], it["source_id"], cfg):
                chosen.append(it); leans.add(it["lean"])
        for it in items:          # then fill up
            if len(chosen) < max_read and it not in chosen and smry.usable(it["url"], it["source_id"], cfg):
                chosen.append(it)
        return items[:12], chosen

    def start_story_brief(cid, use_ai):
        """use_ai: Claude writes it; otherwise the script compares the coverage."""
        if story_jobs.get(cid):
            return
        story_jobs[cid] = "reading"

        def job():
            c = connect(cfg["database"])
            try:
                story_brief_schema(c)
                arts = c.execute("SELECT * FROM articles WHERE cluster_id=? ORDER BY published", (cid,)).fetchall()
                srcs = source_map(c)
                items, to_read = pick_items(arts, srcs)
                if smry.enabled(cfg):
                    for it in to_read:
                        r = smry.read(c, cfg, it["url"], 2500)
                        if not r.get("error"):
                            it["text"] = r["text"]
                            it["read"] = True
                story_jobs[cid] = "writing"
                if use_ai and ai.available(cfg)[0]:
                    out = ai.write_story(cfg, arts[0]["title"], items)
                else:
                    out = xcheck.story(arts[0]["title"], items)
                data = {"out": out, "items": [{k: v for k, v in it.items() if k != "text"} for it in items],
                        "n_articles": len(arts)}
                c.execute("INSERT OR REPLACE INTO story_briefs (cid, built, data) VALUES (?,?,?)",
                          (cid, now(), json.dumps(data)))
                c.commit()
            finally:
                story_jobs.pop(cid, None)
                c.close()
        threading.Thread(target=job, daemon=True).start()

    def story_brief_view(cid, start=True):
        conn = db()
        story_brief_schema(conn)
        row = conn.execute("SELECT * FROM story_briefs WHERE cid=?", (cid,)).fetchone()
        ok, why = ai.available(cfg)
        if row is None and start:   # Claude writes it if allowed to automatically, else the script
            start_story_brief(cid, use_ai=ok and (cfg.get("ai") or {}).get("story_auto", True))
        return {"data": json.loads(row["data"]) if row else None, "built": row["built"] if row else None,
                "status": story_jobs.get(cid), "ai_ok": ok, "ai_why": why, "cid": cid,
                "smry_on": smry.enabled(cfg)}

    @app.route("/story/<int:cid>/brief")
    def story_brief(cid):
        return render_template("_story_brief.html", sb=story_brief_view(cid), sources=source_map(db()))

    @app.post("/story/<int:cid>/brief/redo")
    def story_brief_redo(cid):
        conn = db()
        story_brief_schema(conn)
        old = conn.execute("SELECT data FROM story_briefs WHERE cid=?", (cid,)).fetchone()
        was_script = bool(old and (json.loads(old["data"]).get("out") or {}).get("script"))
        conn.execute("DELETE FROM story_briefs WHERE cid=?", (cid,))
        conn.commit()
        # "Have Claude write it" sends ai=1; a plain Redo makes the same kind again
        start_story_brief(cid, use_ai=request.form.get("ai") == "1" or (old is not None and not was_script))
        return redirect(url_for("story", cid=cid) + "#brief")

    # ---------- search ----------
    @app.route("/search")
    def search():
        q = (request.args.get("q") or "").strip()
        conn = db()
        research.ensure_schema(conn)
        if not q:
            recent = conn.execute("SELECT id, query, created FROM searches ORDER BY id DESC LIMIT 20").fetchall()
            return render_template("search.html", r=None, recent=recent, q="")
        lang = request.args.get("lang", "en")
        result = research.run(cfg, q, lang)
        sid = research.save(conn, q, result)
        return redirect(url_for("search_result", sid=sid))

    @app.route("/search/<int:sid>")
    def search_result(sid):
        conn = db()
        research.ensure_schema(conn)
        row = conn.execute("SELECT * FROM searches WHERE id=?", (sid,)).fetchone() or abort(404)
        r = json.loads(row["result"])
        srcs = source_map(conn)
        local = research.local_articles(conn, r["query"], srcs)
        recent = conn.execute("SELECT id, query, created FROM searches ORDER BY id DESC LIMIT 12").fetchall()
        ok, why = ai.available(cfg)
        return render_template("search.html", r=r, sid=sid, q=r["query"], local=local, sources=srcs,
                               ai_plan=ai.backend(cfg) == "claude_code",
                               answer=json.loads(row["answer"]) if row["answer"] else None,
                               recent=recent, ai_ok=ok, ai_why=why)

    @app.post("/search/<int:sid>/answer")
    def search_answer(sid):
        conn = db()
        row = conn.execute("SELECT * FROM searches WHERE id=?", (sid,)).fetchone() or abort(404)
        out = ai.write(cfg, json.loads(row["result"]), task="answer")
        conn.execute("UPDATE searches SET answer=? WHERE id=?", (json.dumps(out), sid))
        conn.commit()
        return redirect(url_for("search_result", sid=sid) + "#answer")

    @app.post("/quit")
    def quit_app():
        """Stop the local server (used by the footer button; the launcher starts it again)."""
        if server_mode:
            abort(403)     # on the server, systemd keeps it running: `sudo systemctl stop newsdesk`
        threading.Timer(0.5, lambda: os._exit(0)).start()
        return render_template("stopped.html")

    @app.post("/fetch")
    def fetch_now():
        threading.Thread(target=run_fetch, daemon=True).start()
        return redirect(request.referrer or url_for("index"))

    @app.post("/data/refresh")
    def refresh_data():
        threading.Thread(target=run_data_refresh, kwargs={"everything": True}, daemon=True).start()
        return redirect(url_for("datasets"))

    return app
