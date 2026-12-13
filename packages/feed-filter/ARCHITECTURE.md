# Architecture

This document is the deep reference for how feed-filter is put together.
`CLAUDE.md` carries the day-to-day operational rules; `README.md` is the user-facing guide.
Read this when a change touches more than one module or the Python ↔ skills contract.

## The split: deterministic Python vs. LLM

Everything verifiable and cheap is plain Python — fetching, feed/scrape parsing, discovery, URL canonicalization, the seen-store, and the vault writer.
The LLM owns only the genuinely fuzzy judgments, among them picking what to register from discovery's candidates (at site registration, and again when a scrape site self-heals), authoring the descriptions `query-new` searches on (ad hoc — no skill drives it yet), and per-page keep/drop at run time.

A single `feed-filter <subcommand>` CLI emitting JSON on stdout is the **only** contract between the Python core and the Claude Code skills.
Skills never reach into Python internals.
The whole tool is synchronous: a sequential CLI batch over a sync `httpx.Client`, with `asyncio` only at the one boundary named below.
The article-path gather (`new-entries`) fetches independent hosts concurrently with a bounded thread pool over the sync client — threads, not `asyncio`.
`run-articles` and `run-forum` likewise each have a bounded pool of threads judging candidates, each judgment running its own event loop inside `judge.SdkRunner`, while every write stays on the main thread.
The one `asyncio` boundary is the code-driven judge's model call (`judge.SdkRunner`): the Claude Agent SDK's API is async, so each call runs its own event loop inside that class and nothing else in the package touches one.
Same-host sites are serialized within one worker, and the seen-store filter stays on the main thread, so the concurrency collapses only the network wall-clock (see the gather-concurrency invariant below).

## Python core (`src/feed_filter/`)

Pure primitives:

- `config.py` — constants and env-overridable paths (`FEED_FILTER_DB`, `FEED_FILTER_SITES`, `FEED_FILTER_SELECTION`, `FEED_FILTER_LOG_DIR`), plus `vault_path()`, the `Feeds/`-note vault root read from `OBSIDIAN_VAULT_PATH`.
- `kboat.canonical` (in the `kboat` package, not this one) — URL canonicalization.
  - **Always dedupe on `canonical_url`, never the raw URL.**
  - It lives there because the vault's note slug is the hash of the same canonical form, so a second copy would let a `Feeds/` note and the seen-store that gates it disagree about what one page is.
- `seen.py` — the sqlite seen-store; the sole dedupe authority.
  - It also owns the ordered migration list every colocated table shares (one `user_version` counter); each migration's statements and its version stamp commit in one transaction, so an interrupted upgrade rolls back whole and the next open retries it.
- `site_health.py` — the durable per-site consecutive-failure counter (`site_health` table, v4 migration in `seen.py`); source-kind-agnostic, keyed by `site_id`.
  - Operational telemetry, **not** dedupe/never-lost state (see the site-health invariant below).
- `body_cache.py` — a transient per-run cache of full feed bodies (`entry_body` table, v5 migration in `seen.py`), rewritten wholesale each `new-entries`.
  - It keeps the article off `new-entries`' stdout: that command emits no body text, and `entry-body` prints the body, or its preview, for whoever judges the entry.
  - `run-articles` neither writes nor reads it, since it holds each body in process for its judge.
  - Operational cache, **not** dedupe/never-lost state — a miss just falls the judge back to a `WebFetch`.
- `sites.py` — `sites.toml` read/write (via `tomlkit`, preserving formatting).
- `json_text.py` — the rule for a lone surrogate `json.loads` hands back, which every JSON reader (`discourse`, `exa`) applies to each string field at its read; the module docstring states the rule and its reasons.

Deterministic httpx ingestion:

