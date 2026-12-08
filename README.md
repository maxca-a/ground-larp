# Ground Larp

(The code still lives in the `newsdesk` package; only the name on screen changed.)

A personal news aggregator that runs on your own computer. For every story it shows
who published it, who owns that outlet, how the outlet is rated and by whom, and
where those facts come from.

## Run it

```bash
cd newsdesk
python3 -m venv .venv                 # private Python environment for this app
source .venv/bin/activate             # Windows: .venv\Scripts\activate
pip install -r requirements.txt       # flask (web UI), feedparser (RSS), pyyaml, requests
python -m newsdesk fetch              # fetch every feed once and print which work
python -m newsdesk data               # download the official data series
python -m newsdesk serve              # open http://127.0.0.1:8765
```

**Or just double-click.** The **Newsdesk** icon on your Desktop (also in the app menu) runs
`start-newsdesk.sh`. It starts the server in the background if it isn't running, then opens
the page in your browser; output goes to `newsdesk.log`. **Stop newsdesk** at the bottom of
any page shuts the server down. On a new machine, the first double-click creates `.venv` and
installs the requirements. If you move this folder, update the paths in `newsdesk.desktop`
and copy it to `~/Desktop` and `~/.local/share/applications` again.

`serve` fetches again every 30 minutes for as long as it runs. On the laptop it only listens on
127.0.0.1, so other devices on your network cannot reach it (the server copy is different: see
**Home server**).

## Home server

A second copy runs on the home server (Gentoo, `max@192.168.1.175`, folder
`/var/lib/groundlarp/newsdesk`) as the sandboxed system service `groundlarp`, under its own user
`groundlarp`. It listens on every interface at port 8765, so you open it at
**http://192.168.1.175:8765** from the LAN or over WireGuard. **It has no login: never forward
port 8765 on the router.**

On the server it runs in *server mode* (`serve --host 0.0.0.0 --server`): no Stop button, and
Claude (Claude Code, logged in with your plan) may search the web but not fetch pages itself. The
service can write only to `/var/lib/groundlarp`, can't see `/home`, and a firewall table refuses
its connections to your home network. Which AI features run there is set in the server's
`config.local.yaml` (see EXPLAINER.md §4 and §9).

### Two kinds of files

