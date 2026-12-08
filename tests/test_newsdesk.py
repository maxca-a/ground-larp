"""End-to-end tests with sample feeds (no network). Run: python -m unittest discover tests"""
import json
import os
import shutil
import tempfile
import unittest

from newsdesk import data, fetcher, registry
from newsdesk.app import create_app
from newsdesk.db import connect, loads

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BBC_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>BBC</title>
<item><title>Central bank raises interest rates to fight stubborn inflation</title>
  <link>https://www.bbc.co.uk/news/a1</link><description>&lt;p&gt;Rates rise &amp;amp; markets react.&lt;/p&gt;</description>
  <pubDate>Fri, 04 Dec 2026 08:00:00 GMT</pubDate></item>
<item><title>Wildfire forces evacuations in southern Spain</title>
  <link>https://www.bbc.co.uk/news/a2</link><pubDate>Fri, 04 Dec 2026 07:00:00 GMT</pubDate></item>
</channel></rss>"""

GUARDIAN_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Guardian</title>
<item><title>Central bank raises interest rates again as inflation stays stubborn</title>
  <link>https://www.theguardian.com/business/b1</link><pubDate>Fri, 04 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""

GNEWS_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>inflation - Google News</title>
<item><title>Central bank raises interest rates, inflation stubborn - Example Times</title>
  <link>https://news.google.com/rss/articles/xyz1</link>
  <description>Central bank raises interest rates, inflation stubborn</description>
  <source url="https://www.exampletimes.com">Example Times</source>
  <pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Inflation story from a known outlet - The Guardian</title>
  <link>https://news.google.com/rss/articles/xyz2</link>
  <source url="https://www.theguardian.com">The Guardian</source></item>
</channel></rss>"""

TETW_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>The Electric Typewriter</title>
<item><title>Fire</title><link>https://tetw.org/post/1</link><pubDate>Sun, 29 Nov 2026 06:56:21 -0500</pubDate>
<description>&lt;h1&gt;&lt;a href="https://tetw.org/Fire"&gt;Fire&lt;/a&gt;&lt;/h1&gt;&lt;p&gt;&lt;a href="https://example-mag.com/spain-burning"&gt;Why Spain Keeps Burning: wildfire evacuations and southern drought by Ann Writer&lt;/a&gt; - How government policy turned southern Spain into a tinderbox&lt;/p&gt;&lt;p&gt;&lt;a href="https://example-mag.com/cats"&gt;The Secret Life of Cats by Bo Author&lt;/a&gt; - What cats do all day&lt;/p&gt;</description></item>
</channel></rss>"""

WB_META = [{"page": 1}, [{"id": "FP.CPI.TOTL.ZG", "name": "Inflation, consumer prices (annual %)",
                         "sourceNote": "Inflation as measured by the consumer price index...",
                         "sourceOrganization": "International Monetary Fund, International Financial Statistics."}]]
WB_DATA = [{"page": 1}, [{"date": "2024", "value": 2.9, "country": {"value": "United States"}},
                         {"date": "2023", "value": 4.1, "country": {"value": "United States"}},
                         {"date": "2022", "value": None, "country": {"value": "United States"}}]]


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fake_getter(url, _ua):
    if "bbci" in url:
        return BBC_RSS
    if "theguardian.com/world/rss" in url:
        return GUARDIAN_RSS
    if "news.google.com/rss/search?q=inflation" in url:
        return GNEWS_RSS
    raise ConnectionError("blocked in test")


def fake_json(url, params, _ua):
    if "/country/" in url:
        return WB_DATA, url + "?format=json&per_page=100"
    return WB_META, url


IMG_RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>t</title>
<item><title>Story with media content</title><link>https://ex.com/1</link>
  <media:content url="https://img.ex.com/small.jpg" medium="image" width="140"/>
  <media:content url="https://img.ex.com/big.jpg" medium="image" width="1200"/></item>
<item><title>Story with thumbnail</title><link>https://ex.com/2</link>
  <media:thumbnail url="https://ichef.bbci.co.uk/ace/standard/240/x.jpg" width="240"/></item>
<item><title>Story with inline img</title><link>https://ex.com/3</link>
  <description>&lt;img src="https://img.ex.com/inline.png"&gt; text</description></item>
<item><title>Story with no picture</title><link>https://ex.com/4</link></item>
</channel></rss>"""


class ImageTest(unittest.TestCase):
    def test_feed_image(self):
        import feedparser
        e = feedparser.parse(IMG_RSS).entries
        self.assertEqual(fetcher.feed_image(e[0]), "https://img.ex.com/big.jpg")           # widest wins
        self.assertEqual(fetcher.feed_image(e[1]), "https://ichef.bbci.co.uk/ace/standard/976/x.jpg")
        self.assertEqual(fetcher.feed_image(e[2]), "https://img.ex.com/inline.png")
        self.assertIsNone(fetcher.feed_image(e[3]))

    def test_page_image(self):
        page = '<head><meta content="https://cdn.ex.com/og.jpg?a=1&amp;b=2" property="og:image"></head>'
        self.assertEqual(fetcher.page_image(page), "https://cdn.ex.com/og.jpg?a=1&b=2")
        self.assertIsNone(fetcher.page_image("<head></head>"))


class NewsdeskTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for f in ("sources.yaml", "datasets.yaml", "config.yaml", "journalists.yaml", "experts.yaml"):
            shutil.copy(os.path.join(ROOT, f), self.dir)
        shutil.copytree(os.path.join(ROOT, "ratings"), os.path.join(self.dir, "ratings"))
        # Tests never call Claude: switch AI writing off in the test copy of config.yaml.
        cp = os.path.join(self.dir, "config.yaml")
        txt = read(cp).replace("  enabled: true\n  backend:", "  enabled: false\n  backend:")
        # The sample feeds have fixed dates: keep them whatever today's date (no retention skip).
        txt += "\nretention: {articles: 0, posts: 0}\n"
        with open(cp, "w", encoding="utf-8") as fh:
            fh.write(txt)
        self.cfg = registry.load_config(self.dir)
        # Tests never download article pages: the full-text reader fails at once, as if offline.
        from unittest import mock
        import requests
        net = mock.patch("newsdesk.fulltext.requests.get", side_effect=requests.ConnectionError("no network in tests"))
        net.start()
        self.addCleanup(net.stop)
        self.conn = connect(self.cfg["database"])
        registry.sync_sources(self.conn, self.dir, self.cfg)
        registry.sync_datasets(self.conn, self.dir)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir)

    def test_fetch_cluster_discover(self):
        new = fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        self.assertEqual(new, 5)
        rows = {r["url"]: r for r in self.conn.execute("SELECT * FROM articles")}
        bbc = rows["https://www.bbc.co.uk/news/a1"]
        self.assertEqual(bbc["summary"], "Rates rise & markets react.")       # HTML stripped
        self.assertIn("economy", loads(bbc["topics"], []))
        # Same story from three outlets lands in one cluster; unrelated story does not.
        self.assertEqual(rows["https://www.theguardian.com/business/b1"]["cluster_id"], bbc["cluster_id"])
        self.assertEqual(rows["https://news.google.com/rss/articles/xyz1"]["cluster_id"], bbc["cluster_id"])
        self.assertNotEqual(rows["https://www.bbc.co.uk/news/a2"]["cluster_id"], bbc["cluster_id"])
        # Discovery: unknown outlet registered as unvetted, known outlet mapped to the registry.
        ex = self.conn.execute("SELECT * FROM sources WHERE id='exampletimes.com'").fetchone()
        self.assertEqual((ex["vetted"], ex["name"]), (0, "Example Times"))
        self.assertEqual(rows["https://news.google.com/rss/articles/xyz1"]["title"],
                         "Central bank raises interest rates, inflation stubborn")   # suffix removed
        self.assertEqual(rows["https://news.google.com/rss/articles/xyz2"]["source_id"], "guardian")
        # Broken feeds are recorded, not fatal.
        err = self.conn.execute("SELECT * FROM feeds WHERE source_id='npr'").fetchone()
        self.assertEqual(err["last_status"], "error")
        # Re-fetch adds nothing (deduplicated by URL).
        self.assertEqual(fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None), 0)

    def test_vetting_moves_articles(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        with open(os.path.join(self.dir, "sources.yaml"), "a") as fh:
            fh.write("\n- id: example-times\n  name: Example Times\n  domains: [exampletimes.com]\n"
                     "  ownership: {owner: Example Co, type: private_company}\n")
        registry.sync_sources(self.conn, self.dir, self.cfg)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM sources WHERE id='exampletimes.com'").fetchone())
        n = self.conn.execute("SELECT COUNT(*) FROM articles WHERE source_id='example-times'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_og_image_lookup(self):
        def getter(url, ua):
            if url == "https://www.bbc.co.uk/news/a2":
                return b'<html><head><meta property="og:image" content="https://ichef.example/a2.jpg"></head>'
            return fake_getter(url, ua)
        fetcher.fetch_all(self.conn, self.cfg, getter=getter, log=lambda *_: None)
        img = dict(self.conn.execute("SELECT url, image FROM articles").fetchall())
        self.assertEqual(img["https://www.bbc.co.uk/news/a2"], "https://ichef.example/a2.jpg")
        self.assertIsNone(img["https://news.google.com/rss/articles/xyz1"])     # Google redirects skipped
        home = create_app(self.dir).test_client().get("/").get_data(as_text=True)
        self.assertIn("https://ichef.example/a2.jpg", home)

    def test_edit_sources_in_ui(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        c = create_app(self.dir).test_client()
        self.assertEqual(c.get("/edit/source/bbc-news").status_code, 200)
        # Vet a discovered outlet through the form.
        self.assertIn("Example Times", c.get("/edit/source/exampletimes.com").get_data(as_text=True))
        r = c.post("/edit/source/exampletimes.com", data={
            "id": "example-times", "name": "Example Times", "domains": "exampletimes.com",
            "feeds": "https://exampletimes.com/rss", "own_owner": "Example Co", "own_type": "private_company",
            "cit_url": ["https://exampletimes.com/about", ""], "cit_title": ["About us", ""], "cit_date": ["", ""],
            "rel_rater": ["Some rater"], "rel_rating": ["Generally reliable"], "rel_url": [""],
            "rel_notes": [""], "rel_status": ["needs_review"], "rel_checked_on": ["2026-12-01"]})
        self.assertEqual(r.status_code, 302)
        text = read(os.path.join(self.dir, "sources.yaml"))
        self.assertIn("# Base source registry", text)                 # comments survive
        self.assertIn("id: example-times", text)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "sources.yaml.bak")))
        src = self.conn.execute("SELECT * FROM sources WHERE id='example-times'").fetchone()
        self.assertEqual(src["vetted"], 1)
        self.assertEqual(loads(src["ownership"], {})["citations"][0]["title"], "About us")
        n = self.conn.execute("SELECT COUNT(*) FROM articles WHERE source_id='example-times'").fetchone()[0]
        self.assertEqual(n, 1)                                          # articles moved over
        # Edit an existing outlet: change funding, drop a feed; the other outlets are untouched.
        before = registry.load_yaml(os.path.join(self.dir, "sources.yaml"), [])
        r = c.post("/edit/source/bbc-news", data={
            "id": "bbc-news", "name": "BBC News", "domains": "bbc.com, bbc.co.uk",
            "feeds": "https://feeds.bbci.co.uk/news/world/rss.xml", "own_funding": "Licence fee",
            "own_type": "public_broadcaster"})
        after = registry.load_yaml(os.path.join(self.dir, "sources.yaml"), [])
        self.assertEqual(len(after), len(before))
        bbc = next(x for x in after if x["id"] == "bbc-news")
        self.assertEqual(bbc["ownership"]["funding"], "Licence fee")
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM feeds WHERE url='https://feeds.bbci.co.uk/news/rss.xml'").fetchone())
        # Bad input is refused with a message, nothing written.
        r = c.post("/edit/source/bbc-news", data={"id": "guardian", "name": "BBC News"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("already uses", r.get_data(as_text=True))
        # Remove: outlet leaves sources.yaml and becomes unvetted, articles kept.
        c.post("/remove/source/example-times")
        self.assertEqual(self.conn.execute("SELECT vetted FROM sources WHERE id='example-times'").fetchone()[0], 0)

    def test_tabs(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        app = create_app(self.dir)
        app.config["NEWSDESK_GETTER"] = fake_getter
        c = app.test_client()
        r = c.post("/tabs", data={"name": "Spain", "keywords": "Spain, Spanish", "search": "Spain news"})
        self.assertEqual(r.status_code, 302)
        cfg_text = read(os.path.join(self.dir, "config.yaml"))
        self.assertIn("# Your interests", cfg_text)
        self.assertIn("spain:", cfg_text)
        # Existing article retagged; the tab's search is registered as a discovery feed.
        tags = loads(self.conn.execute("SELECT topics FROM articles WHERE url LIKE '%bbc.co.uk/news/a2'")
                     .fetchone()[0], [])
        self.assertIn("spain", tags)
        feed = self.conn.execute("SELECT * FROM feeds WHERE topic='spain'").fetchone()
        self.assertIn("Spain+news", feed["url"])
        home = c.get("/?topic=spain").get_data(as_text=True)
        self.assertIn("Wildfire forces evacuations", home)
        self.assertNotIn("Central bank raises", home)
        # Old-style keyword-list tabs still work alongside, and moving/deleting works.
        c.post("/tabs/spain/move", data={"dir": "left"})
        self.assertEqual(list(registry.load_config(self.dir)["topics"])[-2], "spain")
        c.post("/tabs/spain/delete")
        self.assertNotIn("spain", registry.load_config(self.dir)["topics"])
        self.assertIsNone(self.conn.execute("SELECT 1 FROM feeds WHERE topic='spain'").fetchone())
        self.assertEqual(c.post("/tabs", data={"name": "", "keywords": ""}).status_code, 400)

    def test_ratings_lookup(self):
        from newsdesk import ratings
        r = ratings.scores_for(self.dir, ["www.reuters.com"])
        self.assertEqual(r["reliability"]["pc1"], 1.0)
        self.assertEqual(r["reliability"]["band"]["label"], "Very high")
        self.assertIsNotNone(r["lean"])
        sub = ratings.scores_for(self.dir, ["news.bbc.co.uk"])          # parent domain match
        self.assertEqual(sub["reliability"]["domain"], "bbc.co.uk")
        none = ratings.scores_for(self.dir, ["exampletimes.com"])
        self.assertIsNone(none["reliability"])
        self.assertEqual(ratings.lean_band(-0.7)["label"], "Left")
        self.assertEqual(ratings.lean_band(0.1)["label"], "Centre")

    def test_inclusion(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        app = create_app(self.dir)
        c = app.test_client()
        # Discovered + unrated: left out by default; include it by hand.
        self.assertNotIn("Example Times", c.get("/").get_data(as_text=True))
        c.post("/inclusion/exampletimes.com", data={"inclusion": "include"})
        self.assertIn("Example Times", c.get("/").get_data(as_text=True))
        # Excluding a vetted outlet hides it and stops fetching its feeds.
        c.post("/inclusion/bbc-news", data={"inclusion": "exclude"})
        home = c.get("/").get_data(as_text=True)
        self.assertNotIn("Wildfire forces evacuations", home)
        fetched = []
        fetcher.fetch_all(self.conn, self.cfg, getter=lambda u, ua: fetched.append(u) or fake_getter(u, ua),
                          log=lambda *_: None)
        self.assertFalse(any("bbci" in u for u in fetched))
        # The sources page lists left-out outlets on request, with ratings shown.
        page = c.get("/sources?show=excluded").get_data(as_text=True)
        self.assertIn("BBC News", page)
        self.assertIn("Lin et al. 2023", c.get("/source/reuters").get_data(as_text=True))
        self.assertEqual(c.post("/inclusion/bbc-news", data={"inclusion": "bogus"}).status_code, 400)

    def test_reliability_floor(self):
        self.conn.execute("INSERT INTO sources (id, name, domains, vetted, origin, first_seen) VALUES "
                          "('breitbart.com', 'Breitbart (discovered)', '[\"breitbart.com\"]', 0, 'discovered', '2026')")
        self.conn.execute("INSERT INTO sources (id, name, domains, vetted, origin, first_seen) VALUES "
                          "('afp.com', 'AFP (discovered)', '[\"afp.com\"]', 0, 'discovered', '2026')")
        self.conn.commit()
        page = create_app(self.dir).test_client().get("/sources?show=excluded").get_data(as_text=True)
        self.assertIn("Breitbart (discovered)", page)       # low score: left out
        self.assertNotIn("AFP (discovered)", page)          # 0.95: passes the 0.70 minimum

    def test_journalists(self):
        BSKY = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><link>https://bsky.app/profile/x/post/1</link><description>New investigation into #sanctions evasion by Russia shipping networks</description><pubDate>Fri, 04 Dec 2026 08:00:00 GMT</pubDate></item>
<item><link>https://bsky.app/profile/x/post/2</link><description>Shipping data shows sanctions evasion continues; thread on Russia</description><pubDate>Fri, 04 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""
        app = create_app(self.dir)
        app.config["NEWSDESK_GETTER"] = lambda u, ua: BSKY if "bsky.app" in u else fake_getter(u, ua)
        c = app.test_client()
        from newsdesk import journalists as jn
        n = jn.fetch_posts(self.conn, self.cfg, getter=app.config["NEWSDESK_GETTER"])
        self.assertGreater(n, 0)
        page = c.get("/journalists").get_data(as_text=True)
        self.assertIn("Eliot Higgins", page)
        self.assertIn("sanctions", page)                    # hashtag and recurring word
        self.assertIn("geopolitics", page)                  # tab matched from posts
        one = c.get("/journalist/eliot-higgins").get_data(as_text=True)
        self.assertIn("Bellingcat", one)
        # Add one through the form; bad Mastodon handle refused.
        self.assertEqual(c.post("/journalists/new", data={"name": "Test Person", "mastodon": "nope"}).status_code, 400)
        r = c.post("/journalists/new", data={"name": "Test Person", "outlet": "guardian",
                                             "mastodon": "@test@example.social", "beat": "Testing"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("test-person", read(os.path.join(self.dir, "journalists.yaml")))
        self.assertIn("# Journalists you follow", read(os.path.join(self.dir, "journalists.yaml")))
        c.post("/remove/journalist/test-person")
        self.assertNotIn("test-person", read(os.path.join(self.dir, "journalists.yaml")))

    def _fake_research(self):
        from newsdesk import research
        fake = {"query": "q", "lang": "en", "created": "2026-12-05T10:00:00+00:00", "errors": {}, "countries": ["USA"],
                "news": [{"title": "Rates story", "url": "https://x.example/1", "outlet": "Reuters", "domain": "reuters.com",
                          "published": None, "scores": {"reliability": None, "lean": None}}],
                "experts": [{"title": "Rates analysis", "url": "https://brookings.edu/a", "outlet": "Brookings",
                             "domain": "brookings.edu", "published": None, "scores": {"reliability": None, "lean": None},
                             "org": {"name": "Brookings Institution", "type": "think tank", "country": "US",
                                     "funding": "Endowment", "lean": {"rating": "Centrist", "rater": "Wikipedia",
                                                                       "url": "https://w", "status": "needs_review"}}}],
                "wiki": {"title": "Interest rate", "extract": "An interest rate is…", "description": "", "url": "https://w",
                         "image": None, "others": []},
                "pictures": [{"thumb": "https://c/x.jpg", "page": "https://c/p", "title": "Bank", "author": "A", "license": "CC BY 4.0", "date": ""}],
                "numbers": [{"id": "FP.CPI.TOTL.ZG", "name": "Inflation, consumer prices (annual %)", "source_org": "IMF",
                             "methodology": "Inflation as measured by the consumer price index", "api_url": "https://api",
                             "docs_url": "https://d", "series": [{"name": "United States", "points": [["2023", 4.1], ["2024", 2.9]]}]}]}
        research.run = lambda cfg, q, lang="en": dict(fake, query=q)
        research.google_news = lambda cfg, q, *a, **k: ([fake["news"][0]], "u")
        return fake

    def test_search_page(self):
        import importlib
        from newsdesk import research
        self._fake_research()
        try:
            c = create_app(self.dir).test_client()
            r = c.get("/search?q=interest+rates")
            self.assertEqual(r.status_code, 302)
            page = c.get(r.headers["Location"]).get_data(as_text=True)
            for bit in ("Brookings Institution", "think tank", "Centrist", "consumer price index", "CC BY 4.0",
                        "Interest rate", "<svg", "Claude writing is off"):
                self.assertIn(bit, page)
            self.assertIn("interest rates", c.get("/search").get_data(as_text=True))     # recent searches
        finally:
            importlib.reload(research)

    def test_briefing(self):
        import importlib
        from newsdesk import briefing as bf, research
        self._fake_research()
        try:
            fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
            data.refresh_datasets(self.conn, self.cfg, log=lambda *_: None, get=fake_json)
            c = create_app(self.dir).test_client()
            conn = self.conn   # build synchronously (the page builds in a background thread)
            from newsdesk import ratings
            rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM sources")}
            for k, v in rows.items():
                v["domains"] = loads(v["domains"], []); v["ownership"] = loads(v["ownership"], {})
                v["lean_manual"] = {}; v["scores"] = ratings.scores_for(self.dir, v["domains"]); v["included"] = True
            # An analysis-style piece from a long-form outlet that shares keywords with today's top story.
            conn.execute("INSERT INTO articles (url, title, summary, fetched, published, source_id, topics, title_tokens) "
                         "VALUES ('https://economist.com/x', 'Why wildfire evacuations in southern Spain keep growing', "
                         "'A long look at drought, land use and fire seasons in Spain.', ?, ?, 'economist', '[]', '')",
                         (b_now := __import__('newsdesk.db', fromlist=['now']).now(), b_now))
            conn.commit()
            # A ProPublica investigation (a long-read outlet) and a recipe from it (not news and politics).
            for url, title, summ in (("https://www.propublica.org/article/fire", "How Spain's wildfire policy failed the villages it was meant to protect",
                                      "An investigation into government fire prevention budgets in southern Spain. The post X appeared first on ProPublica."),
                                     ("https://www.propublica.org/food/stew", "A stew recipe for winter", "Cook it slowly.")):
                conn.execute("INSERT INTO articles (url, title, summary, author, fetched, published, source_id, topics, title_tokens) "
                             "VALUES (?, ?, ?, 'Jane Reporter', ?, ?, 'propublica', '[]', '')", (url, title, summ, b_now, b_now))
            conn.commit()
            self.cfg["briefing"] = {"long_reads": ["propublica"]}
            tetw = bf.parse_aggregator("electric-typewriter", __import__("feedparser").parse(TETW_RSS))
            self.assertEqual(tetw[0]["author"], "Ann Writer")
            self.assertEqual(tetw[0]["title"], "Why Spain Keeps Burning: wildfire evacuations and southern drought")
            b = bf.build(conn, self.cfg, rows, {"bbc-news"}, hours=24 * 3650, agg_fetch=lambda cfg: tetw)
            lrs = b["long_reads"]
            items = bf.all_items(lrs)
            mine = [it["url"] for it in items if it["mine"]]
            self.assertIn("https://www.propublica.org/article/fire", mine)
            self.assertNotIn("https://www.propublica.org/food/stew", mine)           # culture/lifestyle left out
            pp = next(it for it in items if it["url"].endswith("/fire"))
            self.assertEqual(pp["kind"], "long")                                    # ProPublica: a long read
            self.assertIn(next(it for it in items if it["source_id"] == "economist")["kind"], ("analysis",))
            self.assertEqual(pp["author"], "Jane Reporter")
            self.assertEqual(pp["explainer"], "An investigation into government fire prevention budgets in southern Spain.")
            self.assertIn("https://example-mag.com/spain-burning", [it["url"] for it in lrs["long"]])   # aggregator, relevant
            self.assertNotIn("https://example-mag.com/cats", [it["url"] for it in items])             # aggregator, unrelated
            self.assertTrue(next(it for it in items if it["url"].endswith("spain-burning"))["topic"])
            bf.apply_written_list(lrs, {"items": [{"i": 0, "explainer": "One sentence.", "news_politics": True, "author": ""}],
                                        "model": "test"})
            self.assertEqual(bf.all_items(lrs)[0]["explainer"], "One sentence.")
            self.assertIn("Central bank raises", b["lead"]["title"])
            lr = b["long_read"]
            self.assertIn(lr["piece"]["source_id"], ("economist", "propublica"))  # an analysis, not the top story
            self.assertNotIn(b["lead"]["cid"], [c["cid"] for c in lr["related"]])
            self.assertGreaterEqual(lr["why"]["related_n"], 1)
            refs, stories, data_ = bf.material(b, {"world": [], "usa": [], "europe": []})
            b["refs"] = refs
            b["written"] = {"by": "digest", "sections": bf.fallback_text(b, refs, rows)}
            self.assertTrue(any(p_["sources"] for sec in b["written"]["sections"].values() for p_ in sec["paragraphs"]))
            bf.save(conn, b)
            page = c.get("/long-reads").get_data(as_text=True)
            for bit in ("Analysis and long reads", "by Jane Reporter", "Featured today", "Brookings Institution",
                        "Why this piece", "How long reads are chosen"):
                self.assertIn(bit, page)
            # Opening one piece stores it and starts the read (no Claude in tests: the page says so).
            r = c.post("/long-reads/open", data={"url": "https://www.propublica.org/article/fire"})
            self.assertEqual(r.status_code, 302)
            for _ in range(50):                                          # the read runs in a background thread
                rp = c.get(r.headers["Location"]).get_data(as_text=True)
                if "Not read in full" in rp:
                    break
                __import__("time").sleep(0.1)
            self.assertIn("How Spain", rp)
            self.assertIn("Claude writing is off", rp)              # Claude off in tests; sources still gathered
            self.assertIn("Brookings Institution", rp)
            self.assertEqual(c.post("/long-reads/open", data={"url": "https://not-in-list.example/x"}).status_code, 404)
            page = c.get("/briefing").get_data(as_text=True)
            for bit in ("Open Long reads", "France &amp; Europe", "How this briefing is made",
                        "The most widely reported story", "plain digest"):
                self.assertIn(bit, page)
            self.assertEqual(bf.section_of([{"title": "Macron names new prime minister in Paris", "summary": "", "source_id": "x"}], {}), "europe")
            self.assertEqual(bf.section_of([{"title": "Senate Republicans block Trump nominee", "summary": "", "source_id": "x"}], {}), "usa")
            self.assertEqual(bf.section_of([{"title": "Floods in Bangladesh", "summary": "", "source_id": "x"}], {}), "world")
            # Picking outlets is saved to config.yaml.
            r = c.post("/briefing/settings", data={"outlet": ["bbc-news", "guardian"]})
            self.assertEqual(r.status_code, 302)
            self.assertIn("guardian", read(os.path.join(self.dir, "config.yaml")))
        finally:
            importlib.reload(research)

    def test_charts_and_themes(self):
        from newsdesk import charts
        svg = str(charts.line_chart([{"name": "A", "points": [("2020", 1.0), ("2021", 2.5)]}], "T", "%"))
        self.assertIn("<svg", svg); self.assertIn("Table view", svg); self.assertIn("A · 2021: 2.5", svg)
        self.assertIn("Left (2)", str(charts.lean_strip({"Left": 2, "Centre": 1}, "x")))
        home = create_app(self.dir).test_client().get("/").get_data(as_text=True)
        self.assertIn("Ground <b>Larp</b>", home)
        for t in ("sober", "dark", "oldschool", "goofy", "cat", "candy"):
            self.assertIn(f'value="{t}"', home)

    def test_journalist_substack_feed(self):
        from newsdesk import journalists as jn
        self.assertEqual(jn.substack_url("paulkrugman"), "https://paulkrugman.substack.com")
        self.assertEqual(jn.substack_url("heated.world"), "https://heated.world")
        feeds = dict(jn.feeds_for({"bluesky": "a.bsky.social", "substack": "paulkrugman"}))
        self.assertEqual(feeds["substack"], "https://paulkrugman.substack.com/feed")

    def test_worldbank_provenance(self):
        data.refresh_datasets(self.conn, self.cfg, log=lambda *_: None, get=fake_json)
        d = self.conn.execute("SELECT * FROM datasets WHERE id='us-inflation-annual'").fetchone()
        self.assertEqual(d["source_org"], "International Monetary Fund, International Financial Statistics.")
        self.assertIn("consumer price index", d["methodology"])
        self.assertIn("api.worldbank.org/v2/country/USA/indicator/FP.CPI.TOTL.ZG", d["api_url"])
        vals = self.conn.execute("SELECT date, value FROM observations WHERE dataset_id=? ORDER BY date",
                                 (d["id"],)).fetchall()
        self.assertEqual([tuple(v) for v in vals], [("2023", 4.1), ("2024", 2.9)])  # null dropped

    def test_web_pages(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        data.refresh_datasets(self.conn, self.cfg, log=lambda *_: None, get=fake_json)
        app = create_app(self.dir)
        app.config["TESTING"] = True          # no background downloads from the Data page
        c = app.test_client()
        home = c.get("/").get_data(as_text=True)
        self.assertIn("Central bank raises interest rates", home)
        self.assertNotIn("Example Times", home)        # unrated discovered outlet: left out by default
        self.assertIn("unvetted", c.get("/?outlets=all").get_data(as_text=True))
        aid, cid = self.conn.execute("SELECT id, cluster_id FROM articles WHERE url LIKE '%bbc.co.uk/news/a1'").fetchone()
        story = c.get(f"/story/{cid}").get_data(as_text=True)
        self.assertIn("Public broadcaster", story)
        self.assertIn("Trust-owned", story)
        page = c.get(f"/article/{aid}").get_data(as_text=True)
        self.assertIn("Royal Charter", page)
        self.assertNotIn("Claims", home)                                   # the claims section is gone
        self.assertEqual(c.get("/claims").status_code, 404)
        from newsdesk import polls as pl
        self.conn.execute("UPDATE datasets SET extra=?, name=?, retrieved=? WHERE id='fr-2027-polls'",
                          (json.dumps(pl.parse_page(POLL_PAGE)), "Opinion polling for the 2027 French presidential election",
                           "2026-12-07T00:00:00+00:00"))
        self.conn.commit()
        page = c.get("/data").get_data(as_text=True)
        for text in ("France 2027 presidential election", "Where the candidates stand", "Centre vs. Right",
                     "Inflation", "Sources and methods", "Bureau of Labor Statistics"):
            self.assertIn(text, page)
        for path in ("/sources", "/sources?show=long_reads", "/source/exampletimes.com", "/data", "/data/us-inflation-annual"):
            resp = c.get(path)
            self.assertEqual(resp.status_code, 200, path)
        # The Long reads button on Sources saves to config.yaml → briefing.long_reads.
        self.assertIn("+ Long reads", c.get("/sources").get_data(as_text=True))
        c.post("/long-reads/guardian", data={"on": "1"})
        self.assertIn("guardian", read(os.path.join(self.dir, "config.yaml")).split("long_reads:")[1].split("\n")[0])
        self.assertIn("✓ Long reads", c.get("/sources?show=long_reads").get_data(as_text=True))
        c.post("/long-reads/guardian", data={"on": "0"})
        self.assertNotIn("guardian", (read(os.path.join(self.dir, "config.yaml")).split("long_reads:") + [""])[1].split("\n")[0])
        c.post("/long-reads-aggregator/sunday-long-read", data={"on": "0"})
        self.assertIn("long_read_aggregators", read(os.path.join(self.dir, "config.yaml")))

    def test_server_mode(self):
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        app = create_app(self.dir, server_mode=True)
        c = app.test_client()
        home = c.get("/").get_data(as_text=True)
        self.assertNotIn("Stop Ground Larp", home)
        self.assertEqual(c.post("/quit").status_code, 403)
        self.assertIn("Stop Ground Larp", create_app(self.dir).test_client().get("/").get_data(as_text=True))

    def test_server_claude_cannot_fetch_pages(self):
        from unittest import mock
        from newsdesk import ai
        seen = {}

        def fake_run(args, **kw):
            seen["tools"] = args[args.index("--tools") + 1]
            return mock.Mock(stdout='{"subtype": "success", "result": "ok"}', stderr="")
        with mock.patch.object(ai, "claude_bin", return_value="/bin/claude"), \
                mock.patch.object(ai.subprocess, "run", side_effect=fake_run):
            for server, expect in ((True, "WebSearch"), (False, "WebSearch,WebFetch")):
                ai._claude_code({"base_dir": self.dir, "server_mode": server, "ai": {}}, "q", "sys",
                                tools=("WebSearch", "WebFetch"))
                self.assertEqual(seen["tools"], expect)

    def test_retention(self):
        from datetime import datetime, timedelta, timezone
        from newsdesk import retention
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        def ago(d):
            return (datetime.now(timezone.utc) - timedelta(days=d)).replace(microsecond=0).isoformat()
        c = self.conn
        old_id = c.execute("SELECT id FROM articles WHERE url LIKE '%bbc.co.uk/news/a2'").fetchone()[0]
        cited = c.execute("SELECT id FROM articles WHERE url LIKE '%bbc.co.uk/news/a1'").fetchone()[0]
        c.execute("UPDATE articles SET published=? WHERE id IN (?,?)", (ago(200), old_id, cited))
        c.execute("UPDATE articles SET published=? WHERE id NOT IN (?,?)", (ago(1), old_id, cited))
        c.execute("INSERT INTO claims (text, article_id, created) VALUES ('x', ?, ?)", (cited, ago(200)))
        c.execute("INSERT INTO fulltext_cache (url, fetched) VALUES ('u-old', ?), ('u-new', ?), ('u-kept', ?)",
                  (ago(20), ago(2), ago(20)))
        c.execute("INSERT INTO saved (profile, kind, url, created) VALUES ('p', 'longread', 'u-kept', ?)", (ago(20),))
        # a saved story keeps its articles, however old
        saved_story = c.execute("SELECT cluster_id FROM articles WHERE id NOT IN (?,?) LIMIT 1", (old_id, cited)).fetchone()[0]
        c.execute("UPDATE articles SET published=? WHERE cluster_id=?", (ago(300), saved_story))
        c.execute("INSERT INTO saved (profile, kind, cid, created) VALUES ('p', 'story', ?, ?)", (saved_story, ago(1)))
        c.executescript("CREATE TABLE IF NOT EXISTS story_briefs (cid INTEGER PRIMARY KEY, built TEXT, data TEXT)")
        c.execute("INSERT INTO story_briefs VALUES (999999, ?, '{}')", (ago(1),))      # its story is gone
        from newsdesk import briefing
        c.executescript(briefing.SCHEMA)
        c.execute("INSERT INTO briefings (day, built, data) VALUES (?, ?, '{}'), (?, ?, '{}')",
                  (ago(100)[:10], ago(100), ago(3)[:10], ago(3)))
        c.commit()
        res = retention.prune(c, {"retention": {}})                        # the defaults
        self.assertEqual((res["articles"], res["fulltext"], res["briefings"], res["story_briefs"]), (1, 1, 1, 1))
        self.assertTrue(c.execute("SELECT 1 FROM articles WHERE cluster_id=?", (saved_story,)).fetchone())
        ids = {r[0] for r in c.execute("SELECT id FROM articles")}
        self.assertNotIn(old_id, ids)
        self.assertIn(cited, ids)                                          # a claim cites it
        self.assertEqual({r[0] for r in c.execute("SELECT url FROM fulltext_cache")}, {"u-new", "u-kept"})
        # Items already past the window are not fetched back in
        self.assertTrue(retention.too_old({"retention": {}}, "articles", ago(20)))
        self.assertFalse(retention.too_old({"retention": {}}, "articles", ago(10)))
        self.assertFalse(retention.too_old({"retention": {"articles": 0}}, "articles", ago(5000)))

    def test_fulltext_and_subscriptions(self):
        from unittest import mock
        from newsdesk import fulltext
        body = " ".join(["The minister said the plan would cost 3 billion euros over five years."] * 30)
        page_ld = ('<html><head><meta property="og:title" content="Plan costs"><script type="application/ld+json">'
                   + json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "NewsArticle", "articleBody": body}]})
                   + '</script></head><body><p>Subscribe now</p></body></html>')
        self.assertEqual(fulltext.extract(page_ld), body)
        paras = "".join(f"<p>Paragraph {i} explains what happened in some detail, with names and numbers.</p>" for i in range(40))
        page_p = f"<html><body><nav><p>Home News Sport and other links here</p></nav><article><h2>Background</h2>{paras}</article></body></html>"
        text = fulltext.extract(page_p)
        self.assertIn("## Background", text)
        self.assertNotIn("Home News Sport", text)
        # cookies: only the outlet's own are kept, both export formats
        netscape = ("# Netscape HTTP Cookie File\n.economist.com\tTRUE\t/\tTRUE\t1893456000\tsession\tabc\n"
                    "#HttpOnly_.economist.com\tTRUE\t/\tTRUE\t0\tauth\txyz\n.google.com\tTRUE\t/\tTRUE\t0\tNID\tzzz\n")
        self.assertEqual(len(fulltext.parse_cookies(netscape)), 3)
        self.assertEqual(fulltext.parse_cookies(json.dumps([{"name": "a", "value": "1", "domain": ".x.com"}]))[0]["name"], "a")
        cfg = dict(self.cfg)
        self.assertFalse(fulltext.usable("https://www.economist.com/a", "economist", cfg))    # paywalled
        self.assertTrue(fulltext.usable("https://www.bbc.co.uk/news/a", "bbc-news", cfg))     # free
        ok, msg = fulltext.add_subscription(self.conn, cfg, "economist", ["economist.com"], netscape.encode(), "Max")
        self.assertTrue(ok, msg)
        self.assertIn("ignored 1", msg)
        with open(fulltext.sub_path(cfg, "economist")) as fh:
            stored = json.load(fh)
        self.assertEqual({c["name"] for c in stored}, {"session", "auth"})
        self.assertEqual(oct(os.stat(fulltext.sub_path(cfg, "economist")).st_mode & 0o777), "0o660")
        self.assertTrue(fulltext.usable("https://www.economist.com/a", "economist", cfg))
        seen = {}
        def get(url, sub):
            seen[url] = sub
            return page_ld
        self.conn.execute("INSERT INTO sources (id, name, domains, first_seen) VALUES ('economist', 'The Economist', '[\"economist.com\"]', 'x') "
                          "ON CONFLICT(id) DO NOTHING")
        self.conn.execute("INSERT INTO articles (url, title, fetched, source_id, published) VALUES "
                          "('https://www.economist.com/a', 'A', '2026-01-01', 'economist', '2026-01-01')")
        status, note = fulltext.check_subscription(self.conn, cfg, "economist", getter=get)
        self.assertEqual(status, "ok", note)
        self.assertTrue(seen["https://www.economist.com/a"])          # read with the login
        r = fulltext.read(self.conn, cfg, "https://www.economist.com/a", "economist")
        self.assertTrue(r["cached"])
        # a teaser is not taken for the article
        self.assertIn("only", fulltext.read(self.conn, cfg, "https://www.bbc.co.uk/x", "bbc-news",
                                            getter=lambda u, s: "<p>Short.</p>")["error"])
        # the request really carries the cookies
        resp = mock.Mock(text=page_p, status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(fulltext.requests, "get", return_value=resp) as g:
            fulltext.read(self.conn, cfg, "https://www.economist.com/b", "economist")
            self.assertEqual(g.call_args.kwargs["cookies"].get("session"), "abc")
        fulltext.remove_subscription(self.conn, cfg, "economist")
        self.assertFalse(os.path.exists(fulltext.sub_path(cfg, "economist")))
        self.assertFalse(fulltext.usable("https://www.economist.com/a", "economist", cfg))

    def test_translation(self):
        """Foreign-language headlines are translated after the fetch and regrouped on English words."""
        from unittest import mock
        from newsdesk import translate
        c = self.conn
        # its own Spanish and French outlets, whatever this machine's sources.yaml holds
        self.cfg["translation"] = {"enabled": True, "keep": ["en", "fr"]}
        for sid, lang in (("ciper", "es"), ("test-fr", "fr")):
            c.execute("INSERT INTO sources (id, name, first_seen, language) VALUES (?, ?, '2026-12-08', ?) "
                      "ON CONFLICT(id) DO UPDATE SET language=excluded.language", (sid, sid.upper(), lang))
        feed = "https://example.cl/feed"
        c.execute("INSERT OR IGNORE INTO feeds (url, source_id, kind) VALUES (?, 'ciper', 'source')", (feed,))
        self.assertEqual(c.execute("SELECT language FROM sources WHERE id='bbc-news'").fetchone()[0], "en")
        self.assertTrue(translate.wanted(self.cfg, "es"))
        self.assertFalse(translate.wanted(self.cfg, "fr"))          # kept as published
        c.execute("INSERT INTO articles (url, title, summary, published, fetched, source_id, via_feed, topics, title_tokens) "
                  "VALUES ('https://bbc/x', 'Chile votes in presidential runoff election', '', '2026-12-08T10:00:00+00:00', "
                  "'2026-12-08T10:00:00+00:00', 'bbc-news', 'f', '[]', 'chile votes presidential runoff election')")
        c.execute("UPDATE articles SET cluster_id=id")
        c.execute("INSERT INTO articles (url, title, summary, published, fetched, source_id, via_feed, topics, title_tokens) "
                  "VALUES ('https://ciper/y', 'Chile vota en la segunda vuelta presidencial', 'Resumen', "
                  "'2026-12-08T11:00:00+00:00', '2026-12-08T11:00:00+00:00', 'ciper', ?, '[]', 'chile vota segunda vuelta presidencial')", (feed,))
        c.execute("UPDATE articles SET cluster_id=id WHERE cluster_id IS NULL")
        # nothing installed: nothing happens
        self.assertEqual(translate.pending(c, self.cfg, log=lambda *_: None), 0)
        fake = {"Chile vota en la segunda vuelta presidencial": "Chile votes in presidential runoff election",
                "Resumen": "Summary"}
        with mock.patch.object(translate, "packages_missing", return_value=[]), \
             mock.patch.object(translate, "installed", return_value=["es"]), \
             mock.patch.object(translate, "translate_many", side_effect=lambda cfg, texts, lang: [fake.get(t, t) for t in texts]):
            self.assertEqual(translate.pending(c, self.cfg, log=lambda *_: None), 1)
            self.assertEqual(translate.pending(c, self.cfg, log=lambda *_: None), 0)     # done once
        a = c.execute("SELECT * FROM articles WHERE url='https://ciper/y'").fetchone()
        b = c.execute("SELECT * FROM articles WHERE url='https://bbc/x'").fetchone()
        self.assertEqual((a["title"], a["title_orig"], a["summary"], a["summary_orig"]),
                         ("Chile votes in presidential runoff election", "Chile vota en la segunda vuelta presidencial",
                          "Summary", "Resumen"))
        self.assertEqual(a["cluster_id"], b["cluster_id"])          # now in the same story as the BBC piece
        st = {l["lang"]: l for l in translate.status(c, self.cfg)}
        self.assertTrue(st["fr"]["keep"] and not st["es"]["keep"])
        self.assertEqual(translate._sentences("Uno. Dos! Tres"), ["Uno.", "Dos!", "Tres"])
        # the article page says it was translated
        app = create_app(self.dir)
        html = app.test_client().get(f"/article/{a['id']}").get_data(as_text=True)
        self.assertIn("translated from Spanish", html)
        self.assertIn("Chile vota en la segunda vuelta", html)

    def test_profiles(self):
        from unittest import mock
        from newsdesk import fulltext, profiles
        fetcher.fetch_all(self.conn, self.cfg, getter=fake_getter, log=lambda *_: None)
        app = create_app(self.dir)
        app.config["NEWSDESK_GETTER"] = fake_getter
        max_c, sam_c, anon = app.test_client(), app.test_client(), app.test_client()
        self.assertEqual(anon.get("/").status_code, 200)                    # no profiles yet: open to all
        self.assertIn("/who", anon.get("/saved").headers["Location"])
        r = max_c.post("/who/create", data={"name": "Max"})
        self.assertIn("gl_profile=max", r.headers["Set-Cookie"])
        self.assertEqual(anon.get("/").status_code, 200)                    # one profile: used without asking
        sam_c.post("/who/create", data={"name": "Sam"})
        self.assertIn("/who", anon.get("/").headers["Location"])           # two: "Who's reading?"
        conn = connect(self.cfg["database"])
        base = set(registry.load_config(self.dir)["topics"])
        self.assertEqual(set(profiles.load(conn, "max")["topics"]), base)    # the first inherits config.yaml's tabs
        # tabs are per person; the fetcher sees both
        max_c.post("/tabs", data={"name": "space", "keywords": "NASA, rocket"})
        self.assertIn("space", profiles.load(conn, "max")["topics"])
        self.assertNotIn("space", profiles.load(conn, "sam")["topics"])
        self.assertIn("space", app.config["NEWSDESK"]["topics"])
        self.assertIn(">Space<", max_c.get("/").get_data(as_text=True))
        self.assertNotIn(">Space<", sam_c.get("/").get_data(as_text=True))
        self.assertNotIn("space", registry.load_config(self.dir)["topics"])  # config.yaml untouched
        # outlets: excluding is personal; fetching stops only when everyone excludes
        max_c.post("/inclusion/bbc-news", data={"inclusion": "exclude"})
        self.assertEqual(profiles.load(conn, "max")["inclusion"], {"bbc-news": "exclude"})
        self.assertNotIn("bbc-news", profiles.excluded_by_all(conn))
        sam_c.post("/inclusion/bbc-news", data={"inclusion": "exclude"})
        self.assertIn("bbc-news", profiles.excluded_by_all(conn))
        sam_c.post("/inclusion/bbc-news", data={"inclusion": "auto"})
        # saving, and pressing again to remove
        a = conn.execute("SELECT * FROM articles WHERE cluster_id IS NOT NULL LIMIT 1").fetchone()
        max_c.post("/save", data={"kind": "story", "cid": a["cluster_id"]})
        max_c.post("/save", data={"kind": "article", "article_id": a["id"]})
        page = max_c.get("/saved").get_data(as_text=True)
        self.assertIn(a["title"], page)
        self.assertIn("★ Saved", max_c.get(f"/story/{a['cluster_id']}").get_data(as_text=True))
        self.assertNotIn(a["title"], sam_c.get("/saved").get_data(as_text=True))
        max_c.post("/save", data={"kind": "article", "article_id": a["id"]})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM saved WHERE profile='max'").fetchone()[0], 1)
        # reading history and the My news page
        max_c.post("/track", json={"url": a["url"]})
        kinds = {r[0] for r in conn.execute("SELECT kind FROM reads WHERE profile='max'")}
        self.assertEqual(kinds, {"story", "article"})
        me = max_c.get("/me").get_data(as_text=True)
        self.assertIn("Your blindspots", me)
        self.assertIn("regionmap", me)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM reads WHERE profile='sam'").fetchone()[0], 0)
        # theme follows the profile
        max_c.post("/profile/theme", data={"theme": "dark"})
        self.assertIn('"dark"', max_c.get("/sources").get_data(as_text=True))
        # the in-app reader
        body = " ".join(["Officials confirmed the figures on Tuesday after a long review."] * 30)
        resp = mock.Mock(text=f"<html><body><article><p>{body}</p></article></body></html>", status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(fulltext.requests, "get", return_value=resp):
            page = max_c.get(f"/article/{a['id']}/read").get_data(as_text=True)
        self.assertIn("Officials confirmed the figures", page)
        self.assertEqual(max_c.get("/reader?url=https://evil.example/x").status_code, 404)   # only known pages
        # journalists: following is personal
        jid = conn.execute("SELECT id FROM journalists LIMIT 1").fetchone()
        if jid:
            max_c.post(f"/follow/{jid[0]}", data={"on": "0"})
            self.assertNotIn(jid[0], profiles.load(conn, "max")["following"])
            self.assertIsNone(profiles.load(conn, "sam")["following"])
        conn.close()

    def test_config_local_overrides(self):
        with open(os.path.join(self.dir, "config.local.yaml"), "w") as fh:
            fh.write("ai:\n  story_auto: false\nfetch_interval_minutes: 60\n")
        cfg = registry.load_config(self.dir)
        self.assertFalse(cfg["ai"]["story_auto"])
        self.assertIn("enabled", cfg["ai"])                 # the rest of config.yaml's ai: is kept
        self.assertEqual(cfg["fetch_interval_minutes"], 60)


class ScriptVersionsTest(unittest.TestCase):
    def test_story_cross_check(self):
        from newsdesk import xcheck
        items = [
            {"ref": "A1", "outlet": "BBC", "title": "Quake kills 120 people in Turkey",
             "summary": "Rescuers in Turkey say 120 people died. President Erdogan visited Malatya."},
            {"ref": "A2", "outlet": "Guardian", "title": "Turkey earthquake: 150 people dead",
             "summary": "At least 150 people were killed, officials in Malatya said, and inflation is 40%."},
            {"ref": "A3", "outlet": "Le Monde", "title": "Séisme en Turquie",
             "summary": "Inflation at 40% complicates rebuilding, says Erdogan."},
        ]
        out = xcheck.story("Quake", items)
        S = out["sections"]
        self.assertTrue(out["script"])
        self.assertTrue(any("people" in p["text"] and "120" in p["text"] and "150" in p["text"] for p in S["differ"]))
        self.assertTrue(any(p["text"].startswith("40 percent") and p["sources"] == ["A2", "A3"] for p in S["agree"]))
        self.assertTrue(any("Malatya" in p["text"] for p in S["agree"]))
        self.assertEqual(S["summary"][0]["sources"], ["A1"])

    def test_page_author(self):
        from newsdesk import xcheck
        ld = ('<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"NewsArticle",'
              '"author":[{"@type":"Person","name":"Ann Writer"},{"@type":"Person","name":"Bo Author"}]}]}</script>')
        self.assertEqual(xcheck.page_author(ld), "Ann Writer, Bo Author")
        self.assertEqual(xcheck.page_author('<meta name="author" content="By Jane Doe">'), "Jane Doe")
        self.assertEqual(xcheck.page_author('<meta property="article:author" content="https://fb.com/x">'), "")
        items = [{"url": "https://ex.com/a", "author": ""}, {"url": "https://ex.com/b", "author": "Kept"}]
        n = xcheck.fill_bylines(items, lambda u, ua: b'<meta name="author" content="Jane Doe">', "ua")
        self.assertEqual((n, items[0]["author"], items[0]["author_by"], items[1]["author"]), (1, "Jane Doe", "page", "Kept"))


POLL_PAGE = """
<div class="mw-heading mw-heading2"><h2 id="First_round">First round</h2></div>
<div class="mw-heading mw-heading3"><h3 id="December_2026">December 2026</h3></div>
<table class="wikitable sortable"><tbody>
<tr><th rowspan="2">Polling firm</th><th rowspan="2">Fieldwork date</th><th rowspan="2">Sample size</th>
  <th><style>.x{}</style>Ann Left</th><th>Bob Centre</th><th>Cy Right</th></tr>
<tr><th></th><th></th><th></th></tr>
<tr><td></td><td>4 Dec 2026</td><td colspan="5">Third debate</td></tr>
<tr><td rowspan="2">Ifop</td><td rowspan="2">2&#8211; 3 Dec 2026</td><td rowspan="2">1,302</td><td>20%</td><td>10%</td><td>30%</td></tr>
<tr><td>22%</td><td>&#8211;</td><td>34%</td></tr>
<tr><td>Elabe</td><td>28 Nov &#8211; 1 Dec 2026</td><td>1,500</td><td>18.5%</td><td>12%</td><td>31%</td></tr>
<tr><td>2022 election</td><td>10 Apr 2022</td><td>&#8211;</td><td>21%</td><td>28%</td><td>23%</td></tr>
</tbody></table>
<div class="mw-heading mw-heading2"><h2 id="Second_round">Second round</h2></div>
<div class="mw-heading mw-heading3"><h3 id="Centre_vs._Right">Centre vs. Right</h3></div>
<table class="wikitable sortable"><tbody>
<tr><th rowspan="2">Polling firm</th><th rowspan="2">Fieldwork date</th><th rowspan="2">Sample size</th><th></th><th></th></tr>
<tr><th>Centre CEN</th><th>Right RN</th></tr>
<tr><td>Ifop</td><td>2&#8211; 3 Dec 2026</td><td>1,302</td><td>46%</td><td>54%</td></tr>
<tr><td>Elabe</td><td>20&#8211; 21 Nov 2026</td><td>1,000</td><td>48%</td><td>52%</td></tr>
</tbody></table>
<div class="mw-heading mw-heading2"><h2 id="Scenario_polling">Scenario polling</h2></div>
<table class="wikitable"><tr><th>Polling firm</th><th>Fieldwork date</th><th>X</th></tr>
<tr><td>Ifop</td><td>1 Dec 2026</td><td>99%</td></tr></table>
"""


class DataTest(unittest.TestCase):
    def test_polls_parse_and_average(self):
        from newsdesk import polls
        page = polls.parse_page(POLL_PAGE)
        self.assertEqual(len(page["first"]), 3)                  # 3 scenario rows; event and 2022 result skipped
        self.assertEqual(list(page["second"]), ["Centre vs. Right"])
        bp = polls.by_poll(page["first"])
        ifop = next(p for p in bp if p["pollster"] == "Ifop")
        self.assertEqual((ifop["end"], ifop["sample"], ifop["scenarios"]), ("2026-12-03", 1302, 2))
        self.assertEqual(ifop["scores"], {"Ann Left": 21.0, "Bob Centre": 10.0, "Cy Right": 32.0})
        self.assertEqual(ifop["range"]["Cy Right"], [30.0, 34.0])
        self.assertEqual(polls.end_date("30 Dec 2025 \u2013 2 Jan 2026").isoformat(), "2026-01-02")
        tr = polls.trend(bp, window=14)
        self.assertEqual(tr["Cy Right"][-1], ("2026-12-03", 31.5))   # (32 + 31) / 2
        h = polls.head_to_head(page["second"])[0]
        self.assertEqual((h["a"], h["b"], h["n"]), (("Right", 53.0), ("Centre", 47.0), 2))

    def test_transforms(self):
        rows = [(f"2025-{m:02d}", 100.0 + m) for m in range(1, 13)] + [("2026-01", 110.0), ("2026-02", 111.0)]
        self.assertEqual(data.transform(rows, "yoy"), [("2026-01", round((110 / 101 - 1) * 100, 2)),
                                                       ("2026-02", round((111 / 102 - 1) * 100, 2))])
        self.assertEqual(data.transform([("2026-01", 5.0), ("2026-02", 3.5)], "diff"), [("2026-02", -1.5)])
        self.assertEqual(data._shift_period("2026-Q1", 4), "2025-Q1")
        self.assertEqual(data._shift_period("2026-01", 12), "2025-01")

    def test_providers(self):
        def fake(url, params, ua, method="GET", body=None, as_text=False):
            if "eurostat" in url:
                return {"label": "HICP", "id": ["geo", "time"], "size": [1, 2], "updated": "2026-12-01",
                        "dimension": {"geo": {"category": {"label": {"FR": "France"}}},
                                      "time": {"category": {"index": {"2026-10": 0, "2026-11": 1}}}},
                        "value": {"0": 0.8, "1": 0.7}}, url
            if "ecb.europa.eu" in url:
                return ("KEY,TIME_PERIOD,OBS_VALUE,TITLE,TITLE_COMPL\n"
                        "X,2026-12-04,1.08,Euro/US dollar,ECB reference rate\nX,2026-12-07,1.0865,Euro/US dollar,ECB reference rate\n"), url
            if "bls.gov" in url:
                self.assertEqual(method, "POST")
                return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [{"data": [
                    {"year": "2026", "period": "M02", "value": "4.1"}, {"year": "2026", "period": "M01", "value": "4.0"},
                    {"year": "2025", "period": "M13", "value": "4.2"}]}]}}, url
            raise ConnectionError(url)
        ua = "test"
        es = data.fetch_eurostat({"series": "prc_hicp_minr", "params": {"geo": "FR"}}, ua, fake)
        self.assertEqual((es["rows"], es["name"]), ([("2026-10", 0.8), ("2026-11", 0.7)], "HICP — France"))
        ecb = data.fetch_ecb({"series": "EXR/D.USD.EUR.SP00.A"}, ua, fake)
        self.assertEqual((ecb["rows"][-1], ecb["methodology"]), (("2026-12-07", 1.0865), "ECB reference rate"))
        bls = data.fetch_bls({"series": "LNS14000000"}, ua, fake)
        self.assertEqual(bls["rows"], [("2026-01", 4.0), ("2026-02", 4.1)])       # annual average (M13) dropped

    def test_resample_carries_forward(self):
        from datetime import date
        from newsdesk.dashboard import resample
        pts = resample([("2026-11-04", 2.0), ("2026-11-20", 1.75)], "week", until=date(2026, 12, 2))
        self.assertEqual(pts, [("2026-11-06", 2.0), ("2026-11-13", 2.0), ("2026-11-20", 1.75),
                               ("2026-11-27", 1.75), ("2026-12-04", 1.75)])
        self.assertEqual(resample([("2026-01-02", 1), ("2026-01-30", 2), ("2026-03-03", 3)], "month"),
                         [("2026-01", 2), ("2026-02", 2), ("2026-03", 3)])


if __name__ == "__main__":
    unittest.main()