- `fetch.py` — sync `httpx` fetch; retries throttling statuses (`429`/`503`) up to a bounded count, honoring `Retry-After`, so the forum gather loop survives Discourse rate limits instead of shedding topics to the next run.
- `feeds.py` — feed parsing (`feedparser`).
  - The entry `summary` is the richest available body flattened to plain text (`html_to_text`) and capped at `MAX_BODY_CHARS` (50k): a full-text feed (WordPress/Medium/Substack, e.g. thenewstack.io) ships the whole article in `content:encoded` (exposed by feedparser as `entry.content`) while `<description>` (`entry.summary`) is a truncated excerpt, so `_entry_body` prefers `content:encoded` and falls back to `<description>`.
    - Handing the judge the full body lets it assess depth from the feed itself instead of forcing a per-article fetch that a gated site (Cloudflare) returns as a wall; the cap only guards against a pathological megabyte-scale body, never a normal article.
    - `run-articles` gives the judge that body's preview in its task and the whole body as a tool it calls only where the preview leaves the entry in scope.
  - The dedupe key is normally the resolved entry link, but a Medium item (`<guid>` of the form `medium.com/p/<hash>`) keys on that guid instead (`_dedupe_url`): Medium serves the same article under shifting link hosts (`medium.com/<pub>/` vs a publication custom domain like `netflixtechblog.com`), so the link forks the key and re-reminds when the host flips, while the `/p/<hash>` guid is invariant and 302-redirects to the live article.
    - The other historical fork, a `?source=` attribution param, is handled separately by `kboat.canonical`'s tracking-param stripping; the host shift is the residual cause the guid addresses.
- `scrape.py` — index-page scraping (`selectolax`).
- `exa.py` — the query gather's network layer: one neural search per `--query` against Exa, returning `QueryHit`s (url, title, Exa's cached page text) plus the request's reported cost.
  - Network-only and per-query fail-soft — a failed query returns an outcome carrying its error so the run's other queries still emit.
  - `EXA_API_KEY` is read at call time and never emitted.

Discovery:

- `discover.py` — 4-layer zero-input feed/scrape discovery: self-feed → `rel=alternate` → typical-path probe → index-page clustering.

Browser path (opt-in):

- `browser.py` — synchronous Playwright gather: lazy single-instance Chromium, a cold non-persisted context, and the `require_playwright_*` install gates.
  - The User-Agent is rebuilt without the `HeadlessChrome` marker to skip Cloudflare's first-line bot check.
  - Replaying clearance cookies re-triggers the challenge on a headless session, so the context is deliberately not persisted.

Side effects and orchestration:

- `vault.py` — the vault output sink (`write_feed_note`); writes a kept entry as a hash-named `Feeds/` note via `kboat.write.upsert` (schema `FEED`), under the shared vault lock (`kboat.lock`) so the write cannot interleave with a K-Boat run.
  - Raises `VaultError` on a write the writer refused — its subclass `VaultRepeatedKeyError` where the note names a key on more than one line — and `VaultLockedError` when the lock's bounded wait expires with another run still holding it; whichever it is, a failed write is never recorded seen.
- `pipeline.py` — the per-site gather, with `fetch_entries` branching to the httpx or browser transport on a site's `requires_browser` flag (seen-filter + per-site cap + the `zero_links` self-heal signal).
  - A feed URL answering with a body that holds no feed (a dropped feed redirecting to the home page) is a gather `error` through `parse_feed_strict`, since nothing else about that `200` says the feed is gone; a well-formed feed with no items is not one.
    - Forum admission and discovery's probes keep `parse_feed`, where no feed and no entries are the same answer, the forum path having `zero_links` to surface it.
  - A gather is `fetch_site` (network-only, DB-free, thread-safe) then `filter_gathered` (seen-filter + cap, main-thread only); `_gather_articles` (in `cli.py`, shared by `new-entries` and `run-articles`) drives the two halves separately to fetch hosts concurrently.
