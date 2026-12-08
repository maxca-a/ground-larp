# How Ground Larp works

A plain guide to the app, the two copies of it (laptop and home server), and how changes get
from one to the other. For day-to-day commands, see the **Home server** section of `README.md`.

---

## 1. The big picture

```
            LAPTOP  (~/Downloads/newsdesk-local)                      HOME SERVER  (max@192.168.1.175)
 ┌────────────────────────────────────────────┐              ┌─────────────────────────────────────────┐
 │ The code, in git: you and Claude edit here │              │ /var/lib/groundlarp/newsdesk: the code  │
 │                                            │ ./deploy.sh  │                                         │
 │ newsdesk runs on 127.0.0.1:8765            │ ───────────► │ runs as user groundlarp, sandboxed      │
 │  · only this computer can open it          │  (SSH +      │  on 0.0.0.0:8765                        │
 │  · uses Claude                             │   rsync)     │  · any device on the LAN or WireGuard   │
 │  · has a Stop button                       │              │  · Claude, walled in (§9)               │
 │                                            │              │  · always on, restarts by itself        │
 └────────────────────────────────────────────┘              └─────────────────────────────────────────┘
```

- **One codebase, two copies.** The laptop copy is where the code changes. The server copy only
  ever receives code from the laptop, through `./deploy.sh`.
- **Each copy has its own data.** Each has its own database (articles, briefings, history) and its
  own settings files. They don't sync by themselves (see §7).
- **Nothing goes through the internet.** Pushing code is a direct SSH connection from the laptop to
  the server on your home network. No GitHub, no cloud.

---

## 2. What the app does

Ground Larp is a personal news reader. For every story it shows who published it, who owns that
outlet, how the outlet is rated and by whom, and where each fact comes from.

| Page | What it shows |
|---|---|
| **Front page / Stories** | Headlines from your outlets' RSS feeds, grouped into stories when several outlets cover the same event. Filterable by your tabs (topics). |
| **Story page** | Every outlet's article on one story, broken down by ownership, country and lean, plus a **summary and cross-check** (§4). |
| **Sources** | Your outlets (`sources.yaml`): feeds, owners, funding, independence, reliability and lean ratings with citations. Editable from the page. |
| **Briefing** | The last 30 hours in three sections (World, USA, France & Europe), with pictures and data charts. Built at your first visit of the day. |
| **Long reads** | Two weeks of analysis and long-form pieces, a featured piece, and a **Read & cross-check** button per piece. |
| **Journalists** | People you follow (`journalists.yaml`): employer, beat, recent Bluesky/Mastodon/Substack posts, articles with their byline. |
| **Search** | Asks a question of public sources: Google News, expert organisations, Wikipedia, Wikimedia Commons, World Bank. |
| **Data** | Economic trackers and the French 2027 election polls, each with its source and methodology (§5). |
| **My news** | Your own reading compared with what was published, by region (a schematic world map), lean, outlet base and ownership, plus your **blindspots** (§3b). |
| **Saved** | Stories, articles and long reads you saved with **☆ Save**, kept until you remove them. |
| **Who's reading?** | Picks or creates a profile: each person's own tabs, outlets, journalists, saved items, theme and history (§3b). |

---

## 3. How it works inside

### One program, two jobs at once

Starting newsdesk (`python -m newsdesk serve`) launches one Python program that does two things:

1. **Web server (Flask).** Answers your browser: builds each page from the database.
2. **Background loop (a thread).** Every 30 minutes (`fetch_interval_minutes` in `config.yaml`) it:
   - fetches every RSS feed, stores new articles and groups them into stories;
   - reads link-preview pictures for articles whose feed had none;
   - fetches journalists' posts;
   - refreshes Data page series that are due (§5).

### Where things are stored

```
YAML files you edit  ──(registry.py loads them)──►  SQLite database (newsdesk.db)  ──►  web pages
sources.yaml, config.yaml, …                         articles, stories, ratings,
                                                     briefings, data series, polls…
```

- **YAML files** are your settings: outlets, tabs, journalists, extra data series. The web page
  can edit some of them (`editor.py` writes them back and keeps a `.bak` copy).
