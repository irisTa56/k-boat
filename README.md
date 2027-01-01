# K-Boat

Dump your content into a knowledge lake, then sail it with AI agents.

K-Boat is a [Claude Code](https://www.anthropic.com/claude-code) skill package: the reading, distillation, and feed-triage procedures are skills an agent executes, so most of the product is prose rather than code.
It reads each source through [NotebookLM](https://notebooklm.google.com/) (renamed [Gemini Notebook](https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/) in July 2026), keeps the reading side in an [Obsidian](https://obsidian.md/) vault, and distills what it learns into a [Basic Memory](https://github.com/basicmachines-co/basic-memory) knowledge graph.
Each piece of content gets its own throwaway notebook for reading and dialogue; a week after you file a source for distillation, K-Boat distills it into concept notes that accrete across sources, makes a quiz in its notebook for you to review it by, and discards the notebook once the quiz is done with (unless you also keep it).
Two kinds are exceptions, each with no notebook.
Books you read on **Kindle** are catalogued by ASIN in `Kindles/` and distilled from the highlights you paste into the note body.
**GitHub repositories** are catalogued in `Repos/` — a tagged, searchable bookmark with GitHub metadata and a judged role/domain/summary, never distilled.

This repository is a uv workspace.
K-Boat's deterministic mechanical core is the [`kboat`](packages/kboat/) package; an upstream triage stage, [**feed-filter**](packages/feed-filter/), funnels new pages into the same vault — from registered feeds and forums, and from natural-language queries answered by neural search.

## Setup

- Dependencies are managed with [mise](https://mise.jdx.dev/) and [uv](https://docs.astral.sh/uv/). Run `mise install`; it installs the tools and a postinstall hook syncs the workspace venv. Read its output: a failed hook step is only a warning, and `mise install` still exits 0, so the first symptom otherwise is `command not found` at the next step here.
- The NotebookLM CLI comes from [`notebooklm-py`](https://github.com/teng-lin/notebooklm-py), a dependency of the `kboat` package, so `uv sync` installs it with the rest. Authenticate once with `mise run nblm:login`, which also installs Chromium on first run.
- To call the project CLIs in a shell, first run `eval "$(mise env)"` (it loads the project environment and puts the workspace venv and the mise tools on `PATH`), then invoke them bare — `notebooklm`, `kboat-lifecycle`, `kboat-repos`.
- Set `OBSIDIAN_VAULT_PATH` and `KBOAT_KNOWLEDGE_PATH` in the `[env]` table of a `mise.local.toml` at the repo root (gitignored). The values in `mise.toml` are only defaults and are overridden by it.
  - `KBOAT_QUESTIONS_FILE`, optional, names the file holding your open questions, as a path relative to the vault, where it is not `Boards/Questions.md` ([Layout](#layout)).
  - `KBOAT_NOTES_DIRS`, optional, names the folders of your own notes the daily pick reads, as paths relative to the vault separated by `:`, where they are not `Notes/` alone ([Layout](#layout)).
  - `KBOAT_NOTES_SKIP_PROPERTIES`, optional, names frontmatter properties, separated by `:`; the daily pick does not read a note where one of them is true, such as a `done` checkbox.
  - `KBOAT_LATEST_REVIEW_NAME`, optional, names the file of the day's own review, without its `.md`, where it is not to be the date ([Layout](#layout)).
  - `KBOAT_WRITING_GUIDES`, optional, names your own guides to writing, as paths separated by `:`, for the model that writes the concept notes and reviews to follow ([`kboat-distill`](skills/kboat-distill/SKILL.md#writing-guides)).
- Distilled knowledge is a Basic Memory project. Create it once, rooted at `KBOAT_KNOWLEDGE_PATH`, named `k-boat-knowledge`.
- Claude Code gets Python diagnostics and navigation from the Astral plugin, which `.claude/settings.json` enables for this repo. Once you trust the folder, Claude Code registers the plugin's marketplace; if it then reports the plugin as not installed, run the `claude plugin install` command it shows.

## Layout

The Obsidian vault (`OBSIDIAN_VAULT_PATH`) holds the reading side:

- `Queue/` — the ingest inbox: one `Queue/*.md` capture per URL (a `[title](url)` link), filled by the capture bookmarklet and drained by `kboat-ingest`.
  - `Queue/Failed/` — the captures that could not be ingested; move one back into `Queue/` to have it tried again.
- `Sources/` — one note per source (a web page or a PDF), tracking its 1:1 notebook and reading state.
  - `Sources/QuizErrors/` — one note per question of a quiz that may be wrong, linked from the day's review until you mark it `done`, and deleted with the quiz.
- `Kindles/` — one note per Kindle book, named by ASIN; no notebook, with reading highlights in the body.
- `Repos/` — one note per GitHub repository, named by a URL hash; no notebook, a metadata catalogue entry.
- `PDFs/` — the downloaded file for each PDF source, read in Obsidian and uploaded to its notebook.
- `Infographics/` — the infographic of each distilled source that has one, shown in its review.
- `Reviews/` — one note per date, never two, and the one to open each day.
  - It holds the quizzes that are due, the Feeds, Sources and Kindle Bases embedded to read from, the report of the day's `kboat-routine` run, and a section for each reading distilled that day.
  - What else waits for you carries a checkbox, and from the next day on the daily run sets the note's `done` flag once none is left waiting.
    - A merge candidate has two, and is answered by ticking exactly one of them.
  - With `KBOAT_LATEST_REVIEW_NAME` set, the day's own is `Reviews/<that name>.md`, which the daily run makes, and takes its date for a name at the first write of a later day ([how, and what stops it](skills/kboat-notes/references/review-note.md#a-fixed-name-for-the-days-note)).
  - The folder itself is the list of them: a file-list plugin that hides notes by a property can leave out those with `done: true`, and without one the finished reviews stay listed.
- `Feeds/` — one note per item the upstream feed-filter kept from your registered feeds, forums, and saved queries.
- `Notes/`, or the folders `KBOAT_NOTES_DIRS` names — your own notes, date-named daily notes and topic notes alike, which K-Boat only reads.
  - Only the notes directly in each folder are read, so a subfolder is left out unless it is named too.
  - A folder you name that is not there is reported, and the pick is made without it.
  - The daily pick reads the ones modified in the last two weeks as an ambient interest signal, whatever their names, and sets aside errands and other notes that show no interest.
  - It ranks without them when there are none, so the notes themselves are optional.
- `Boards/Questions.md`, or the file `KBOAT_QUESTIONS_FILE` names — the open-questions backlog, a hand-maintained bullet list whose order is its priority; the daily pick reads it to infer what you are chewing on.
  - Keep it out of the folders of your own notes above, where the pick would read it as a recent note too; the other notes in the folder you keep it in are yours alone, and K-Boat reads none of them.
- `Bases/` — the standalone Bases, one `.base` file each:
  - `Sources.base`:
    - a Today view of the day's picks, the web pages ingested since they were made, and what you are mid-read, shown by default;
    - to-read views — all-unread, plus web and PDF subsets;
    - a Shelf view of the read-later sources;
    - a Holding view of every filed source and its lifecycle state;
    - an Ambiguous view of contradictory dispositions;
    - a DLQ view of unfetched sources.
  - `Kindles.base` — over the Kindle books: a Reading-list view (books not yet finished, shown by default), an All catalogue, and a To-distill view.
  - `Repos.base` — over the GitHub repos: an All catalogue and an Active view.
  - `Feeds.base` — over the feed-filter items, with the triage views that member's own docs describe.

Every folder above but `Bases/`, `Infographics/`, `Sources/QuizErrors/` and those of your own notes, and the open-questions file, must exist before a scheduled run: `kboat-doctor` checks them first and stops the run if one is absent, since a folder that has gone missing is indistinguishable from a vault that has not finished syncing.
Create them once, when you set the vault up; `Infographics/` and `Sources/QuizErrors/` are made with the first file each takes.
Your own notes and the Bases are outside that check — the notes are optional, and a Base is Obsidian's own view, which no phase reads.

The vault lock, which keeps two runs from overwriting each other, is not in the vault: it is a file under `~/.k-boat/locks/` (or `$KBOAT_LOCK_DIR`), created on the first run that writes.
**Do not delete it**: removing it while a run is in flight lets the next one lock a different file and write at the same time.
Nothing ever needs it cleared — a crashed run does not leave it held, because the kernel releases the lock when the process goes.

The knowledge root (`KBOAT_KNOWLEDGE_PATH`) holds the distilled concept notes as a Basic Memory knowledge graph, separate from the vault and (for K-Boat) under Git.

## How it works

The detailed conventions and procedures live in skills, so they are documented once and reused by every entry point.

- [`kboat-vault-conventions`](skills/kboat-vault-conventions/SKILL.md) — the shared vault mechanics every writer follows, which both K-Boat and the feed-filter member defer to:
  - URL-hash naming
  - the `kboat.schema` / `kboat-validate` contract
  - the `kboat.write.upsert` write contract
  - durability and the vault lock
  - Base-authoring discipline
- [`kboat-notes`](skills/kboat-notes/SKILL.md) — K-Boat's note types and their lifecycle, deferring to `kboat-vault-conventions` for the shared mechanics. It covers:
  - source-, Kindle-, and repo-note frontmatter
  - the lifecycle state machines
  - the Sources, Kindle, and Repos Bases
  - where concept notes live
  - what a concept note's `## Observations` looks like once more than one reading has fed it
- [`kboat-ingest`](skills/kboat-ingest/SKILL.md) — queue ingestion: draining the vault's `Queue/` folder (one `Queue/*.md` capture per URL, filled by the capture bookmarklet that `kboat-bookmarklet` prints) into source notes, each with its own 1:1 notebook; a GitHub repository's own URL becomes a `Repos/` note instead, as `kboat-repos add` makes one, while a link deeper into a repository (an issue, a release, a file) stays a source.
- [`kboat-kindle`](skills/kboat-kindle/SKILL.md) — add a Kindle book from its `read.amazon` URL: it reads the metadata off the Amazon page through a real browser — the desktop app's built-in one, or your own Chrome — and writes the `Kindles/<ASIN>.md` note.
- [`kboat-repos`](skills/kboat-repos/SKILL.md) — catalogue a GitHub repository (and refresh the catalogue): `kboat-repos add` fetches its metadata via `gh`, has a model judge role/domain/summary, and writes the `Repos/<slug>.md` note.
- [`kboat-distill`](skills/kboat-distill/SKILL.md) — the post-reading pass: advancing lifecycle state, distilling ripe sources, and distilling ripe Kindle books from their highlights, into the knowledge graph. It also holds the accretion policy every writer of concept notes follows, and defers to kboat-notes for their format.
- [`kboat-recall`](skills/kboat-recall/SKILL.md) — search your "read later" shelf by a question, over each source's saved `summary`/`topics`; also makes the **daily pick** by hand, as `kboat-routine` does unattended, surfacing up to two web reads matched to your open-questions backlog and your recently modified notes, or time-sensitive to act on early (a security advisory, a release, a best-practice) regardless of theme.
- [`kboat-notebook-health`](skills/kboat-notebook-health/SKILL.md) — check that the sources you have opened still have their content. NotebookLM occasionally drops a source weeks after a clean ingest, leaving a notebook that looks fine and answers nothing; this finds such a notebook, and `kboat-rescue` adds the source back into it, so the dialogue you saved there and everything else it carries stay where they are.
- [`kboat-rescue`](skills/kboat-rescue/SKILL.md) — clear a source out of the DLQ (a bot-protected PDF or a walled web page): finish it by pulling it through your real browser, or give it up where the page has died or you would rather not chase it. It also adds a source back into a notebook NotebookLM dropped it from.
- [`kboat-curate`](skills/kboat-curate/SKILL.md) — tidy the knowledge base on demand: curate the concept graph (orphans, duplicates, naming, relations) and check the concept-note tags for drift and gaps, against the KB's tag vocabulary.
- [`kboat-record-dialogue`](skills/kboat-record-dialogue/SKILL.md) — record in the knowledge base an `ask-kboat` answer you decided to keep: it checks and places each claim as `#dialogue` under a provenance line saying no source was read, and writes only what you confirm.

The mechanical cores live in one tested Python package, [`kboat`](packages/kboat/src/kboat/), rather than in prose, so the routine is cheaper and the logic is unit-tested.
It exposes fifteen tools over a shared frontmatter core, a code-authoritative schema (`kboat.schema`), and a schema-driven writer (`kboat.write`):

- `kboat-lifecycle` — the cooldown clock and the work sets of the distillation, without the distilling.
- `kboat-repos` — the repo catalogue: adding one repository from its `gh` metadata and a model's classification, and the full-catalogue refresh, which adopts repo renames automatically.
- `kboat-pick` — the daily pick (`run`): a model infers the interests, shortlists and chooses, and the command records each body read and sets the `picked` flag.
- `kboat-validate` — checks every vault note against the schema; `--stats` adds the backlog-health counts.
- `kboat-doctor` — checks the vault's environment preconditions (synced environments, root, writability, folders, the questions file, directory readability) before a run, and warns about files not stored locally.
- `kboat-note` — schema-driven create-or-update of a note from a JSON record.
- `kboat-bookmarklet` — prints the queue-capture bookmarklet to paste into a browser.
- `kboat-queue` — lists the `Queue/` captures as `{url, title}`, and deletes one.
- `kboat-ingest` — ingests the queue's captures, unattended (`run-scheduled`) or by hand (`queue`), or one URL, a web page or a PDF, each into its note and its own notebook, asking a model only for what takes judgement:
  - the title
  - whether the text is the article or reads at all
  - the summary and topics
- `kboat-distill` — the whole distillation phase (`run`), or one ripe source or Kindle book, into the knowledge base: a model draws the claims and places them, and the command checks each answer, writes the notes and the review, and discards the notebook unless a quiz still holds it.
  - `merges` and `merged` list the merges of concept notes chosen in the reviews, and say there that one was made, for the curate pass.
- `kboat-studio` — has NotebookLM make a quiz and an infographic for each source marked `distill`, has a model look for errors in the quizzes, says which are due, and discards the notebook once a quiz is done with.
- `kboat-concept` — classifies a concept note's `## Observations` into the shape a writer through Basic Memory branches on before adding a reading group.
- `kboat-knowledge` — audits the knowledge base's concept notes for the curate pass: titles a wikilink cannot reach, and the facet-tag census.
- `kboat-routine` — the daily run: every phase one after another, the day's report, and at most one line to notify.
- `kboat-notebooks` — checks that source notebooks still hold their originals, adds a lost one back where asked to, and reads the vault's stored notebook ids against a saved NotebookLM listing.

The package's quality gate (ruff, `ty`, pytest, plus a per-file coverage floor) runs in pre-commit; invoke it with `mise run qa:py`, and autofix with `mise run fmt:py`.

Two commands are for a local scheduler to start: `kboat-ingest run-scheduled` every few minutes, and `kboat-routine` once a day.

`kboat-ingest run-scheduled` ingests what waits in `Queue/`, and ends at once where nothing does.
A web page it ingested shows in the Today view of the Sources Base until the next daily pick.
Each capture is tried once: it prints one fixed line for the scheduler to notify where one is not ready to read or came with a warning, and one that could not be ingested is moved to `Queue/Failed/`.
Where it cannot take up the queue at all, as with a login that no longer works, it exits 1 and leaves the captures for its next start.

`kboat-routine` is the rest of the pipeline.
It runs `kboat-doctor` as a precondition and refreshes the NotebookLM login, then runs these in order:

1. the repo refresh
2. the quizzes
3. the distillation
4. the daily pick
5. the check of the notebooks
6. `kboat-validate --stats`

Its report goes into the day's `Reviews/` note, naming for each failure the skill that says what to do and the command that takes it again, and it prints one fixed line for the scheduler to notify where something needs you.
A login that cannot be refreshed stops the run before any phase, and so does a failed precondition: a vault that is absent, unwritable, unreadable, or only half-synced would make every later report a report about a vault that was not there.

A source ingest cannot fetch — a PDF behind a CAPTCHA wall, or a member-only web page, say — is not lost: it lands in a **DLQ** (a `blocked` note, shown in a DLQ view of the Base) instead of silently failing.
Run `kboat-rescue` on it when convenient; it pulls the page through a real browser (you may be asked to solve a CAPTCHA or sign in) and finishes the ingest, keeping the original URL.
Where there is nothing to rescue — the URL has died, or you would rather not chase it — the same skill gives it up instead, so nothing sits in the DLQ with no way out.

One progress checkbox plus three dispositions drive a source.
`reading` is just reading progress.
Checking any disposition takes the source off the to-read inbox at once:

- `distill` — review it by a quiz, three times over about a month, and distil it into the knowledge graph (a week later); the notebook goes once both are done, or you drop the quiz.
- `keep` — hold it on the searchable "read later" shelf, keeping its notebook for re-reading. Combine with `distill` to distil *and* keep the notebook.
- `dismiss` — throw it away: discard the notebook and drop it from recall.

The 7-day clock starts when the routine first sees a disposition (and resets if you uncheck them all).
`dismiss` together with `keep` or `distill` contradicts, so the routine leaves it untouched for you to fix.

Kindle books are simpler.
Add one with `kboat-kindle` (paste the `read.amazon.co.jp/?asin=...` URL); it has no notebook, so no cooldown and no `keep`/`dismiss` — `reading` marks it started, `finished` marks it read (which drops it off the reading-list view), and `distill` opts it in.
Paste your highlights into the note body by hand, check `distill`, and the next distill pass folds them into the knowledge graph with the book's ASIN as provenance.

GitHub repos are simpler still — a catalogue, never distilled.
Drop a `github.com/<owner>/<repo>` link into the `Queue/` folder (or hand one to `kboat-repos` directly); ingest fetches its metadata, a model tags it with a `role`, a `domain` (from a small controlled vocabulary), and a short `summary`, and it lands in `Repos/`, browsable and searchable in `Repos.base`.
The daily routine's `kboat-repos refresh` keeps each repo's stars, last-commit, and `status` current while leaving your tags and the `## Notes` body untouched.