- `judge.py` — the keep/drop judgment the run commands call from code ([issue #275](https://github.com/irisTa56/k-boat/issues/275)): it composes the judging task, calls the model once through a `Runner` (`SdkRunner`, the Claude Agent SDK), and checks the answer against the criteria file's Output shape.
  - It judges an article entry, and a forum candidate under Rule A (`judge_topic`) or Rule B (`judge_post`), whose answer has no `wall`.
  - The judge gets WebFetch unless the call withholds it, as Rule B's does, and, where the gather found a feed body, an in-process tool serving it; no setting source, MCP server or write tool reaches it.
- `replay.py` — judges again the article entries a finished run decided, read back from the seen-store, to compare the code-driven judge with what that run decided on the same inputs; it writes nothing but its report.
- `judged_run.py` — the judge-and-write loop the code-driven runs share: each unit is judged on a bounded pool of threads and its disposition written on the main thread as its judgment arrives, under the same never-lost rules as the disposition commands.
  - A held vault defers that unit and a note naming a key twice is reported, and the run carries on past both; any other write failure stops it, leaving every unit not yet written unrecorded.
  - A failed judgment is written as a "judging failed" note only once a later one succeeds or the run ends, since `JUDGE_ERROR_STREAK` failing in a row is an outage and stops the run with them left unrecorded.
  - Its report, also written to a file under `FEED_FILTER_LOG_DIR`, gives each unit's `outcome` with the verdict and the SDK session behind it.
- `article_run.py` — an article run's units and dispositions: each gathered entry, judged through `judge.py`, gets the disposition `remind` or `mark-seen` would write.
- `cli.py` + `__main__.py` — argparse subcommand dispatch tying it all together.
  - Each browser-using command (`new-entries`, `run-articles`, `add-site`, `heal-site`, `resnapshot-site`) gates on the Playwright install and tears the browser down in a `finally`.

## Discourse forum adapter (`src/feed_filter/`)

A second gather/judge/remind path for Discourse forums.
The forum kind extends the existing abstractions — `SiteConfig.kind == "forum"`, the seen-store migration framework, `parse_feed`/`Entry`, the shared `write_feed_note` vault sink — and adds only the genuinely new surface.

New modules:

- `discourse.py` — URL derivation (`latest_feed_url`, `top_feed_url`, `topic_json_url`), topic-id extraction (`topic_id_from_url`), and JSON parsing (`parse_topic` → `ForumTopic` + `list[ForumPost]`, reading `post_stream.posts` and taking each post's like count from `actions_summary id==2`).
  - All HTTP and RSS goes through the reused `fetch`/`parse_feed` primitives.
- `forum_store.py` — the post-grain dedupe authority in its own two tables: `admit_topic` / `set_op_verdict` / `is_post_seen` / `record_post` / `due_topics` / `finalize_poll` / `last_like_count`, and `judged_topics` / `seen_posts` reading a window's verdicts back for a replay.
- `forum_pipeline.py` — `admit_from_feeds` (RSS ingestion + Rule-A candidate emission + the `zero_links` zero-admission signal) and `gather_forum` (due-topic Rule-B candidate assembly + `polled_topics` finalize worklist).
- `forum_replay.py` — judges again the forum verdicts a finished run recorded, to compare with what that run decided.
  - The forum tables keep no judged text, title or URL, so it fetches them again: a Rule-A opening post off `latest.rss` where the forum still lists the topic and off the topic's JSON where not, a Rule-B post off the topic's JSON; it writes nothing but its report.
- `forum_run.py` — a forum run's units and dispositions, on `judged_run.py`'s loop: a Rule-A opening post is judged on Sonnet and each Rule-B trigger post on haiku, each disposition is written as `forum-remind` or `forum-mark-seen` would on its own rule's axis, and a polled topic is advanced as `forum-poll-done` does once every unit of it is written.

State store (v2 migration in `seen.py`, colocated for shared `user_version`):

- `forum_watch` — `(site_id, topic_id)` PK; tracks `first_seen_at`, `op_interest_kept`, `completed_polls`, `last_like_count`, `retired`, `poll_eligible` (v3).
  - Admission is idempotent (`INSERT-OR-IGNORE`).
  - Retirement is offset-only.
- `forum_post_seen` — `(site_id, post_id)` PK; tracks `topic_id`, `kept`, `seen_at`.

Poll set is bounded to the top-N: only a topic surfaced by a top feed (`top.rss` daily ∪ weekly) is admitted `poll_eligible=1` and JSON-polled for Rule B.
A `latest.rss`-only topic is admitted for Rule-A judged-once tracking but never polled, so the per-run JSON sweep is the top-N, not every latest topic — the prior all-latest sweep tripped the forum's anonymous rate limit (429).
A topic first seen in `latest.rss` is upgraded to poll-eligible (one-directional) if it later appears in a top feed.

Watch/poll schedule: each poll-eligible topic is polled only at `poll_offsets_days` (default `[0, 1, 7]`) from first-seen.
A missed/offline run is caught up at the next run; several elapsed offsets collapse into one poll.
A topic retires after its last offset (`completed_polls >= len(offsets)`).
A topic whose JSON returns a permanent 404/410 (deleted/gone) advances its poll anyway, so a dead topic drains toward retirement instead of re-fetching every run; a transient error (throttle/5xx/transport) does not advance and re-polls next run, and neither does a body that is no topic JSON (a page served with 200), which would otherwise read as a topic with no posts.
A momentary 404 advances only one offset and self-corrects on the next successful poll, so the default `[0, 1, 7]` schedule tolerates a transient blip; a single-offset schedule (`[0]`) has no such tolerance — one 404 retires the topic, and retirement is not reversible.

The two rules:

- **Rule A** — the topic OP is judged once for cross-domain interest, with the forum's own `forum_subject` excluded as a match reason.
  - Emitted by `admit_from_feeds` from the RSS `title`/`summary`; no JSON fetch needed.
  - Two-stage: judge from the OP snippet first; `WebFetch` the topic page only when the snippet is too thin.
- **Rule B** — any post whose like count ≥ the effective threshold is judged for "worth-reading information"; native subject is not excluded.
  - Effective threshold = `interest_like_threshold` when Rule A kept the topic, else `like_threshold`.
  - Emitted by `gather_forum` from the topic JSON (`/t/<id>.json`).

Forum keeps become `Feeds/` notes like article keeps, hash-named by the topic URL and carrying `feed_kind: forum`; each note points at the topic top.
A re-reminded topic (a later qualifying post) upserts the *same* note idempotently — no duplicate — which subsumes the old "at most one open reminder per topic" suppression; the re-write resurfaces the topic by resetting the two hiding flags, `read` and `dismissed`, to `false`, while the reader's `shelved` flag is preserved.
The forum path deliberately re-writes the note as new posts qualify, which is why it dedupes in its own tables (`forum_store.py`) rather than `seen.py` (see the dedupe-authority carve-out under Behavioral invariants).

## CLI subcommands (the JSON contract)

| Command | Purpose |
| --- | --- |
| `discover` | find feed/scrape candidates for a URL |
| `add-site` | register a site (snapshots seen, then writes config) |
| `list-sites` | list registered sites (with enabled/disabled status) as a bare JSON array, one object per site, naming it `id` where the other commands emit `site_id` |
| `selection-path` | print the active keep/drop criteria file (`{path}`, honoring `FEED_FILTER_SELECTION`) that each judge reads; exits non-zero when the file is absent |
| `new-entries` | gather new, unseen entries across non-forum sites (no body text on stdout; the full body is cached for `entry-body`) |
| `query-new` | gather new, unseen pages by neural-searching one or more `--query` descriptions (Exa); the entry shape of `new-entries`, plus a `summary` preview (nothing caches a query entry's text) and `query` provenance. `queries[].new` counts pages that survived both dedupe layers, *before* the global cap, and `cost_dollars` is a floor (a request answered with an unparseable body reports nothing) |
| `entry-body` | print one gathered entry's full cached body, or with `--preview` its first `SUMMARY_PREVIEW_CHARS`, for the judge (`{url, body}` with `url` canonicalized; `body` is `null` on a cache miss) |
| `run-articles` | run one article pass from code: gather as `new-entries` does, judge each entry, and write its disposition as `remind` / `mark-seen` would (`{complete, log, stopped, entries, sites, totals}`, each entry's `outcome` one of `article_run.OUTCOMES`); exits non-zero when it stopped, on a write failure that will recur or a streak of failed judgments. Self-heal and the run summary stay with the calling session |
| `judge-entry` | judge one article entry through the code-driven judge, recording nothing (`{site_id, url, verdict, body_source, error, session_id, cost_usd}`) |
| `replay-judge` | judge again the article entries a finished run decided between two local times and compare with what it did; the report also goes to a file under `FEED_FILTER_LOG_DIR` (default `logs/`), which it names as `log` |
| `judge-topic` | judge one forum topic's opening post under Rule A (Sonnet), or with `--post-id` that post under Rule B (haiku), through the code-driven judge, recording nothing (`{site_id, rule, topic_id, post_id, topic_url, source, verdict, error, session_id, cost_usd}`) |
| `replay-forum` | judge again the forum verdicts a finished run recorded between two local times and compare with what it did; the report goes to a file as `replay-judge`'s does |
| `remind` | write a kept entry as a `Feeds/` note and record it seen (`--wall` flags a login/paywall page, `--summary` optional) |
| `mark-seen` | record a dropped entry seen (`kept=0`) |
| `heal-site` | rewrite a scrape pattern and re-snapshot |
| `resnapshot-site` | re-scrape a scrape site under its stored pattern and mark the matches seen, writing no config |
| `disable-site` / `enable-site` | pause / resume a site without losing it |
| `add-forum` | register a Discourse forum (writes config only, no snapshot) |
| `forum-new` | gather Rule-A and Rule-B candidates across forum sites |
| `forum-remind` | write a kept forum topic as a `Feeds/` note and record the disposition (kept=1): `--post-id` → post-grain seen, `--is-op` → topic-grain verdict |
| `forum-mark-seen` | record a dropped disposition (kept=0); no note written; same `--post-id`/`--is-op` axes |
| `forum-poll-done` | advance the poll counter for one topic (call last, after all posts dispositioned) |
| `run-forum` | run one forum pass from code: gather as `forum-new` does, judge each Rule-A opening post and Rule-B trigger post, write its disposition as `forum-remind` / `forum-mark-seen` would, and advance each polled topic once every unit of it is written (`{complete, log, stopped, entries, polls_finalized, sites, discourse_fetches, totals}`, each entry's `outcome` one of `forum_run.OUTCOMES`); exits non-zero when it stopped, as `run-articles` does. The run summary stays with the calling session |

The four recording commands (`remind`, `mark-seen`, `forum-remind`, `forum-mark-seen`) take the page-derived text either as `--title` and `--summary` or, with `--fields-stdin`, as a JSON object of those keys on stdin.
The stdin form exists for a run held by a check that reads a command's text, which denies a title spelling a word it watches for; a file redirected in keeps that text off the command line and records it unchanged.

`new-entries` filters to `kind != "forum"` and `forum-new` filters to `kind == "forum"` — neither path ever sees the other's sites.
Both filter on `enabled` as well, so a paused site reaches no gather at all and appears in no run's per-site report.
`query-new` is registry-free: it belongs to no site, stamps every entry `site_id: "exa"`, and shares only the seen-store, so a page another gather already dispositioned (kept or dropped), or snapshotted at registration is dropped rather than re-offered.
`new-entries` puts none of an entry's body on stdout and caches the full body (`body_cache`) for `entry-body`.
Leaving the preview off stdout too matters because a session reading that output re-reads it on every later turn, and a full gather's previews (~500 chars × the global cap) would ride along through all of them.

## Skills (the orchestration layer)

Four skills in the repo-root `skills/` drive the CLI; the two run skills leave gathering, judging and writing to one command each and keep what needs judgement of their own: reading the report, self-heal, and the run summary.
`query-new` has no skill behind it yet — it is a CLI a human runs by hand, and the scheduled routine does not call it.
`prompts/selection.md` is the keep/drop prompt, which `judge.py` gives whole to each judge.

- `kboat-add-feed-site` — main-model registration, one chain per source kind:
  - an article site: discover → pick cluster → `add-site`;
  - a Discourse forum: confirm the instance → infer `--forum-subject` → `add-forum`.
- `kboat-feed-run` — the periodic article run: `run-articles` (gather → haiku keep/drop → write) → self-heal → run summary.
- `kboat-manage-feed-sites` — ad-hoc pause/resume via `disable-site`/`enable-site`, on/off status from `list-sites`, and the fix for a site that moved (a hand-edit of the one URL field in `sites.toml`, plus a `resnapshot-site` for a **scrape** site whose article URLs changed — the feed path has no such command).
- `kboat-forum-run` — the periodic forum run: `run-forum` (gather → Rule-A (Sonnet) / Rule-B (haiku) judgment → write → poll advance) → run summary.
  - Rule A is on the stronger model because the cross-domain call (native subject excluded, ecosystem tooling is not cross-domain) proved too subtle for haiku in practice.

## Behavioral invariants

These are the rules a multi-module change must preserve, each named with where it is enforced.
The user-facing narrative of the observable behavior is README's "Failure and self-heal behavior" — keep the two in sync.

- **Never-lost over never-duplicated.** `cmd_remind` (`cli.py`) writes the note *then* records seen, recording only on success; `write_feed_note` raises `VaultError` on a write the writer refused, `VaultLockedError` when the vault lock's wait expires, `VaultLockUnavailableError` when that lock cannot be operated at all, and lets an `OSError` from the atomic write propagate (`vault.py`), so a failed write is never recorded as seen.
  - `VaultLockedError` and `VaultRepeatedKeyError` are the two that do not recur for the run as a whole — the holder finishes, and a repeated key concerns one note — so `run-articles` and `run-forum` record each as the entry's `outcome` and carry on rather than stopping (`judged_run.guarded_write`), and `main` prints each as a `status` record on stdout for a caller of the per-step commands to do the same.
  - A judging error still writes the note (title or URL fallback) before recording.
  - The only duplicate window is a crash in the gap between write and record — and the hash-named upsert makes even that re-run write idempotent, so nothing duplicates.
- **Never-lost at post grain (forum).** `cmd_forum_remind` mirrors the above for forum posts: the note write *then* the DB write, only on success.
  - `cmd_forum_poll_done` must be the **last** call for a topic in a run, after every candidate is dispositioned — advancing the watch before disposition can cause a loss.
    - `run-forum` holds to it by advancing a topic only once every unit of it has a recorded disposition, so a unit a stop or a held vault left unwritten keeps its topic due.
  - A crash before `forum-poll-done` costs at most one re-poll; `forum_post_seen` dedups the already-seen posts, and the hash-named upsert makes a re-written note idempotent, so no duplicate results.
- **Two independent dedupe axes (forum).** Rule A and Rule B dedupe separately, and the OP may be taken up under both.
  - A Rule-A disposition writes only the **topic-grain** verdict `forum_watch.op_interest_kept` (via `--is-op`); a Rule-B disposition writes only the **post-grain** `forum_post_seen` (via `--post-id`).
    - The two flags are orthogonal in `cmd_forum_remind`/`cmd_forum_mark_seen`.
  - Because Rule A reads the OP from RSS and never holds its `post_id`, it never marks the OP seen at post grain — so an OP dropped for interest under Rule A is still re-judged by Rule B if it later gains likes.
  - An OP that is both interesting and popular is recorded under **both** axes, but yields **one** note: both `forum-remind` calls hash-name by the same topic URL, so the second upserts the same `Feeds/` note the first wrote — one note per topic, each disposition still recorded.
- **Seen-store is the dedupe authority at gather time (for non-forum sources).**
  - Dedupe happens in `seen.py`/`pipeline.py` on `canonical_url`; the sink now also dedupes (a hash-named `kboat.write.upsert` is idempotent), but the seen-store remains the authority that stops an already-processed article from being re-gathered and re-judged.
  - A gather-time fetch failure records nothing, so the next run retries — there is no *cross-run* backoff (within a single fetch, `fetch.py` does retry transient `429`/`503` throttling per `Retry-After`).
  - **Forum carve-out:** the forum adapter is a second, post-grain dedupe authority in `forum_store.py` / `forum_post_seen`.
    - Post-grain re-reminding is deliberate (a later post on a watched topic crosses the like bar); this suspends the "seen is final" invariant for forum sources only, leaving `seen.py` and every non-forum path untouched.
- **A query gather offers, never records.**
  - `cmd_query_new` (`cli.py`) reads the seen-store and writes nothing to it, exactly like `new-entries` — the disposition commands (`remind` / `mark-seen`, and `run-articles`, which records as they do) are the sole recorders.
  - Two dedupe layers run before the cap: the seen-store (a page already dispositioned (kept or dropped), or snapshotted at registration), then a within-run set (a page two queries both return, keeping the earlier query's copy).
  - A page truncated by the global cap stays unrecorded and reappears next run.
- **A failed query loses only itself.**
  - Each `--query` is independent in `cmd_query_new`: a transport, status, or malformed-payload failure is reported in that query's `queries[]` row and records nothing, so the run's other queries still emit and the failed one retries next run.
  - A missing `EXA_API_KEY` surfaces the same way (an `ExaError` per query) rather than aborting the run — the same never-lost bias as a gather-time fetch failure.
- **A failed forum topic loses only itself.**
  - The forum gather is a sequential loop, not a pool drain, so isolation is placed at the grain the never-lost invariant is stated at: the per-topic loop in `gather_forum` absorbs an unclassified exception exactly where it already absorbs a `FetchError`, and a partially-gathered site emits the topics it finished.
  - A topic that did not complete contributes only an error message.
    - Each topic's whole contribution is assembled by `_gather_topic` and committed to the result only once it is complete, so a topic that raised cannot reach `polled_topics` and have its poll advanced past posts nobody dispositioned — it re-polls next run, having recorded nothing.
    - This is the property the design turns on, because `polls` is the worklist of topics a run advances (`run-forum`, or a caller of `forum-poll-done`).
    - Withholding an incomplete topic is accepted rather than bounded, and the cost is site-wide, not per topic.
      - Bounding it would take a durable per-topic failure count, and retiring a topic after N failures would discard it over what is usually our own bug.
    - `finalize_poll` is the only writer of `completed_polls`/`retired`, so a topic that never completes stays due forever — and an unclassified failure is usually a code bug, which hits *every* due topic.
    - None of the due topics retires, because none completes — and the admission keeps enrolling more, so the due set grows monotonically and each run spends one topic-JSON call and one error message per due topic.
      - Narrowing or pausing the admission does not drain the stuck ones; only fixing the cause does.
    - The signal holds up as the due set grows: `unexpected` is OR'd across due topics, so `unexpected_error` keeps reporting the site as long as any one topic reaches the failing code.
    - What identifies a stuck due set in a run is a shape a human reads back off the summary — errors reported while `polls` came back empty.
      - The run skill is not asked to detect that conjunction; a human acting on the summary is the drain.
  - The Rule-A admission keeps a whole-path grain deliberately, not by oversight: its per-feed loop guards `FetchError` only, so an unclassified raise there forfeits all three feeds.
    - Lowering it to the feed grain needs an `unexpected` flag on `AdmitResult` and changes what `all_feeds_failed` can mean, so it is follow-up work rather than part of this boundary; until then `unexpected_error` is what tells the run skill not to read such a site's rising counter as a plain outage.
  - `_admit_or_absorb` / `_gather_or_absorb` (`cli.py`) are the outer net for what the pipeline cannot absorb itself — `admit_from_feeds` (guarded only per feed, and against `FetchError` only) and a raise outside `gather_forum`'s topic loop.
    - The two calls are guarded separately: an admission that raised must not also forfeit the Rule-B gather.
    - This level costs the site the whole path that raised.
    - `sites[].error` carries no marker of which boundary caught a failure: neither per-site catch adds one, and a per-feed `FetchError` carries none either.
      - Two topic-level messages do name their topic — the unclassified absorber's `topic <id>:` prefix and the dead-topic notice's `retiring dead topic <id>:` — but they mean opposite things for the worklist (the retired topic completed and is in `polls`), so the run skill reads how much a site produced off its `entries` rather than inferring scope from the message.
  - Every boundary re-raises `sqlite3.Error`, the forum counterpart of the article path's `MissingPlaywrightError` carve-out: a store error is scoped to a connection, table, or lock rather than to one site or topic, so absorbing it would report one store bug as N site outages — each with a rising failure counter that escalates healthy forums to `persistent`.
    - It cannot be left to the unguarded `site_health` write to surface, because a breakage scoped to the forum tables leaves that write working.
    - `main` reports one that `seen.is_environment_failure` accepts as `error: …` with exit 1, and lets any other reach a traceback as a store bug of ours (`cli.py`'s `main` docstring).
  - The absorbed exception is flagged `sites[].unexpected_error`, the same typed classification the article path emits.
  - A path the per-site boundary caught still counts the requests it made toward `discourse_fetches`, because the CLI holds that count in one run-wide `FetchTally` that the pipeline increments before each request, rather than in a result the raise would discard.
- **Operational notices never become notes.**
  - The `Feeds/` folder holds only user-facing page notes (`vault.py`); self-heal and per-site errors are reported in the run's summary, not as feed notes.
- **Scrape self-heal.** The `zero_links` signal (`pipeline.py`) means the gather read the index without error and the stored `article_url_pattern` matched nothing on it.
  - That is usually a pattern that no longer fits the live index, but one odd response looks the same, so the run gathers the site once more before healing and heals only where it is still flagged (`kboat-feed-run` step 2).
  - `heal-site` (`cli.py`) re-scrapes under the new pattern and snapshots the matches as seen *before* rewriting `sites.toml` (snapshot-first / config-last, so a fetch failure never leaves a pattern with no snapshot under it).
  - The run heals only where discovery read the page the gather reads and an article cluster can be named in what came back (`kboat-feed-run` step 2), so `cmd_discover`'s plain-HTTP fetch is part of this contract rather than an implementation detail.
  - Giving that command the browser transport would make a `requires_browser` site heal-able and falsify the condition wherever it is stated — in `kboat-feed-run`, in `kboat-add-feed-site`'s browser section, and in README's "Failure and self-heal behavior".
- **A destructive scope is never selected by omission.**
  - `heal-site` rewrites a scrape pattern; `resnapshot-site` re-scrapes under the **stored** one and writes no config, which is the re-baseline a repointed site needs (`kboat-manage-feed-sites`).
  - They are separate spellings rather than one command with an optional argument because both mark every match seen with `kept=NULL` and nothing un-sees a row: which one runs must never turn on an argument the caller left off.
- **Run bounds.** Per-site cap 20 and global cap 80 on entries/candidates judged (`DEFAULT_PER_SITE_CAP` / `DEFAULT_GLOBAL_CAP` in `config.py`).
- **Bounded per-host gather concurrency (article path).** `cmd_new_entries` fetches sites in two phases: the network-only `fetch_site` runs concurrently across hosts in a thread pool bounded at `DEFAULT_GATHER_CONCURRENCY` (16), then the DB-touching `filter_gathered` runs serially on the main thread in registry order.
  - It exists because the gather was a slow sequential sum over ~80 sites (each up to `fetch.DEFAULT_TIMEOUT`), which pushed a run past the foreground timeout and forced backgrounding.
  - Two constraints on *what runs where* are load-bearing:
    - Sites sharing a host (`_gather_host_key`) are grouped into one worker and fetched **in turn**, so no host is ever hit by two concurrent requests (crawler politeness — `sites.toml` has, e.g., six `aws.amazon.com` feeds).
    - `requires_browser` sites are fetched on the main thread because Playwright's sync API is not thread-safe.
  - The concurrency collapses only the network wall-clock — it does not reorder results (round-robin is unchanged) or read the seen-store off the main thread.
  - A fetch failure is absorbed per site, and so is an *unexpected* worker exception: it becomes that site's `error` instead of aborting the drain, so one bad site never discards the entries every other site already fetched.
    - Isolation is per site, not per host group — a group's remaining sites are fetched after one of them raises.
  - The absorbed exception is flagged `sites[].unexpected_error` (carried from `FetchOutcome.unexpected`), a typed classification rather than a prefix on the message — matching `AdmitResult.all_feeds_failed`'s rule below.
    - It asserts only that the failure did not arrive as a `FetchError`/`BrowserFetchError`/`NotAFeedError`, not whose fault it is (a page can feed a parser something it rejects), so the run skill reports the message verbatim rather than narrating an unreachable site.
  - What is *not* absorbed is a failure of the run rather than of a site: `MissingPlaywrightError` (an unusable browser install, which no browser site could survive) re-raises, as does any `BaseException`.
- **Site-health escalation.** Each run is stateless, so it cannot tell a chronic outage from a one-run blip on its own.
  - `site_health.py` persists a per-site consecutive-failure counter, shared by both gather paths (source-kind-agnostic, keyed by `site_id`).
  - `cmd_forum_new` keys it on the admission alone, that call being the site's reachability probe.
    - It increments on the typed `AdmitResult.all_feeds_failed` signal — every discovery feed raised `FetchError`, so the site was **wholly unreachable** this run — never on a heuristic parse of the error string.
    - It also increments when `admit_from_feeds` itself raised, which returns no reachability verdict at all and so must not be allowed to reset the streak.
    - It resets on any run whose admission reached the site, and a dead-topic retirement, a partial feed failure, or a raise inside the Rule-B gather does **not** increment.
      - The last of those is deliberate: the admission already reported the site reachable, so a chronically raising Rule-B gather is surfaced every run through `unexpected_error` instead.
    - A `zero_links` admission resets it too, being a reached site: it is the forum counterpart of the article path's signal (`AdmitResult.zero_links` — `latest.rss` answered, yet listed no topic), typed from what parsed because `all_feeds_failed` keys on the fetch, and the run summary rather than this counter is what surfaces it.
  - `cmd_new_entries` mirrors this for article sites, which fetch a single feed/index: it increments when `gathered.error is not None` and resets otherwise, and a `zero_links` scrape (a pattern that matched nothing, not an outage) does **not** increment — where the run cannot heal it, it is the run summary rather than this counter that surfaces the site.
  - At `DEFAULT_PERSISTENT_FAILURE_RUNS` (3) the emitted `sites[]` entry flags `persistent`, and both run skills escalate: they flag it as actionable in the run summary (which classes of actionable item reach a desktop notification is the unattended routine's own decision — it owns that trigger set, not this repo) and recommend checking for a moved URL first, then `disable-site` if truly gone, noting an `unexpected_error` message verbatim since that failure may not be the site's at all.
  - The CLI never auto-disables — a persistent failure is as often a recoverable migration (the elixirforum subdomain move) as a dead site, so termination stays a human decision.
  - This write is **operational telemetry, outside the never-lost dedupe authority**: it touches no `seen`/`forum_post_seen`/`forum_watch`/`completed_polls` state, so a crash after it costs at most one extra increment on a failure that would recur anyway — never a lost post.