- **`newsdesk.db`** (SQLite, a single file) holds everything fetched or computed: articles,
  sources, briefings, story cross-checks, searches, data series and polls.
- **`.env`** holds secrets (the Claude token on the server). It isn't in git.
- **`subscriptions/`** holds the login cookies of the outlets you subscribe to, one file per outlet
  (§3b). Not in git, never synced.
- **Old data is removed automatically** (`retention.py`), once a day by the background loop:

  | What | Kept for |
  |---|---|
  | Articles and journalists' posts | 14 days after publication, the longest any page looks back. Saved items, and articles a claim cites, are kept. |
  | Full article texts | 14 days (read again if needed); saved pieces' texts are kept |
  | Briefings, story cross-checks | 14 days (cross-checks also go when their story's articles are gone, unless the story is saved) |
  | Your searches and "Read & cross-check" results | 30 days |
  | Each profile's reading history | 90 days |
  | Data series and polls | Forever: each refresh replaces values, so they don't grow |

  The fetchers also skip feed items already older than the limit, so nothing pruned comes back
  as "new". When a fifth of the file is free space, it's compacted. Change a limit under
  `retention:` in `config.yaml` or `config.local.yaml` (e.g. `retention: {articles: 30}`; `0`
  keeps forever). `python -m newsdesk prune --compact` runs it now and prints the file size.

### The code, file by file (`newsdesk/` folder)

| File | Role |
|---|---|
| `retention.py` | Removes old articles, posts, cached texts, briefings (see "Where things are stored") |
| `__main__.py` | Command line: `init`, `fetch`, `data`, `prune`, `serve` (with `--host`, `--port`, `--server`). |
| `app.py` | The web server: every page and button, and the background loop. |
| `db.py` | Database tables, plus upgrades for older database files. |
| `registry.py` | Loads the YAML files and copies them into the database. |
| `fetcher.py` | Reads RSS feeds, stores articles, finds new outlets, groups stories, finds pictures. |
| `ratings.py` | Looks up reliability (Lin et al. 2023) and lean (Robertson et al. 2018) by domain. |
| `editor.py` | Writes web-page edits back to `sources.yaml` / `config.yaml`. |
| `briefing.py` | Builds the daily briefing and the long-read list. |
| `journalists.py` | Journalists: profile lookup, posts, bylines. |
| `research.py` | The Search page: gathers coverage, experts, Wikipedia, pictures, World Bank data. |
| `fulltext.py` | Reads articles in full from their pages: free outlets directly, paywalled ones with your subscription's cookies (§3b). |
| `profiles.py` | Profiles, saved items and reading history (§3b). |
| `translate.py` | Offline translation into English of outlets in other languages (§3b). |
| `diet.py`, `places.py` | The **My news** page: your reading vs what was published, blindspots; places found in headlines. |
| `ai.py` | Everything that calls Claude (§4). |
| `xcheck.py` | **New.** Script versions of Claude features: the story cross-check, and bylines read from article pages. |
| `data.py` | **Rewritten.** Downloads data series from eight providers, with their provenance. |
| `polls.py` | **New.** Reads the French 2027 polls from Wikipedia and averages them. |
| `dashboard.py` | **New.** Builds the Data page: charts, latest values, sources. |
| `dashboard.yaml` | **New.** Defines the Data page's sections, charts and series, with methodology texts. |
| `charts.py` | Draws the charts (SVG, no JavaScript library). |
| `templates/`, `static/` | HTML pages, CSS, logo. |

Outside `newsdesk/`: `tests/` (30 automatic tests, no network needed), `ratings/` (the two rating
datasets), `requirements.txt` (Python packages), `start-newsdesk.sh` (laptop launcher),
`deploy.sh` and `deploy/` (server tooling, §8).

## 3b. Profiles, full texts and subscriptions

### Profiles

Everyone using newsdesk picks their name on **Who's reading?** (the name at the top right switches).
The browser remembers it in a cookie; there are no passwords, because the site is only reachable at
home. With a single profile (the laptop), nobody is asked.

| Each person's own | Shared by everyone |
|---|---|
| Tabs, included and excluded outlets, which journalists they follow, theme, saved items, reading history ("My news") | The outlets and their ratings (`sources.yaml`), journalists' details (`journalists.yaml`), subscriptions, the daily briefing, long reads, the Data page |

Profiles live in the database (`profiles` table) of each machine, so the server's profiles are
not on the laptop. The first profile created inherits the tabs and outlet choices set up before
profiles existed; later ones start from `config.yaml`'s tabs, or copy someone's settings.

The fetcher works for everyone at once:
- it tags articles with **everyone's** tabs, and each page shows only yours;
- an outlet stops being fetched only when **every** profile excludes it;
- journalists nobody follows aren't checked;
- the shared briefing uses the outlets **anyone** includes.

### Full texts (`fulltext.py`)

Used for the story cross-checks, the briefing, **Read & cross-check**, and the **Read the full text
here** button (on articles, saved items and long reads). For each article:
1. The page is downloaded with your subscription's cookies if you have one for that outlet,
   otherwise as an ordinary visitor. Paywalled outlets without a subscription are skipped
   (built-in list, plus `fulltext.paywalled` in `config.yaml`).
2. The text is taken from the page by **trafilatura** (a library made for this). If trafilatura
   isn't installed, or its result is clearly shorter, newsdesk falls back to the `articleBody` that
   news sites put in their page data for search engines (JSON-LD), then to the paragraphs inside
   `<article>`. Captions, "Recommended
   stories" lists and newsletter prompts are dropped. Under 150 words counts as a paywall or teaser.
3. It's cached in the database (`fulltext_cache`) for 14 days.

Requests to one site are spaced 2 seconds apart.

### Translation (`translate.py`)

Outlets publishing in another language have `language:` in `sources.yaml` (e.g. `language: es`).
Unless that language is listed under `translation.keep` in `config.yaml` (default: English and
French), their articles are translated into English **on the machine itself**:
- **Model:** the free OPUS-MT / Argos Translate models, run by CTranslate2 on the CPU. Nothing is
  sent to Google, Claude or anyone, and it costs nothing.
- **Headlines and summaries** are translated after each fetch. The English headline replaces the
  original (kept in `title_orig`, shown under the headline), so story grouping, tabs and the
  My news map work in English. An article is regrouped once translated, so a Spanish piece on the
  same event joins the English coverage.
- **Full texts** are translated when you open them in the reader (a few seconds to half a minute
  for a long piece), then cached for 14 days. **Show the original** switches back.
- **Quality:** good enough to follow the news, but names and nuances can come out wrong, and the
  page says it's a machine translation. Claude, for the cross-checks and the briefing, reads the
  original language directly.

Each language needs its model, downloaded once per machine into `models/translate/` (not in git,
not synced, about 300 MB each on disk; up to two are kept in memory while the app runs):

```
python -m newsdesk translation            # which languages your outlets use, and what is installed
python -m newsdesk translation needed     # download every missing model your outlets need
python -m newsdesk translation install es pt
python -m newsdesk translation test       # translate a sample sentence
python -m newsdesk translation remove pt
```

Models exist for about 50 languages, including Arabic, Chinese, Hindi, Indonesian, Japanese, Korean,
Persian, Portuguese, Russian, Spanish, Swahili, Turkish, Ukrainian and Urdu.
**Sources › Translation** shows the same status.

### Subscriptions

On an outlet's page, **Your subscription** takes the cookies your browser holds for that site:
1. Log in on the site.
2. Export the cookies with an extension such as *Get cookies.txt LOCALLY*.
3. Upload the file.

Only cookies for the outlet's own domains are kept, in `subscriptions/<outlet>.json`
(permissions 660, not in git, never synced, never shown again). newsdesk then reads one recent
article to check that the login works. When the site ends the session, the status turns to
*not working*: log in again and upload fresh cookies. **Remove subscription** deletes the file.

### My news and blindspots (`diet.py`)

Your reading is recorded only for your profile: stories you open, links to outlets you click, and full
texts you read in the app. It's compared with every story your included outlets published over the
same period (up to the 14 days articles are kept):
- **Map:** ten world regions, shaded by your share of a region vs the news's share (stories
  weighted by how many outlets covered them). Places are found in headlines by name (`places.py`),
  so it's a rough guide.
