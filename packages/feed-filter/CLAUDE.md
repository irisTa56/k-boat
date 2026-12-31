# CLAUDE.md

The feed-filter workspace member.
Shared conventions (git workflow, markdown rules) are in the [root CLAUDE.md](../../CLAUDE.md); this file covers what is specific to feed-filter.

## What this repo is

feed-filter is a simplified reimplementation of the archived project `loose-feeds`.
A local scheduler periodically runs `feed-filter run-scheduled`, whose article pass discovers new pages from registered sites, filters them against `prompts/selection.md` using model calls, and writes survivors as `type: feed` notes in the Obsidian vault's `Feeds/` folder.
Its forum pass does the same for registered Discourse forums, writing keeps as the same `Feeds/` notes (post-grain, re-writes the note as new posts cross a like threshold).
Deterministic logic (fetch, parse, discover, canonicalize, seen-store, vault writer) lives in plain Python behind a single `feed-filter` CLI; what is left to the LLM is under Architecture below.

## Environment gotchas

- The run MUST be local. The vault is the local iCloud folder, so a cloud runner cannot be used, and the Mac must be awake at fire time.
- `OBSIDIAN_VAULT_PATH` must be set (by the workspace environment; root CLAUDE.md, "Environment"); kept entries become `Feeds/` notes under it, and an unset vault path fails a write loudly rather than silently dropping it.
- These are **gitignored local state** — personal config, never commit them:
  - `feed-filter.db` (seen-store)
  - `sites.toml` (the personal subscription list)
  - `prompts/selection.md` (the personal keep/drop criteria); only `prompts/selection.example.md` (an English template, overridable via `FEED_FILTER_SELECTION`) is version-controlled
- `EXA_API_KEY` powers the `query-new` query gather.
  - It is a secret: never write it into `sites.toml`, a skill, emitted JSON, or mise's environment.
  - A `query-new` call gets it from a secret manager wrapping that one command.
  - Without it `query-new` reports the missing key per query instead of failing the run.
- The browser ingestion path is an optional extra (`uv sync --extra browser && uv run playwright install chromium`, run from the repository root, since a sync in this member is exact to it and uninstalls the root's groups).
  - The base install and the httpx path import no Playwright.
  - A `requires_browser` site on a machine without it fails fast with the install command, never a silent httpx fallback.

## Commands

Install and the QA gates are workspace-wide: `mise.toml` defines both, and the [root README](../../README.md) has the setup order.
This member's Python gate is `mise run qa:py:feed-filter`; the browser ingestion path is an optional extra (see Environment gotchas).

## Architecture

The full module-by-module map, the CLI ↔ skills JSON contract, and the behavioral invariants live in [ARCHITECTURE.md](ARCHITECTURE.md) — read it before any change spanning more than one module.
The load-bearing rules:

- Deterministic logic is plain Python behind a single `feed-filter <subcommand>` CLI emitting JSON on stdout; that CLI is the **only** contract with the Claude Code skills, which never reach into Python internals.
- The LLM owns only the genuinely fuzzy judgments, among them:
  - picking what to register from discovery's candidates (at registration, and again when a scrape site self-heals);
  - query authoring for `query-new` — ad hoc, no skill drives it yet;
  - keep/drop at run time.
- Three gather kinds share one seen-store and one vault sink:
  - the article gather (`new-entries`, and inside `run-articles`) — registered article sites, polling a known place;
  - the forum gather inside `run-forum` — registered Discourse forums, polling a known place;
  - `query-new` — Exa neural search, registry-free, so it reaches a page on a site nobody registered.
- Synchronous throughout: a sequential CLI batch over a sync `httpx.Client`, with `asyncio` only at the one boundary below.
  - The `new-entries` gather fetches independent hosts concurrently via a bounded thread pool over the sync client (same-host requests stay serialized, the seen-filter stays on the main thread) — threads, not `asyncio`.
  - `run-articles` and `run-forum` judge candidates on a bounded thread pool, writing each disposition on the main thread.
  - The one `asyncio` boundary is the code-driven judge's model call, confined to `kboat.model_call.SdkRunner`, since the Claude Agent SDK's API is async.
- Always dedupe on `canonical_url`, never the raw URL.
- Design bias is **never-lost over never-duplicated**.
  - A judging error writes-then-records anyway.
  - A gather failure records nothing so the next run retries.
- Forum posts use a second, post-grain dedupe authority (`forum_store.py`).
- A forum run advances a topic's poll **last**, after all its posts are dispositioned.
- Site-health escalation (`site_health.py`) is a durable per-site consecutive-failure counter both gather paths write.
  - It is telemetry **outside** the never-lost authority.
  - A `persistent` site is surfaced for a human to investigate — the CLI never auto-disables.