| Kind | Files | Where it is changed | How it reaches the other machine |
|---|---|---|---|
| **Code** | `newsdesk/`, `tests/`, `ratings/`, `requirements.txt`, `README.md`, `deploy/` | Here on the laptop (with Claude), saved in git | `./deploy.sh` (laptop → server) |
| **Your settings** | `sources.yaml`, `config.yaml`, `journalists.yaml`, `experts.yaml`, `datasets.yaml` | Either machine, usually from the web page | Only on purpose: `pull-config` / `push-config` |
| **This machine only** | `config.local.yaml` (overrides `config.yaml` on that machine, e.g. the server's AI choices) | On that machine, by hand | Never |
| **Each machine's own** | `newsdesk.db` (articles, history), `.env` (keys), logs | Never copied after setup | — |

`./deploy.sh` only ever sends **code**. It can't overwrite the outlets, tabs or journalists you
edited on the server's web page, or the server's database.

### Updating the server after a code change (the usual routine)

Run these on the laptop, in this folder (`cd ~/Downloads/newsdesk-local`), while on the home LAN.

1. **Make the change.** Ask Claude, or edit the files yourself.
2. **Try it on the laptop.** Double-click the desktop icon: the launcher restarts newsdesk when
   the code changed. Or run the tests: `.venv/bin/python -m unittest discover tests`.
3. **Save it in git.** `deploy.sh` refuses to send uncommitted code, so the server always runs a
   known version:
   ```bash
   git status                      # what changed
   git add -A
   git commit -m "Short description of the change"
   ```
4. **Send it to the server:**
   ```bash
   ./deploy.sh
   ```
   This copies the code to `~/newsdesk-staging` (in max's home) on the server, installs any new requirements,
   and runs the tests there against the server's own settings. **Only if they pass** does it copy
   the code into `/var/lib/groundlarp/newsdesk` and restart the service. It ends with
   `==> Running: http://192.168.1.175:8765 (<commit> <message>)`. If a test fails, it prints the
   failure and stops; the server keeps running the previous version.
5. **Check it:** open http://192.168.1.175:8765. `./deploy.sh status` shows which commit
   is running, and `./deploy.sh logs` shows its recent log.

### Keeping your settings in step

The two copies have separate settings files. Edit sources or tabs on one machine, then copy them over:

- **Edited on the server's web page, want them on the laptop too:**
  ```bash
  ./deploy.sh pull-config        # copies the server's YAML files into this folder
  git diff -- '*.yaml'           # see exactly what changed
  git commit -am "Settings from the server"     # keep them (or: git checkout -- sources.yaml to drop)
  ```
- **Edited on the laptop, want them on the server:**
  ```bash
  ./deploy.sh push-config        # sends this folder's YAML files and restarts the server
  ```
  Before overwriting, it saves the server's current copies in `/var/lib/groundlarp/newsdesk/backups/<date-time>/`.
  **Run `pull-config` first** if you might have edited anything on the server, or those edits are lost
  (they would only survive in that backup).

### Other commands

| Command | What it does |
|---|---|
| `./deploy.sh status` | Is the service running, and which commit (compared with the laptop's) |
| `./deploy.sh logs` | Last 80 lines of the server's log; `./deploy.sh logs -f` follows it live (Ctrl+C to stop) |
| `./deploy.sh setup` | First install only (safe to rerun: it never overwrites settings or the database) |

### When something goes wrong

- **"cannot reach max@192.168.1.175"**: you're not on the home LAN, or the server is off.
  Over WireGuard, give the server's WireGuard address: `NEWSDESK_SERVER=max@10.x.x.x ./deploy.sh`.
- **"uncommitted code changes"**: commit first (step 3). To push anyway: `FORCE=1 ./deploy.sh`.
- **"tests failed on the server"**: nothing changed on the server. Fix the change on the laptop
  (Claude can read the printed failure), commit, and run `./deploy.sh` again.
- **The new version misbehaves**: undo the last commit and send the result:
  `git revert HEAD` then `./deploy.sh`. `git log --oneline` lists earlier versions.
- **Directly on the server** (`ssh max@192.168.1.175`): `systemctl status groundlarp`,
  `sudo systemctl restart groundlarp`, `sudo systemctl stop groundlarp`,
  `journalctl -u groundlarp -e` (its log).

## Files you edit

| File | Purpose |
|---|---|
| `sources.yaml` | Your base list of outlets: feeds, ownership chain, funding, ratings, citations |
| `config.yaml` | Your tabs (keywords and searches) and discovery searches; `retention:` sets how long old data is kept (default: articles and posts 14 days, see EXPLAINER.md §3) |
| `journalists.yaml` | Journalists you follow: employer, beat, Bluesky / Mastodon / X accounts |
| `ratings/` | The two published rating datasets (reliability, lean) with their citations |
| `datasets.yaml` | Your own extra data series, shown under "Your series" on the Data page |

You can also edit both from the web page instead of the files:

- **Sources → Edit / Vet / + Add outlet** opens a form for an outlet's feeds, domains, ownership,
  citations and ratings. Saving writes `sources.yaml` and keeps your comments; the previous version
  is kept as `sources.yaml.bak`. Removing an outlet keeps its articles, shown as unvetted.
- **+ Edit tabs** (in the tab bar) adds, renames, reorders and deletes tabs. A tab has
  **keywords** (tag any article that mentions them) and an optional **search** (a Google News
  query run on every fetch, so the tab fills with its own coverage). Saved to `config.yaml`.
  A new tab is filled straight away. In the file a tab looks like:

  ```yaml
  topics:
    india:
      keywords: [India, Indian, Delhi, Mumbai, Modi]
      search: India OR Delhi when:2d
    climate: [climate, emissions]      # the older keywords-only form still works
  ```

## Daily briefing

**Briefing** shows the last 30 hours in three sections (World, USA, France & Europe) with
pictures and official data charts. The **Long reads** tab lists the last three weeks' reading on news,
politics and the economy in two sections: **Analysis** (explainers, columns, economic and data analysis such
as the FT Big Read or Martin Wolf, The Economist, Project Syndicate, Le Monde's Décodeurs) and **Long reads**
(narrative, investigative and essay journalism: New Yorker, ProPublica, LRB, aggregators). Each entry gives
title, journalist, link, topic and a one-sentence explainer. Pieces come from the outlets you marked **Long
reads** on the Sources page, plus *suggested* pieces from other analysis and long-form outlets, a search of
them, and long-form aggregators (The Electric Typewriter, The Sunday Long Read, Longreads; switch them on or
off on the Sources page). Each section is spread across topics (economy counts double), with at most three
pieces per outlet of yours and one per other outlet. Explainers are the first sentence of each piece's
standfirst; bylines the feeds leave out are read from the article page's own metadata (JSON-LD or
`<meta name="author">`), and left blank when the page doesn't declare one. One piece is featured and
cross-referenced. Long-read outlets are saved as `briefing.long_reads` in `config.yaml`, aggregators as
`briefing.long_read_aggregators`.
**Outlets** lets you pick the outlets the briefing favours
(saved as `briefing.outlets` in `config.yaml`). Every rule used is explained at the bottom
of the page.

## Data

The **Data** tab is a dashboard of economic trackers and polls. Each one comes straight from the
organisation that produces it, through its public API (no keys needed):

| Section | What | From |
|---|---|---|
| France 2027 presidential election | First-round polling average (14 days), where candidates stand, second-round head-to-heads, latest polls | Every poll listed on Wikipedia's "Opinion polling for the 2027 French presidential election" page |
| Prices | Inflation and core inflation: US, euro area, France, Germany | BLS (US CPI), Eurostat (HICP) |
| Jobs | Unemployment rates; US payroll jobs | BLS, Eurostat |
| Growth | Real GDP, change on the previous quarter | OECD (US), Eurostat |
| Rates and markets | Fed funds and ECB deposit rate; 10-year yields (US, France, Germany, Italy); France–Germany spread; EUR/USD | New York Fed, US Treasury, ECB |
| Your series | Whatever you list in `datasets.yaml` (World Bank annual series by default) | as listed |

Each chart shows the latest value of every series and its change, and has a **Sources and
methods** box. It gives who produced the numbers, how (definition and methodology in plain
words), a link to the producer's page and the exact API request. **Table view** lists the plotted
values, and each series' own page lists every value.

The poll average is a plain summary, not a forecast. A poll that tests several line-ups counts
once, with each candidate's mean across them. Every point averages the polls whose fieldwork ended
in the 14 days before it.

Series refresh by themselves while Ground Larp runs: daily ones (rates, yields, polls) every 6
hours, monthly and quarterly ones once a day. A failed download is retried after an hour.
**Refresh now** fetches everything at once. The built-in charts and their methodology texts are
defined in `newsdesk/dashboard.yaml`, which is part of the code and goes to the server with
`./deploy.sh`.

## Long reads

**Long reads** (its own tab, next to Briefing) shows the day's list of possible long reads and the
featured piece. Press **Read & cross-check** on any of them: the piece is read in full from its page
(paywalled outlets only if you saved a subscription for them; otherwise Claude reads only the public page),
other coverage, experts' pieces, Wikipedia and World Bank data are gathered on its keywords, and Claude
writes a summary, a table of the data it relies on (figure, producer, method), a cross-check (confirmed,
differs, only in this piece, uncertain) and who the other sources are, citing every claim. Results are
kept, so reopening one is instant; **Redo** writes it again.

## Profiles, saved items and My news

Each person picks their name on **Who's reading?** (the name at the top right switches). Tabs,
included outlets, followed journalists, theme, saved items and reading history are per person; outlets'
details, subscriptions, the briefing and the Data page are shared. **☆ Save** on a story, article or long
read keeps it under **Saved**. **My news** compares what you opened with what was published and lists
your blindspots. Details: EXPLAINER.md §3b.

## Subscriptions and full texts

On an outlet's page, **Your subscription** accepts the cookies of your logged-in browser (exported
with an extension such as *Get cookies.txt LOCALLY*). newsdesk then reads that outlet's articles in
full: for the cross-checks, the briefing and the **Read the full text here** button. Free outlets
are read from their public pages without any login. The cookies stay in `subscriptions/` on that
machine (not in git, not synced); **Remove subscription** deletes them.

## Outlets in other languages

Outlets with a `language:` other than English in `sources.yaml` are translated into English on the
machine itself, with free offline models: headlines and summaries after each fetch, full texts
when you open them in the reader. French is kept as published (`translation.keep` in
`config.yaml`). Each language needs a one-time model download (~300 MB):
`python -m newsdesk translation needed`. Details: EXPLAINER.md §3b.

## Search

The search box asks a question of public sources: Google News coverage (each outlet's
reliability and lean), pieces from the organisations in `experts.yaml` (country, type,
funding and a cited lean), Wikipedia background, freely licensed pictures from Wikimedia
Commons (author and licence shown), and World Bank indicators matching the query with their
definitions. Searches are kept so you can reopen them.

**Optional written answers.** With `ai: {enabled: true}` in `config.yaml` and Anthropic
credentials (`ant auth login` or `ANTHROPIC_API_KEY`), a button on the Search and Briefing
pages asks Claude to write an answer or analysis from the gathered sources plus a few web
searches, with every claim linked. Each run costs money and only happens when you press it.

## Themes

Pick a theme in the top bar: Sober, Dark, Old school, Goofy, Cat, Candy. It's remembered in
your browser; `?theme=dark` in any URL also sets it.

## Ratings, lean, independence, and what gets included

- **Reliability** comes from Lin et al. (2023, *PNAS Nexus*): one 0–1 score per domain that
  combines NewsGuard, Media Bias/Fact Check, Ad Fontes Media, professional fact-checkers,
  Lasser et al. and the Iffy index, for 11,520 domains. Every outlet is looked up by its
  domains, including ones discovered by searches. Gaps in that data were imputed by the
  authors, and non-English outlets are covered less: see `ratings/README.md`.
- **Lean** comes from Robertson et al. (2018): which US partisans share a site, −1 to +1.
  It only describes US audiences. For outlets it misses (most non-US ones), or where you have
  a better source, add a cited lean in the outlet's edit form. Some outlets were seeded with
  the political position from their Wikipedia infobox, marked "needs review".
- **Independence**: independent / partly independent / not independent, with a one-line
  reason, stored in `sources.yaml` under `ownership`. Independent means not controlled by a
  government, a listed or conglomerate company, or one wealthy owner or family.
- **What gets included**: your `sources.yaml` outlets are shown. Outlets found by searches
  are shown only if their reliability is at least `min_reliability` (0.7) in `config.yaml`.
  Use **Include / Auto / Exclude** on the Sources page or an outlet's page to override.
  Excluded outlets are not fetched at all. The front page's **Outlets** menu can show
  everything.

## Journalists

**Add by name**: type a name and Ground Larp looks up the rest (employer, country, Bluesky,
Mastodon, X, Substack, website) in Wikidata, Bluesky's directory and Substack, shows where
each detail came from, and fills in the form for you to check and save. A Substack found
only by name is offered as a "possible match" unless something confirms it is the same
person. Substack posts appear on each card.

The **Journalists** page lists the people in `journalists.yaml`: employer (with that
outlet's ratings), beat, recent posts, articles with their byline, and "talking about":
the tabs their posts fall under, their hashtags and recurring words. Posts come from the
public RSS feeds Bluesky and Mastodon publish for each profile. X has no free feed, so X
handles are links only. No published dataset rates individual journalists' lean, so a
personal lean shows only if you add one with its source; otherwise the employer's is shown.

## How it works

- **Fetching** (`newsdesk/fetcher.py`) reads RSS feeds. It stores the headline,
  summary, link, date and the feed it came from. It does not scrape full article
  text; you read the article on the publisher's site.
- **Pictures**: taken from the feed itself (`media:content`, thumbnails, enclosures,
  or an `<img>` in the summary). For feeds without pictures, newsdesk reads the
  `og:image` tag (the link-preview picture) from the article page, at most
  `image_lookup_per_run` pages per fetch. Sites that refuse automated requests are
  skipped, and Google News links can't be resolved, so some stories show a plain
  panel with the outlet's name. Turn this off with `image_lookup: false` in `config.yaml`.
- **Discovery**: each query in `config.yaml` runs a Google News RSS search. Outlets
  that are not in `sources.yaml` are added as **unvetted** and get a dashed badge.
  Each one's page has a stub you can fill in and paste into `sources.yaml`.
- **Stories**: headlines from different outlets with enough keywords in common
  are grouped into one story. The story page breaks coverage down by ownership
  type, country and parent company.
- **Reliability**: each rating names its rater and links to it. Seeded ratings use
  Wikipedia's Perennial sources list (WP:RSP) and are marked `needs_review`
  (shown with a "?"). Once you have checked one, set `status: confirmed`.
- **Data** (`newsdesk/data.py`): each series stores the producing agency, the
  definition and methodology text, and the exact API request used.

## Tests

`python -m unittest discover tests` runs on sample feeds, with no network access.