- **Mix:** the lean, base country and ownership type of the outlets you click, vs everything published.
- **Blindspots:**
  - big stories (5+ outlets, last 3 days) you haven't opened;
  - regions with at least 5% of the news but less than half that share of your reading;
  - stories covered at least 70% by one side, the side you read less listed first;
  - reliable outlets (0.80+) you never open, with their latest headline.

---

## 4. Claude (AI) on the laptop and on the server

Both copies can use Claude, through **Claude Code** logged in with your Claude plan, never an API
key. Each machine decides which features use it, in `config.yaml` plus its own `config.local.yaml`
(§7). The server's `config.local.yaml` keeps the automatic story cross-checks off, because each one
uses your plan's limits.

| Feature | When it runs | Laptop | Server |
|---|---|---|---|
| Briefing write-up | First briefing visit of the day | Claude | Claude (once a day) |
| Featured long-read guide | With the briefing | Claude | Claude |
| Story summary & cross-check | Opening a story | Claude | **Script** automatically, with a **Have Claude write it** button |
| Long read "Read & cross-check" | Button | Claude | Claude |
| Search "Write an answer" | Button | Claude | Claude |
| Long-read explainers | With the long-read list | **Script on both:** first sentence of the outlet's standfirst | same |
| Long-read missing bylines | With the long-read list | **Script on both:** read from the article page's metadata | same |

