# feed-filter — feed, forum, and query triage

A simplified, Claude-Code-native reimplementation of [`loose-feeds`](https://github.com/irisTa56/loose-feeds), an archived project.

A local scheduler periodically runs `feed-filter run-scheduled`, whose article pass discovers new pages from registered sites, filters them against a prompt using cheap model calls, and writes the survivors as `type: feed` notes in the Obsidian vault's `Feeds/` folder.
Its forum pass does the same for registered Discourse forums, judging topics and popular posts on a sparse poll schedule and writing keeps as the same `Feeds/` notes.

## Design

Responsibilities split deterministically.
Plain Python owns everything verifiable and cheap — fetching, feed/scrape parsing, discovery, URL canonicalization, the seen-store, and the vault writer — exposed as a single `feed-filter` CLI.
The LLM owns only the genuinely fuzzy judgments, among them:

- picking what to register from discovery's candidates (at site registration, and again when a scrape site self-heals)
- authoring the descriptions the query gather searches on (ad hoc — no skill drives it yet)
- per-page keep/drop selection

There are three ways a page reaches the filter.
Two of them poll places you registered — article feeds and Discourse forums — so they return only what a known publisher published.
The third, `query-new`, describes what you want in natural language and asks Exa for pages whose meaning matches, which is how a page on a site nobody registered becomes reachable.

The `feed-filter` CLI emits JSON on stdout and is the only contract between the Python core and the Claude Code skills; the skills never reach into Python internals.
See [ARCHITECTURE.md](ARCHITECTURE.md) for the module-by-module map and the behavioral invariants.

## Prerequisites

- `OBSIDIAN_VAULT_PATH` set (by the workspace environment; see the root README's Setup) to the Obsidian vault; kept entries are written as `Feeds/` notes under it. An unset vault path makes a write fail loudly rather than silently dropping kept entries.
- `mise` for the toolchain and tasks.
- `EXA_API_KEY` in the environment of a `query-new` call, for the query gather only; export it for that command (from a secret manager, say) rather than into mise's environment. The feed and forum paths need no key; without one, `query-new` reports the missing key rather than failing.

## Setup

```sh
mise install          # install tools + generate the git pre-commit hook
cp prompts/selection.example.md prompts/selection.md   # then edit your keep/drop criteria
mise run pre-commit   # run the full QA gate (Python + markdown + shell + secrets + link check)
mise run qa:py:feed-filter   # run this member's Python gate (ruff, ty, pytest, coverage floor)
```

## Usage

Registration and the periodic run are driven by Claude Code skills, which wrap the CLI.
The CLI can also be run directly from the repo root.

### Register a site

Use the `kboat-add-feed-site` skill, or run the CLI directly.
Discovery determines whether a URL is a feed or a scrape site; registration snapshots the current back-catalog as already-seen so only entries appearing *after* registration are ever written as notes.

```sh
# Inspect what discovery finds (feed candidates and/or scrape clusters):
feed-filter discover https://example.com/blog

# Feed site:
feed-filter add-site --id example --name "Example Blog" --feed-url https://example.com/feed.xml

# Scrape site (index page + article URL pattern):
feed-filter add-site --id example --name "Example Blog" \
  --index-url https://example.com/blog --article-url-pattern '^/blog/[^/]+/?$'

feed-filter list-sites
```

`sites.toml` (the registry), `prompts/selection.md` (the keep/drop criteria), and `feed-filter.db` (the seen-store) are **gitignored local state** — personal config that stays on your machine.
Only the `prompts/selection.example.md` template is committed (Setup copies it to `prompts/selection.md`); set `FEED_FILTER_SELECTION` to keep the active prompt elsewhere.
Edit the registry by hand or via the skills.

### Pause or resume a site

To stop gathering a site without losing it — a chronically failing site, or one you simply want to mute for a while — disable it instead of deleting it:

```sh
feed-filter disable-site --site-id example   # the run skips it; config + seen-store kept
feed-filter enable-site  --site-id example   # resume gathering
```

A disabled site is skipped entirely (no fetch, no error, no notification) and stays in `sites.toml` with an `enabled = false` line.
Because its seen-store is preserved, re-enabling never floods the back-catalog.
It does not skip the pause either: nothing is gathered while a site is disabled, so whatever was published during the pause and is still in the feed or index is judged over the runs after it.
Deleting the block and re-registering does something different rather than the same thing again: on an article site `add-site` records the current entries as seen, so the gap is skipped unjudged rather than judged on return.

### Sites that need a browser (JS / anti-bot)

Most sites are fetched over plain HTTP.
A site that renders its feed or index with JavaScript, or gates it behind an anti-bot challenge such as Cloudflare, needs the opt-in browser path, which fetches through a headless Chromium driven by [Playwright](https://playwright.dev/python/).
Playwright is an optional dependency: a setup with no such site pulls in neither Playwright nor Chromium and pays nothing.

Install it only if you have such a site, from the repository root: a `uv sync` in this directory is exact to this member and uninstalls the root's dev tools.

```sh
uv sync --extra browser && uv run playwright install chromium   # also pulls a large Chromium download
```

Each Playwright release launches only its own Chromium build, so an upgrade needs the second command again.
The main checkout's post-merge hook, [`scripts/post-merge-sync.sh`](../../scripts/post-merge-sync.sh), runs it while an enabled site has the flag.

Register the site with `--requires-browser`; its cold-start snapshot then runs through the browser too:

```sh
feed-filter add-site --id example --name "Example (JS feed)" \
  --feed-url https://example.com/feed.xml --requires-browser
```

If the flag is set but the extra is not installed, the CLI fails fast with the exact install command — it never silently falls back to plain HTTP.

The anti-bot handling is deliberately narrow.
The browser context rebuilds Playwright's default User-Agent without the `HeadlessChrome` marker.
That marker is what Cloudflare's first-line bot check matches to serve a challenge headless Chromium cannot solve, so removing it makes those checks skip the challenge — there is no cookie seeding and no manual login step.
This covers the common first-line-bot-check class only; a site that still serves an interactive challenge after the User-Agent is normalized is unsupported, and surfaces as a recurring per-site error in run summaries rather than being worked around.

One further limit applies at judging time: the per-article body is fetched by the judge over plain HTTP (`WebFetch`), not through the browser.
A body behind the same gate the browser gather passed is therefore unreadable to the judge, so such an entry is judged on its feed summary — or, when that is too thin, written as a feed note (flagged `wall`) for manual review rather than content-filtered.

### Run the filter

Use the `kboat-feed-run` skill.
One pass gathers new entries across every enabled non-forum site, judges each against `prompts/selection.md` with a cheap **haiku** model call, writes the keeps as `Feeds/` notes in the vault, and records everything processed as seen.
A run is bounded by a per-site cap and a global cap on entries judged ([ARCHITECTURE's invariants](ARCHITECTURE.md#behavioral-invariants), "Run bounds").

### Search for pages by description

The query gather takes one or more natural-language descriptions instead of a site:

```sh
feed-filter query-new --query "personal write-ups about building your own map rendering or GPS trace tooling"
```

It emits the entry shape of `new-entries` plus the `query` that found each page and a `summary` preview on stdout; a judge reads past the preview by fetching the page, as it does for a scrape entry.
Pages already dispositioned (kept or dropped), or snapshotted at registration are dropped against the shared seen-store, so a query overlapping a registered feed costs no *judging*; the Exa request itself is already paid for by then, since the search precedes the dedupe.
Exa bills once per request, covering the first ten results; a result beyond ten is billed on top, so raising `--num-results` raises the per-query price.
A failed query is reported against itself and retried on the next run, leaving the others' results intact.

### Register a Discourse forum

Use the `kboat-add-feed-site` skill, or register directly:

```sh
# Register a Discourse forum (no back-catalog snapshot — admission is per-poll):
feed-filter add-forum --id erlang-forum --name "Erlang Forums" \
  --forum-url https://erlangforums.com \
  --forum-subject "Erlang"

# Optional tuning (all flags default to the values in forum_pipeline.py):
#   --like-threshold N           (default 6)  — Rule-B threshold when Rule A dropped the topic
#   --interest-like-threshold N  (default 3)  — Rule-B threshold when Rule A kept the topic
#   --daily-watch-count N        (default 3)  — how many daily-top topics to watch
#   --weekly-watch-count N       (default 5)  — how many weekly-top topics to watch
#   --poll-offsets-days N [N …]  (default "0 1 7") — days from first-seen at which to poll
```

Forum registration writes config only — no snapshot.
Unlike article sites (where a snapshot on registration prevents flooding the back-catalog on the first run), forum topics are admitted at poll time, so registration is safe without a snapshot.

### Run the forum filter

Use the `kboat-forum-run` skill.
One pass gathers Rule-A and Rule-B candidates from every enabled Discourse forum site, judges each with a model call, writes the keeps as `Feeds/` notes in the vault, and advances each topic's poll counter.
Judging is split by model — **Sonnet** for Rule A, **haiku** for Rule B — for the reason [ARCHITECTURE's skills section](ARCHITECTURE.md#skills-the-orchestration-layer) gives.

- **Rule A** — the topic OP (first post) is judged once for cross-domain interest, with the forum's own subject (`--forum-subject`) excluded as a match reason. Judged from the RSS snippet; fetches the topic page only when the snippet is too thin to decide.
- **Rule B** — any post whose like count meets the effective threshold is judged for "worth-reading information"; the native subject is not excluded.

The two rules are independent axes.
An OP dropped under Rule A (e.g. on-subject, so not cross-domain) is still re-judged by Rule B if it later gains likes, and an OP that is both cross-domain interesting and popular is recorded under both axes, but resolves to a single `Feeds/` note (see below).

Topics are polled on a sparse schedule (`--poll-offsets-days`, default 0, 1, and 7 days from first-seen) and retire after the last offset.
A re-reminded topic upserts the *same* `Feeds/` note (hash-named by the topic URL), so a topic never produces duplicate notes; the re-write resurfaces it by resetting the note's `read` and `dismissed` flags to `false`, so a topic the reader already finished with reappears when a new qualifying post arrives.

## Scheduling

The run **must execute locally** — the vault is the local iCloud folder, so a cloud runner cannot write the notes.
The Mac must be awake when the run is due.

Have a local scheduler (cron, launchd, or a supervisor that runs jobs on a schedule) run `feed-filter run-scheduled` from the repository root, with the workspace environment loaded (`eval "$(mise env)"`, or `mise exec --`), so `OBSIDIAN_VAULT_PATH` and the workspace venv are there.
It runs the article pass and then the forum pass, and the model calls inside them authenticate through the Claude Code CLI's stored login, so that login must be current.
Guidance:

- Schedule it on an **off-:00 minute** (e.g. `30 * * * *`) to avoid the top-of-hour congestion when many jobs fire at once.
- The command starts fresh each run with no memory of prior runs; the seen-store (`feed-filter.db`) is what carries state across runs.
- Show what it prints on stdout as a desktop notification: at most one line, composed by [`scheduled.py`](src/feed_filter/scheduled.py) without any text a feed or a site supplied, and nothing when no one needs to act.
  - A problem that lasts is told once, by the run that first meets it, so how often the command runs does not change how often it is told.
  - The details are in each pass's report under `logs/`, whose paths it prints on stderr.
- Run `feed-filter remind` to see what was told and has not cleared: it lists each problem on stderr, and prints one line on stdout where there is any.
  - Scheduled once a day with that line shown as a notification, it catches one that was missed.
- Treat a non-zero exit as the command itself failing, which no line on stdout reports.
- It heals no scrape site: a site whose pattern stopped matching is reported as an anomaly, and a manual `kboat-feed-run` heals it.

## Failure and self-heal behavior

The design favors **never-lost over never-duplicated**:

- An entry that errors during judging is written as a feed note anyway (with its title or a URL fallback) and then recorded seen — never silently dropped.
- A gather-time fetch failure records nothing seen, so the next run retries the site naturally; there is no cross-run backoff, so a permanently broken feed stays visible in run summaries by design.
- A gather failure is contained to the smallest unit that can still emit, whether it is a fetch error or one the CLI could not classify.
  - An *article* site's fetch failure stays its own: one site cannot discard the entries the other ~80 already fetched.
    - Its seen-store filtering is not yet guarded that way, so an unclassified failure there still ends the run.
  - A *forum* site's failure normally stays with the topic that hit it, so a partially-gathered forum still emits the topics it finished; the topic that did not complete is withheld from the poll worklist and re-polls next run.
    - A failure the gather cannot place on one topic is caught a level out and costs that site's whole Rule-A or Rule-B pass for the run, still leaving every other site's candidates standing.
  - An error the CLI could not classify is flagged as such, so the run summary reports it verbatim instead of narrating it as an unreachable site.
- The seen-store is the dedupe authority for article sources at gather time. The write-then-record pair runs in one process; a crash in the sub-millisecond gap between them re-runs the write next time, but the hash-named upsert makes that write idempotent — so even the crash window duplicates nothing.
- Forum sources keep a second dedupe authority scoped to individual posts, independent of the article seen-store, so a topic can re-write its feed note as later posts cross the like threshold (see [ARCHITECTURE.md](ARCHITECTURE.md) for the schema).
- A forum run advances a topic's poll counter **last**, after every candidate post is dispositioned — a crash before it costs at most one re-poll, never a lost post.

When a **scrape** site's index page yields zero pattern matches with no fetch error, it is usually because the stored `article_url_pattern` no longer matches the live page, not merely a quiet day.
One odd response can produce the same flag, so the run first gathers that site once more and, where the pattern matches again, reports the flag as transient and changes nothing.
Otherwise the run self-heals: it re-runs discovery, re-picks the cluster, rewrites the pattern in `sites.toml`, snapshots the newly-matched URLs as seen (the same flood guard as registration), and reports the change in the run's summary.
The heal is conditional on two things: that discovery read the page the gather reads — it fetches over plain HTTP, so for a `requires_browser` site it does not — and that an article cluster can be named in what came back.
Where either fails the run reports the site with what discovery returned and leaves its config alone; the repair from there is not the run's.
The heal writes no feed note; the feed notes are pages only, and operational notices go there too.
