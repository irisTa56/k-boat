# Threat model: K-Boat

<!-- threat-model-format: 1 -->

## System

A personal reading pipeline on one user's macOS machine: Claude Code skills (`skills/`, prose an agent executes) plus two Python packages.
`kboat` is the deterministic core the skills call (vault note writing, queue reading, one web page's ingest, notebook bookkeeping, `gh`-backed repo cataloguing).
`feed-filter` gathers entries from registered feeds, scraped indexes and Discourse forums, has a Claude Agent SDK judge decide each one (Haiku, or Sonnet for whether a forum topic is of interest, with `WebFetch` except where it judges a post for the likes it drew), and writes keeps as notes into the same Obsidian vault.
It runs unattended three times over: `feed-filter run-scheduled` under a local daemon, the daily `kboat-routine`, and `kboat-ingest run-scheduled` every few minutes, the last two running the `kboat` commands with no agent and no shell (assumed: a local scheduler outside this repository starts them).
Nothing is exposed to the network; single-user, no server of its own.
Not shipped: `packages/*/tests/`, `scripts/` (developer and CI tooling), `.github/`, `mise.toml` tasks other than the ones the skills name.

## Principals

- P1 Remote web publisher.
  - Who:
    - every registered feed, scraped site and Discourse forum
    - the hosts their redirects reach
    - the pages their entries link to
    - any page a judge or a skill session fetches
  - Controls: status, headers, redirects, the body (XML, HTML, JSON), entry titles, summaries and links.
  - Trusted for: nothing.
- P2 A captured page: any page the user clicks the capture bookmarklet on. Controls: the `title` and `url` that land in a `Queue/*.md` note, and the content NotebookLM reads from that URL. Trusted for: nothing.
- P3 A GitHub repository owner: a catalogued repo's README, description and topics, returned through `gh`. Trusted for: nothing.
- P4 Third-party model services: Google NotebookLM (summaries, topics, answers drawn from P1/P2 content) and Exa search results. Controls: the text they return. Trusted for: availability, not content (assumed).
- P5 Agents acting for the user. They read P1 to P4 content and can be steered by it.
  - Who:
    - interactive Claude Code sessions executing `skills/`
    - the feed-filter judges
    - the model calls the `kboat` commands make
  - Trusted for: nothing beyond the commands and writes the skill step names (assumed).
- P6 The user. Trusted. Controls:
  - `sites.toml`, `prompts/selection.md`, `mise.local.toml` and the writing guides it names
  - hand edits in the vault and the knowledge base
  - menu choices in sessions
- P7 Maintainers and the CI of this repository: GitHub Actions and Dependabot. Trusted.

## Assets

- A1 Secrets on the device. The owner loses when any of these reaches a party outside the device:
  - the NotebookLM Google session cookies (`storage_state.json`, assumed under `~/.notebooklm/`)
  - the `gh` token
  - the Claude Code credentials
  - keychain-held keys that fnox supplies (`EXA_API_KEY`)
  - the vault's notes
  - the knowledge base
  - any other file the user can read
- A2 The machine. The owner loses when code runs that the project did not ship, or when files or account state are changed or destroyed without the user asking. The machine is:
  - the user's files (the iCloud vault, the Git-managed knowledge base, the home directory)
  - the processes an agent or CLI can start
  - the GitHub and Google accounts the stored credentials act as

## Wanted

Stated by the owners: find what leaks a secret off the device or damages the machine, in that order.

- W1 A secret leaves the device. Where: S1, S2, S4, S5, S6. Why: A1. A credential, note text, or a local file reaches a remote party, because P1 to P4 text steered it, through anything K-Boat sends or makes an agent send:
  - a judge's `WebFetch` URL
  - a request feed-filter makes
  - a NotebookLM source or chat it creates
  - a `gh` call
  - a command a skill session runs
- W2 Code runs or the machine is changed. Where: S3, S4, S5, S6, S7. Why: A2.
  - P1 to P4 text makes an agent or a CLI do one of these:
    - run a command
    - write or delete a file outside the note or queue file the step names
    - pass an option-shaped argument to `gh` or `notebooklm`
    - act on a GitHub or Google account beyond the step
  - An outside pull request gains write access through CI.

## Not wanted

- N2 A defect in code that does not ship: tests, `scripts/`, and development tooling. Reason: does not ship. Source: the owners (this file's first review).
- N3 An input that only slows, stalls, or crashes a gather, a judge, a write or a run, or grows a store, with no leak and no damage. Reason: outside what the owners want found. Source: the owners (this file's first review).

## Validation

- V1 A finding names:
  - the principal (P1 to P4) that controls the input
  - the exact input (a feed entry, a page title or URL, a README, a NotebookLM answer)
  - the path from where it enters to the sink, with file and symbol
- V2 Where the path runs through an agent (P5), the finding names the skill file and step that hands the text to the agent and the tool or command the agent would use at the sink.
  - A path that needs the agent to ignore an explicit instruction of that step is a lead, not a finding.
- V3 A finding in a package is checked with that member's tests: `mise run qa:py:kboat` or `mise run qa:py:feed-filter`.

## Surfaces

### S1 Feed gather

- paths: `packages/feed-filter/src/feed_filter/fetch.py`, `packages/feed-filter/src/feed_filter/feeds.py`, `packages/feed-filter/src/feed_filter/scrape.py`, `packages/feed-filter/src/feed_filter/discover.py`, `packages/feed-filter/src/feed_filter/browser.py`, `packages/feed-filter/src/feed_filter/discourse.py`, `packages/feed-filter/src/feed_filter/forum_pipeline.py`, `packages/feed-filter/src/feed_filter/pipeline.py`, `packages/feed-filter/src/feed_filter/exa.py`, `packages/feed-filter/src/feed_filter/sites.py`, `packages/feed-filter/src/feed_filter/config.py`
- reached by: P1, P4, P6 (the registered URLs)
- input: response status, headers, redirects and bodies of registered sites; Exa results
- invariants:
  - I1 TLS verification stays on, through the OS trust store. Enforced: `packages/feed-filter/src/feed_filter/fetch.py` `build_client`.
  - I2 A browser-rendered body is capped before it is parsed. Enforced: `packages/feed-filter/src/feed_filter/browser.py` `_MAX_BROWSER_BODY_BYTES`.
  - I3 The article and forum gathers start only from the URLs `sites.toml` registers, a trusted user file; `query-new` instead takes its entries from Exa, so they can name any site. Enforced: `packages/feed-filter/src/feed_filter/sites.py` `load_sites`.
    - No host check applies after that first URL, so each of these can reach any host:
      - redirects
      - page-declared feed links
      - browser subresources
      - the pages a judge fetches
- sinks: `httpx.Client` requests, Playwright `page.goto`, feed and HTML parsers

### S2 Feed judge

- paths: `packages/kboat/src/kboat/model_call.py`, `packages/feed-filter/src/feed_filter/judge.py`, `packages/feed-filter/src/feed_filter/judged_run.py`, `packages/feed-filter/src/feed_filter/article_run.py`, `packages/feed-filter/src/feed_filter/forum_run.py`, `packages/kboat/src/kboat/json_text.py`, `packages/feed-filter/src/feed_filter/replay.py`, `packages/feed-filter/src/feed_filter/forum_replay.py`, `packages/feed-filter/src/feed_filter/scheduled.py`, `packages/feed-filter/src/feed_filter/cli.py`
- reached by: P1, P5
- input: entry titles, summaries, links and full bodies placed in the judge's prompt or served by its body tool; the pages the judge fetches
- invariants:
  - I4 A judge gets only `WebFetch` and the in-process body tool: no setting source, no MCP server from configuration, no shell or write tool. Enforced: `packages/kboat/src/kboat/model_call.py` `SdkRunner._run` (`tools`, `allowed_tools`, `strict_mcp_config`, `setting_sources=[]`).
  - I5 A judge runs in a temporary directory outside any repository. Enforced: `packages/feed-filter/src/feed_filter/cli.py` `JUDGE_CWD`.
  - I6 A judge's answer is read through a JSON schema. Enforced: `packages/feed-filter/src/feed_filter/judge.py` `VERDICT_SCHEMA`.
  - I7 A scheduled run's notification is fixed text, plus, for an anomaly at a site, the site's id in `sites.toml`, the name of a report flag and a count; nothing a site supplies reaches it. Enforced: `packages/feed-filter/src/feed_filter/scheduled.py` `after_passes`.
- sinks: the Agent SDK `query` and the judge's `WebFetch`

### S3 Vault and knowledge writes

- paths: `packages/kboat/src/kboat/routine/**`, `packages/kboat/src/kboat/write.py`, `packages/kboat/src/kboat/naming.py`, `packages/kboat/src/kboat/canonical.py`, `packages/kboat/src/kboat/frontmatter.py`, `packages/kboat/src/kboat/schema.py`, `packages/kboat/src/kboat/io_utils.py`, `packages/kboat/src/kboat/lock.py`, `packages/kboat/src/kboat/lifecycle/**`, `packages/kboat/src/kboat/note/**`, `packages/kboat/src/kboat/notebooks/**`, `packages/kboat/src/kboat/concept/**`, `packages/kboat/src/kboat/knowledge/**`, `packages/kboat/src/kboat/validate/**`, `packages/kboat/src/kboat/pick/**`, `packages/kboat/src/kboat/distill/**`, `packages/kboat/src/kboat/studio/**`, `packages/feed-filter/src/feed_filter/vault.py`, `packages/feed-filter/src/feed_filter/seen.py`, `packages/feed-filter/src/feed_filter/forum_store.py`, `packages/feed-filter/src/feed_filter/site_health.py`, `packages/feed-filter/src/feed_filter/told_store.py`
- reached by: P1, P2, P3, P4 (field values), P5 (the records it passes)
- input:
  - titles, URLs, summaries and topics written into frontmatter and note bodies
  - the claims and titles a model draws from a source's text and its dialogues
  - a quiz, the record of its answers and an infographic NotebookLM returns, and what a model says is wrong in it
- invariants:
  - I8 A note's slug is one path component: no separator, no leading dot, no unprintable character. Enforced: `packages/kboat/src/kboat/write.py` `filename_slug`.
  - I9 A web note's slug is the hash of its canonical URL, and a record whose slug disagrees with its `url` is refused. Enforced: `packages/kboat/src/kboat/naming.py` `note_slug`, `packages/kboat/src/kboat/write.py` `_slug_mismatch`.
  - I10 Every mutating write holds the vault lock. Enforced: `packages/kboat/src/kboat/lock.py` `vault_lock`.
  - I26 What a distillation writes is a closed set. Enforced: `packages/kboat/src/kboat/concept/store.py` `create`, `packages/kboat/src/kboat/lifecycle/advance.py` `advance`, `packages/kboat/src/kboat/distill/run.py` `_carry_out`, `packages/kboat/src/kboat/distill/review.py` `opened`. The set:
    - the concept notes under `KBOAT_KNOWLEDGE_PATH`, a new one named by a checked title
    - the tag vocabulary there
    - the day's review, and the names in `Reviews/`: where `KBOAT_LATEST_REVIEW_NAME` is set, an earlier review at that name is renamed to its own `date`, and the day's own is renamed to that name
    - the notes of the sources and books it takes
    - the infographic of a source at `Infographics/<slug>.png`
    - the `filed_date` of any source, by its dispositions
  - I27 A distillation and the Studio phase delete only the notebook a source note names, and only for a closed set of sources. Enforced: `packages/kboat/src/kboat/distill/run.py` `_retire`, `discard_dismissed`, `discard_reviewed`, `packages/kboat/src/kboat/studio/phase.py` `_one`. The set:
    - one just stamped `distilled_in` with no quiz
    - a distilled one whose quiz is finished or dropped
    - one dismissed past its cooldown
  - I30 Of the vault's files the same two delete only a source's notes on its quiz, `Sources/QuizErrors/<slug>-<n>.md`: with its notebook, before its quiz is made again, where another check replaces them, and where the vault refused part of what a check found. A distillation also replaces a file at the date an earlier review is renamed to, only where that file is empty or holds blanks alone. Enforced: `packages/kboat/src/kboat/studio/errors.py` `clear_errors`, `packages/kboat/src/kboat/distill/review.py` `_at_fixed_name`.
  - I28 The daily run's notification is one of two fixed strings; no text of a page, a repository, NotebookLM or a model reaches it. Enforced: `packages/kboat/src/kboat/routine/verdict.py` `line`, `packages/kboat/src/kboat/routine/run.py` `run`, `packages/kboat/src/kboat/routine/__main__.py` `main`.
  - I29 A text a distillation's model writes for a concept note, the tag vocabulary or a review section is refused where, read on its own as CommonMark, it holds `![` outside a code span, whatever the address, since Obsidian requests an image's address as the note opens. This stops the plain notation, not text crafted so that the check reads a code span where the note does not, nor a link the reader has to click. Enforced: `packages/kboat/src/kboat/concept/note.py` `check_shown`.
- sinks:
  - file writes and deletes under the vault and the knowledge base
  - the requests Obsidian makes for a note's images as it opens
  - notebook deletion through `kboat.nblm`
  - the model calls of `kboat-distill` and `kboat-studio` and their logs under `~/.k-boat/logs/`
  - the line `kboat-routine` prints for the scheduler to notify

### S4 Capture queue and ingest

- paths: `packages/kboat/src/kboat/nblm.py`, `packages/kboat/src/kboat/judgement.py`, `packages/kboat/src/kboat/run_report.py`, `packages/kboat/src/kboat/ingest/**`, `packages/kboat/src/kboat/notebooks/**`, `packages/kboat/src/kboat/bookmarklet/**`, `packages/kboat/src/kboat/queue/**`, `skills/kboat-ingest/**`, `skills/kboat-rescue/**`, `skills/kboat-kindle/**`, `skills/kboat-notebook-health/**`
- reached by: P2, P3 (a queued repository, catalogued through S5), P4, P5
- input:
  - the capture's title and URL
  - the page or PDF `kboat-ingest` fetches from that URL
  - NotebookLM's summaries and answers
  - pages the rescue browser opens
- invariants:
  - I11 The bookmarklet reads the page title and URL at click time and never interpolates them into the generated script. Enforced: `packages/kboat/src/kboat/bookmarklet/__main__.py` `build_bookmarklet`.
  - I12 An ingest session treats a capture's `url` and `title` as untrusted text and leaves URL validation beyond I20 to the writers. Enforced: `skills/kboat-ingest/SKILL.md`.
  - I20 The queue's code reads, deletes and moves only files named `kboat-queue-<digits>.md`, a move going to `Queue/Failed/` alone, and returns no URL for a capture whose link holds a character a shell acts on inside quotes. Enforced: `packages/kboat/src/kboat/queue/parse.py` `is_capture_name`, `parse_capture`.
  - I13 A session that runs a notebook check or restore treats every text its report holds, whatever the field, as data to relay, never an instruction. Enforced: `skills/kboat-notebook-health/SKILL.md`, `skills/kboat-notes/references/procedures.md` "How a check or a restore ends".
  - I21 A URL K-Boat's code adds to NotebookLM passes the check the `notebooklm` CLI makes: `http(s)` only, and no localhost spelling or private, loopback, link-local or unspecified IP literal; no name is resolved. Enforced: `packages/kboat/src/kboat/nblm.py` `refuse_internal`.
  - I22 The page `kboat-ingest` fetches from this machine passes I21's check before the first request and before each redirect's. Enforced: `packages/kboat/src/kboat/ingest/page.py` `build_client`.
  - I23 A model call of the `kboat` package gets no tool, so text from a page, a PDF, a GitHub repository or NotebookLM can sway only its answer, which is read through a JSON schema. Enforced: `packages/kboat/src/kboat/judgement.py` `Calls.ask`, `packages/kboat/src/kboat/model_call.py` `SdkRunner.converse`.
  - I31 The scheduled ingest's notification is one fixed string; no text of a page, a capture, NotebookLM or a model reaches it. Enforced: `packages/kboat/src/kboat/ingest/scheduled.py` `run`, `packages/kboat/src/kboat/ingest/__main__.py` `_scheduled`.
  - I25 A notebook restore deletes only a source it added itself, and never a saved dialogue or a notebook. Enforced: `packages/kboat/src/kboat/notebooks/restore.py` `_Run.undo`, `_Run._is_ours`.
  - I24 The files an ingest writes or deletes are a closed set. Enforced: `packages/kboat/src/kboat/ingest/run.py` `_save`, `packages/kboat/src/kboat/ingest/drain.py`. The set:
    - a PDF's, named by the slug of its URL (I8), written only where nothing holds the name
    - its source note or a repository's note
    - the capture that named it, deleted or moved to `Queue/Failed/`
- sinks:
  - the `notebooklm` CLI and `kboat.nblm` (notebook and source creation, file upload, chat)
  - the page request
  - the `gh` calls
  - the PDF parser
  - the model calls of `kboat-ingest` and `kboat-notebooks`, and their logs under `~/.k-boat/logs/`
  - queue file deletion and move
  - the line `kboat-ingest run-scheduled` prints for the scheduler to notify
  - the agent's shell

### S5 GitHub repo catalogue

- paths: `packages/kboat/src/kboat/repos/**`, `skills/kboat-repos/**`
- reached by: P2 (the queued URL), P3
- input: the `owner/repo` parsed from a queued URL; `gh`'s JSON, README text and stderr
- invariants:
  - I14 `gh` is started with an argument list, never through a shell. Enforced: `packages/kboat/src/kboat/repos/gather.py` `gh_repo_view`, `gh_repo_exists`, `gh_readme`.
  - I15 `owner/repo` comes only from a URL that matches the repository pattern, with reserved owners refused. Enforced: `packages/kboat/src/kboat/repos/identity.py` `parse_repo`.
  - I16 A session that runs `kboat-repos` treats every text its report took from GitHub or from `gh`, the error text among them, as data to relay, never an instruction. Enforced: `skills/kboat-repos/SKILL.md`, `skills/kboat-repos/references/refresh-report.md`.
- sinks: `subprocess.run` of `gh`, repo note writes, the model call that classifies a repository and its log under `~/.k-boat/logs/`

### S6 Other agent-executed skills

- paths: `skills/kboat-distill/**`, `skills/kboat-recall/**`, `skills/kboat-curate/**`, `skills/kboat-record-dialogue/**`, `skills/kboat-feed-run/**`, `skills/kboat-forum-run/**`, `skills/kboat-add-feed-site/**`, `skills/kboat-manage-feed-sites/**`, `skills/kboat-notes/**`, `skills/kboat-feed-notes/**`, `skills/kboat-vault-conventions/**`
- reached by: P1, P4, P5
- input: note text written from P1 to P4 content, NotebookLM extractions, feed run reports, scrape patterns a session derives from a page
- invariants:
  - I17 A skill that writes concept notes by hand writes them only through the Basic Memory project `k-boat-knowledge`, and only as the user confirms. Enforced: `skills/kboat-record-dialogue/SKILL.md`, `skills/kboat-curate/SKILL.md` (assumed).
- sinks: the agent's shell and file tools, `feed-filter` and `kboat-*` CLIs, Basic Memory writes, `sites.toml` edits

### S7 Environment, hooks and CI

- paths: `.claude/settings.json`, `scripts/**`, `mise.toml`, `packages/kboat/src/kboat/doctor/**`, `.github/workflows/*.yml`, `.github/dependabot.yml`, `pyproject.toml`, `packages/*/pyproject.toml`, `uv.lock`
- reached by: P6, P7, authors of pull requests
- input: session start hook input, pull request code and metadata, dependency updates
- invariants:
  - I18 Workflows default to `contents: read` and pin actions by commit SHA. Enforced: `.github/workflows/ci.yml` `permissions`.
  - I19 Auto-merge runs only for pull requests opened by `dependabot[bot]` from a `dependabot-automerge/` branch. Enforced: `.github/workflows/dependabot-auto-merge.yml` `if`.
- sinks: `GITHUB_TOKEN` with write scopes, `gh pr merge`, the session environment file

## Global invariants

- G1 No secret is stored in the repository or in mise's environment; a command that needs one gets it from fnox wrapping that command. Enforced: `CLAUDE.md` (Environment), `.github/workflows/ci.yml` (gitleaks, trufflehog).
- G2 A skill writes a value K-Boat did not compose into a shell command as one single-quoted word, with each `'` escaped. Enforced: `CLAUDE.md` (Environment).
- G3 A subagent handed text K-Boat did not write is told in its task that the text is data, to run only the commands the task names, and to return only the fields it asks for. Enforced: `skills/kboat-notes/SKILL.md` (Environment).