When Claude is unavailable (switched off, not logged in, or your plan's limit reached), every
feature falls back: the briefing to the plain digest, the story to the script cross-check, and the
buttons say why.

**How the app calls Claude.** `ai.py` runs the Claude Code command-line tool (`claude -p`):
- in an empty folder (`cache/claude-run`);
- with no MCP servers and no saved session;
- with only the tools a task needs: none for the briefing and story cross-checks, web search and
  web reading for the buttons.

It can't read or write files or run commands.

**What's different on the server.**
- **Logged in with a token.** Claude Code uses a token from `claude setup-token`, kept in the
  app's `.env` (`CLAUDE_CODE_OAUTH_TOKEN`).
- **No web reading.** `--server` removes WebFetch from Claude's tools: a page fetch would leave
  from the server, and an article's text could try to point it at a home-network address. Web
  search is done by Anthropic, so it's kept.
- **Walls around the whole app.** Claude runs inside the app's own user, sandbox and firewall
  (§9), so even if something went wrong it can only touch the app's folder and the internet.

**The script cross-check** (`xcheck.story`) works in three steps:
1. It shows the three most reliable outlets' own summaries, each named.
2. It pulls figures ("120 people", "40 percent", "$3 billion") and names out of every outlet's text.
3. It lists which figures and names several outlets **agree** on, where figures **differ** (same
   thing counted, different numbers), and what **only one outlet** reports.

It says on the page that a script made it. "Differ" is a lead to check, not a verdict.

**Bylines from the page** (`xcheck.page_author`). When a feed gives no author, newsdesk opens
the article page and reads the author the publisher declares for search engines (JSON-LD or
`<meta name="author">`). If the page declares none, the byline stays blank rather than guessed.

---

## 5. The Data tab

### Where the numbers come from

Each series is downloaded straight from its producer's public API. No API keys are needed.

| Provider (in `data.py`) | Used for |
|---|---|
| **Eurostat** | Euro-area, French and German inflation (HICP), unemployment and GDP |
| **ECB** | Deposit rate, EUR/USD, 10-year yields for France, Germany and Italy |
| **BLS** (US Bureau of Labor Statistics) | US inflation (CPI), unemployment, payroll jobs |
| **New York Fed** | US effective federal funds rate |
| **US Treasury** | US 10-year yield |
| **OECD** | US quarterly GDP growth |
| **World Bank** | Your annual series in `datasets.yaml` |
| **Wikipedia** | French 2027 election polls |
| *computed* | France–Germany spread = French yield − German yield |

For every series, newsdesk stores:
- the values;
- who produced them;
- the methodology text (written out in `dashboard.yaml` and checked against the producers' docs);
- the producer's web page;
- the exact API request.

All of this appears under **Sources and methods** on each chart.

Some series are computed from what the producer publishes:
- **Change on a year earlier** (`transform: yoy`) for US inflation, from the price index.
- **Change on the previous month** (`transform: diff`) for US payroll jobs.

### How the polls are read (`polls.py`)

1. **Download.** It downloads the Wikipedia page "Opinion polling for the 2027 French presidential
   election", where editors list every published poll and link to the pollster's release.
2. **Parse.** It reads the first-round tables: polling firm, fieldwork dates, sample, each
   candidate's score.
3. **One poll, several line-ups.** When a poll tests several line-ups of candidates, each
   candidate gets their **mean** across them. The poll then counts once.
4. **Trend.** Each weekly point averages every poll whose fieldwork ended in the **14 days**
   before it. The last point is the latest poll.
5. **Second round.** Each head-to-head (e.g. Lisnard vs. Le Pen) averages that pairing's polls in
   the 45 days up to its latest one.

It's a summary of the polls, not a forecast.

### When it updates

The background loop checks every 30 minutes which series are due:
- **Every 6 hours:** daily series and polls.
- **Every 24 hours:** monthly and quarterly series.
- **After 1 hour:** a series whose last download failed.

**Refresh now** on the page downloads everything at once. On a fresh database, the first visit to
Data starts the download, so reload after a minute.

### Changing the Data page

- **Built-in charts:** edit `newsdesk/dashboard.yaml`. It's code, so it goes to the server with
  `./deploy.sh`.
- **Your own extra series:** add them to `datasets.yaml`. It's a settings file, so it doesn't go
  with `./deploy.sh` (§7).

---

## 6. On the laptop

- **Start:** double-click **Ground Larp** on the Desktop or in the app menu. Both are
  `newsdesk.desktop` files that run `start-newsdesk.sh`.
- **What `start-newsdesk.sh` does:**
  1. Loads `.env` (secrets, if any).
  2. **If newsdesk is already running but the code changed since it started, it restarts it.**
     Your latest edits show up just by double-clicking.
  3. If it isn't running, it starts it in the background (log in `newsdesk.log`). On a new
     computer it first creates `.venv` (a private Python environment) and installs the packages.
  4. Opens **http://127.0.0.1:8765** in your browser.
- **Stop:** the **Stop Ground Larp** button at the bottom of any page.
- **Only this computer can open it** (it listens on 127.0.0.1).
- **Claude** uses the laptop's own Claude Code login (`claude` in a terminal).
- **If you move or rename the folder,** the shortcuts break (it happened once). Update the two
  paths in `newsdesk.desktop`, copy it to `~/Desktop` and `~/.local/share/applications`, or ask
  Claude to.

---

## 7. Git, and the three kinds of files

The project folder is a **git repository**: a history of saved versions ("commits") on the laptop
only, never pushed anywhere. Each change made with Claude becomes a commit you can inspect
(`git log`, `git show`) or undo (`git revert`).

| Kind | Files | In git? | Sent by `./deploy.sh`? |
|---|---|---|---|
| **Code** | `newsdesk/`, `tests/`, `ratings/`, `requirements.txt`, `README.md`, `deploy/` | yes | **yes** |
| **Settings** | `sources.yaml`, `config.yaml`, `journalists.yaml`, `experts.yaml`, `datasets.yaml` | yes | **no**, only with `push-config` / `pull-config` |
| **Machine-local** | `newsdesk.db` (with the profiles), `.env`, `config.local.yaml`, `subscriptions/`, `models/`, `.venv/`, `newsdesk.log`, `cache/`, `*.bak` | no (`.gitignore`) | **never** (`setup` copies the database and `.env` once, if the server has none) |

**`config.local.yaml`** holds settings for one machine only and overrides `config.yaml` there.
A section such as `ai:` only needs the keys that differ. The server's turns off automatic story
cross-checks:

```yaml
ai:
  story_auto: false
```

**Why settings don't travel with the code:** on the server you edit outlets, tabs and journalists
from its web page, and those edits are written to the server's YAML files. If every push
overwrote them with the laptop's copies, those edits would be lost.

---

## 8. How a push reaches the server (`deploy.sh`)

`deploy.sh` runs on the laptop and does everything over **SSH**, the encrypted remote login.
It logs in with the key pair created for this: `~/.ssh/id_ed25519` stays on the laptop, and its
public half is in the server's `~/.ssh/authorized_keys`, so no password is asked. Files are copied
with **rsync**, which sends only what changed.

### `./deploy.sh` (or `./deploy.sh push`), step by step

1. **Refuses uncommitted code.** The server only ever runs a version saved in git.
2. **Checks the SSH connection.**
3. **Copies the code to `~/newsdesk-staging`** (in max's home on the server), a test area.
   The running app is untouched.
4. **Copies the server's own YAML files into staging.** The tests then run against the server's
   real settings.
5. **Installs new Python packages** into the server's `.venv`, only if `requirements.txt` changed.
6. **Runs the 24 tests in staging.** **If any fails, it stops here:** the server keeps running the
   previous version, and you see the failure.
7. **Copies the tested code into `/var/lib/groundlarp/newsdesk`** and records the commit in
   `.deployed-commit` there.
8. **Checks the service files.** If `deploy/groundlarp.service` or `deploy/groundlarp-egress.service`
   changed, it prints the `sudo` command to install them. They live in `/etc`, which needs root, so
   you run that yourself.
9. **Restarts the service** with `sudo systemctl restart groundlarp.service`. That's the one
   command `max` may run as root without a password (§9). It waits until the page answers, then prints
   `==> Running: http://192.168.1.175:8765 (<commit> <message>)`.

### Other commands

| Command | What it does |
|---|---|
| `./deploy.sh setup` | First install of the code, after the one-time server steps (§9). Checks the server, copies the code, plus the YAML files, `.env` and `newsdesk.db` *if the server has none yet* (never overwrites). Creates `.venv` and runs the tests. |
| `./deploy.sh pull-config` | Copies the server's YAML files to the laptop. `git diff` then shows what changed; commit to keep them. |
| `./deploy.sh push-config` | Sends the laptop's YAML files to the server and restarts it. The server's previous copies go to `backups/<date-time>/` in the app folder. |
| `./deploy.sh status` | Is the service running, and is its commit the same as the laptop's? |
| `./deploy.sh logs` | Last 80 lines of the server's log (`logs -f` follows it live). |

Settings it reads from the environment: `NEWSDESK_SERVER` (default `max@192.168.1.175`; use your
WireGuard address when away), `NEWSDESK_APP` (default `/var/lib/groundlarp/newsdesk`), `NEWSDESK_PORT` (default 8765).
`FORCE=1 ./deploy.sh` pushes even with uncommitted changes.

---

## 9. On the server

### What's where

```
/var/lib/groundlarp/                 home of the `groundlarp` user: the only place the app can write
├── newsdesk/                        the live copy
│   ├── newsdesk/ tests/ ratings/    code (replaced by each push)
│   ├── *.yaml                       the server's own settings (edited by its web page)
│   ├── config.local.yaml            server-only settings (AI choices)
│   ├── newsdesk.db                  the server's own database
│   ├── .env                         the Claude token
│   ├── subscriptions/               your outlets' login cookies (one file each)
│   ├── models/translate/            offline translation models (one folder per language)
│   ├── .venv/                       its Python environment
│   ├── .deployed-commit             which git commit is running
│   └── backups/                     YAML copies saved by push-config
├── .local/bin/claude                Claude Code, installed for groundlarp only
└── .claude/                         Claude Code's own settings
~max/newsdesk-staging/               where pushes are tested before going live
/etc/systemd/system/groundlarp.service          the sandboxed service
/etc/systemd/system/groundlarp-egress.service   loads the firewall table before it
/etc/groundlarp/egress.nft                      the firewall table
/etc/sudoers.d/groundlarp                       lets max restart it, nothing more
```

**Who owns what.**
- The folders belong to the `groundlarp` group and are group-writable.
- `max` is in that group, so `deploy.sh` can deliver code and settings.
- The app, running as `groundlarp`, can't read anything of `max`'s.

### The walls around the app (and around Claude)

Claude Code is started by the app, so it inherits every wall below.

| Wall | What it does | Where it's set |
|---|---|---|
| Own user | The app runs as `groundlarp`, which owns only `/var/lib/groundlarp`. | `User=groundlarp` |
| Read-only system | Everything outside `/var/lib/groundlarp` is read-only for it. | `ProtectSystem=strict`, `ReadWritePaths=` |
| No home folders | `/home`, `/root` and `/run/user` are empty for it: it can't see your files, SSH keys or other services' data there. | `ProtectHome=yes` |
| No privileges | It can't become root or use setuid programs, has no capabilities, can't see devices or other processes, and can't change kernel settings. | `NoNewPrivileges`, `CapabilityBoundingSet=`, `PrivateDevices`, `ProtectProc`, `ProtectKernel*` |
| Private temp | It has its own empty `/tmp`. | `PrivateTmp=yes` |
| No home network | New connections from `groundlarp` to private addresses (your LAN, WireGuard, this server's other services, loopback) are refused, except DNS. The internet is allowed. People opening the page still get their replies. | `/etc/groundlarp/egress.nft` |
| No page fetching | Claude may search the web but not fetch pages itself. | `--server` (§4) |

`groundlarp.service` *requires* `groundlarp-egress.service`, so the app never starts without its
firewall table.

### How it runs

**systemd** is the Linux service manager. `groundlarp.service` tells it to run, as `groundlarp`:

```
/var/lib/groundlarp/newsdesk/.venv/bin/python -m newsdesk serve --host 0.0.0.0 --port 8765 --server
```

- **`--host 0.0.0.0`:** listen on every interface, so the LAN and WireGuard can open
  **http://192.168.1.175:8765**.
- **`--server`:** no Stop button, `/quit` refused, no page fetching for Claude.
- **Restarts itself:** it starts at boot and restarts 5 seconds after a crash.

Inside, it's the same program as on the laptop (§3): the web server plus the 30-minute background
loop for feeds, journalists and data series. It keeps the server's database up to date around the
clock.

### Managing it directly (after `ssh max@192.168.1.175`)

```
systemctl status groundlarp           # running?
sudo systemctl restart groundlarp     # restart
sudo systemctl stop groundlarp        # stop (start: sudo systemctl start groundlarp)
journalctl -u groundlarp -e           # its log
sudo nft list table inet groundlarp   # the firewall table, with how many connections it refused
```

### Security

- **The page has no login:** anyone who can reach port 8765 can read it, edit your sources and
  spend your Claude plan with the buttons.
- **That's acceptable only because it's reachable only from your LAN and WireGuard.** Never
  forward port 8765 on the router.
- **The Claude token in `.env` logs into your Claude account.** It's readable only by
  `groundlarp` and the group (`max`). Revoke it in your Claude account settings if the server is
  ever compromised.
- **The laptop's SSH key has no passphrase.** Anyone who can read your laptop's files can log in to
  the server as `max`. `ssh-keygen -p -f ~/.ssh/id_ed25519` adds a passphrase (then run `ssh-add`
  once per session before deploying).

---

## 10. The routine, in short

**A code change** (new feature, fix):
```
# 1. change it (with Claude), then try it: double-click the desktop icon
.venv/bin/python -m unittest discover tests   # 2. tests pass?
git add -A && git commit -m "What changed"    # 3. save the version
./deploy.sh                                   # 4. test on the server, then go live
./deploy.sh status                            # 5. same commit on both?
```

**A bad version on the server:** `git revert HEAD`, then `./deploy.sh`.

**Settings edited on the server, wanted on the laptop:** `./deploy.sh pull-config`, then `git diff`
and `git commit -am "Settings from the server"`.

**Settings edited on the laptop, wanted on the server:** `./deploy.sh pull-config` first if you
might have edited anything on the server, then `./deploy.sh push-config`.
