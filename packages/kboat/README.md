# kboat — K-Boat's deterministic mechanical core

The tested Python that the [K-Boat](../../README.md) skills call, so the model neither re-derives the mechanical logic nor pays tokens for it.
Its **spec** is split by ownership: the shared vault contract (naming, the schema/validate/write contract, durability and the vault lock, Base discipline) is the `kboat-vault-conventions` skill, and K-Boat's note-type field semantics are the `kboat-notes` skill.
Change the relevant spec first, then this package and its tests — except GitHub routing, where the code is the authority and the skill's summary follows it: `kboat.repos.identity` for what the URL settles, `kboat.repos.gather`'s existence probe for the rest.

## Console scripts

- `kboat-lifecycle` — the distillation lifecycle state machine: boolean/date predicates over frontmatter, no judgement.
- `kboat-repos` — the repo catalogue, over the `gh` CLI.
  - `add <url>` catalogues one repository: a model is called without tools to judge its `role`, `domain` and `summary`, and the note is written. It prints its report as JSON and logs it as `kboat-ingest` does.
  - `refresh` fetches every note's GitHub metadata again.
  - `backfill` gives each repo note written before the `readme` or `gone` field existed that field at its default.
- `kboat-pick` — the daily pick.
  - `run` makes it whole: a model shortlists the candidates and makes the final choice from what reading each shortlisted body in NotebookLM found, and the command records each body read and sets `picked`; `--dry-run` writes nothing, and the module's docstring has the report's keys and exit codes.
- `kboat-validate` — checks every vault note against `kboat.schema` and prints violations as JSON; `--stats` adds the backlog-health counts.
- `kboat-doctor` — checks the vault's environment preconditions before a run:
  - that the environment the run uses matches the checkout's lock;
  - the vault root;
  - its writability;
  - the required folders;
  - the questions file;
  - directory readability;
  - and, as a warning only, files not stored locally — evicted by iCloud, or not yet downloaded.
- `kboat-note` — the note commands:
  - `write` — create-or-update one note from a `{slug, fields, body?}` JSON record
  - `slug` — the slug oracle for one URL
  - `migrate-slugs` — rename the vault's URL-named notes to the slugs their URLs name
  - `list` — one note folder's frontmatter, or one note's by slug, with what it could not read in `anomalies`, for a skill that would otherwise read the files itself; `kboat-vault-conventions` has the contract
- `kboat-bookmarklet` — print the queue-capture bookmarklet (Obsidian URI) to paste into a browser bookmark.
- `kboat-queue` — print the vault's `Queue/` captures as `{path, url, title}` JSON (`list`), and delete one under the vault lock (`remove`).
- `kboat-ingest` — ingests captured web pages and PDFs: it writes each source note, saves a PDF's file, builds the source's notebook, and records in the DLQ a source whose content cannot be had.
  - `queue` takes every capture in the queue, several at once, removes the ones a note now stands for, moves the ones that failed to `Queue/Failed/`, and catalogues the GitHub repositories as `kboat-repos add` does.
  - `run-scheduled` is for a scheduler to start every few minutes: it ends at once on an empty queue, and otherwise refreshes the NotebookLM login, runs `queue`, and prints one fixed line, to notify, where a capture is not ready to read or came with a warning. It exits 1 where the run failed, which `kboat.ingest.__main__` spells out.
  - `backfill` fills in the description of each source whose notebook stands and whose ingest did not get one.
  - `url <url> [--title <link text>]` takes one, and `--rebuild` gives a source whose note stands without a notebook a new one; a GitHub URL is refused (exit 2) without it.
  - A model is called without tools for the judgments, each checked by code where code can: the title, whether the extracted text holds the article or reads at all, and the `summary` and `topics`.
  - The report prints as JSON and is kept with each call's answer under `~/.k-boat/logs/` or `$KBOAT_LOG_DIR`; the module's docstring has its keys and exit codes.
- `kboat-distill` — distils what was read into the knowledge base.
  - `run` is the whole phase: it keeps the cooldown clock, discards the notebooks of dismissed sources, and takes every ripe source and Kindle book in turn, but for a source whose quiz is still to be made.
  - `source <slug>` takes one ripe source, in this order:
    1. It reads the notebook.
    2. It saves its infographic.
    3. It writes the concept notes and the day's review section.
    4. It stamps `distilled_in`.
    5. Only then it discards the notebook, unless the source is `keep` or a quiz still holds it.
  - `book <asin>` takes one ripe Kindle book from the body of its note, since a book has no notebook, and so no infographic: it writes the concept notes and the review section, then stamps `distilled_in`.
  - A model is called without tools twice, to draw the claims and to place them among the notes that exist, and an answer that fails a check goes back to it with the reasons.
    - After each, a call that sees only the sources and what was written names what they do not support, and the writer weighs that before anything is written.
  - `--dry-run`, for one source or book, writes and discards nothing, takes one that is not ripe yet, and logs the text each note would have; the module's docstring has the report's keys and exit codes.
  - `merges` lists the merges of concept notes the reader chose in the reviews and that are not made yet, and `merged <review> <candidate>` says in a review that one was made.
- `kboat-studio` — the quizzes a distilled source is reviewed by, and its infographic.
  - `run` has NotebookLM make a quiz and an infographic for each source marked `distill`, and says of each quiz made before which round is due, noting on the source the day each was completed, as the grades NotebookLM gives say.
  - It discards the notebook of a distilled source once the quiz's rounds are complete or the reader dropped it on the source note.
  - With `--check`, which the daily run gives, a model called without tools looks for errors in each quiz it offers, once for each.
    - What it finds goes into a note for each question, under `Sources/QuizErrors/`, which the day's review links to.
  - The module's docstring has the report's keys and exit codes.
- `kboat-concept` — `shape`, the reading-group classifier: reads the concept note at a path relative to the knowledge root and answers whether its `## Observations` carries any `###` group at all.
  - The path is the `file_path` Basic Memory's `bm_read` returns, and the root comes from `--knowledge` or `$KBOAT_KNOWLEDGE_PATH`.
  - That answer is the branch a writer through Basic Memory takes before adding to one.
  - Text carrying no `## Observations` heading at all, and a path with no file behind it, are refused (exit 2, empty stdout) rather than answered; a read the OS refuses exits 1.
- `kboat-knowledge` — the knowledge-base audits `kboat-curate` runs over `<knowledge root>/concepts/*.md`, the root taken from `--knowledge` or `$KBOAT_KNOWLEDGE_PATH`.
  - `titles` prints `{"flagged": [{"file", "title"}]}`: the notes whose title a filename-resolved wikilink cannot reach.
  - `tags` prints `{"counts": {tag: n}, "untagged": [file]}`: the facet-tag census.
  - A root with no `concepts/` is refused (exit 2); an unreadable base or a note whose frontmatter does not parse fails (exit 1, empty stdout).
- `kboat-notebooks` — checks that the notebooks the source notes name still hold their originals, and adds a lost one back where asked to.
  - `health` looks into the notebook of every source being read that nothing else watches, and lists the owned notebooks no note references.
  - `check <slug or url>` looks into one source's notebook.
  - `restore <slug or url>` adds a lost original back, from the text in `--text <file>` where a browser captured the article, and deletes again what it added unless it proves to be the original.
  - All three open NotebookLM and write nothing to the vault; the module's docstring has the report's keys and exit codes.
  - `resolve --id <id>…` prints whether each given id is in a `notebooklm list --json` the caller saved to a file (`--notebooks`), beside the counts that tell a notebook gone from a listing fetched under another account; it makes no NotebookLM call.
  - A file that is not a listing is refused (exit 2, empty stdout); a `Sources/` that could not be read exits 1 with the report still printed.
- `kboat-routine` — the daily run, which is everything but the ingest, for a scheduler to start.
  - It runs the preconditions, a refresh of the NotebookLM login, and each phase as a process of its own under a time limit, and hands what three of them found of the notebooks to the fourth.
  - A phase that fails leaves the later ones to run; a precondition that does not hold, a login no longer good, or a vault lock that cannot be operated ends the run.
  - The report goes into the day's review note (`kboat-notes` "Review note"), or beside the logs where the vault does not take it. The run then marks the reviews nothing is left to do in as `done` (`kboat-notes` "Checkboxes in the body").
  - It prints at most one fixed line, to notify, and exits 0 whatever the phases did; `kboat.routine.verdict` names what is not worth a notification, and all else is.

## Shared modules

- `kboat.frontmatter` — read, scoped rewrite, YAML-safe rendering. Reading is a focused scanner rather than a YAML parser, so `parse_entries` hands back each entry's verbatim source alongside its value, for a caller that has to write the note back whole.
- `kboat.schema` — the code-authoritative mechanical schema. `kboat-vault-conventions` describes the schema/validate/write contract around it, and `kboat-notes` keeps the K-Boat field semantics; both point here. `kboat.schema` declares:
  - field names and their order
  - kinds
  - defaults
  - the always-present booleans
  - the enums
  - the derived fields
- `kboat.canonical` — URL canonicalization (`canonical_url`, the `CanonicalUrl` NewType, `resolve_link`). One page reached by two links normalizes to one string, which is what both the note slug below and feed-filter's seen-store key on — so a note and the store that gates it cannot disagree about what one page is.
- `kboat.naming` — `note_slug`, the single slug oracle: the URL-hash of a note's canonical `url`, shared by every URL-named type and exposed to the skills as `kboat-note slug`.
- `kboat.write` — schema-driven note assembly and create-or-update (`build_note`/`render_field`/`upsert`), the one writer all note types share.
  - An update re-renders only what it changes, so the existing body and any frontmatter the write is not about survive it untouched.
  - A record whose slug is not the one its `url` names is refused rather than written.
- `kboat.io_utils` — `atomic_write_text` (`atomic_write_bytes` for a file that is not text), the single writer for every durable file these tools write (feed-filter's `sites.toml` too).
  - A write is both atomic and durable past a power loss, by these steps:
    1. a temp file in the same directory
    2. `fsync`
    3. `os.replace`
    4. an `fsync` of the parent directory
  - A raise means nothing was written.
  - It also answers what is there, and each probe below raises where the vault refuses the read rather than answering "nothing there", which is what `pathlib` would have said.
    - `name_occupied` — anything at that name, a dangling symlink included, takes it.
    - `file_present` — a file, and so what a taken name is held *by*.
    - `list_note_dir` — one directory's notes.
- `kboat.lock` — `vault_lock`, the vault-wide mutual exclusion every mutating run holds so two runs cannot interleave over one vault.
  - An advisory `flock`, so a crashed holder's lock is released by the kernel and there is no stale state to recover.
  - Its file lives outside the vault, under `~/.k-boat/locks/` or `$KBOAT_LOCK_DIR`.
  - A held vault is waited on, a few seconds by default, and then refused with a record naming the holder.
- `kboat.cli` — the plumbing the console scripts share.
  - The `--vault` and `--today` flags every vault CLI takes, feed-filter's note-writing subcommands too, so a date reaching the writer has been validated the same way whatever CLI it arrived at.
  - For `kboat-note write`, the stdin record read and the mapping from outcome to exit code.
- `kboat.json_text` — the rule for a lone surrogate, which a decoded JSON string can hold and UTF-8 cannot encode.
- `kboat.model_call` — a model call for a structured answer through the Claude Agent SDK, given no write tool, alone or as a turn of one conversation.
- `kboat.nblm` — NotebookLM for K-Boat's code: the operations it makes there, as ordinary calls several threads may make over one client. The skills still use the `notebooklm` CLI.
- `kboat.judgement` — what a model is asked about a source NotebookLM holds, each call without a tool and on record with its session: whether a page's text holds the article, and whether a PDF's reads at all.
- `kboat.run_report` — a run's report: kept whole as a log under `~/.k-boat/logs/` or `$KBOAT_LOG_DIR`, and printed with its calls cut short where the run calls a model.

## Development

- Runtime dependencies follow the rule in [CLAUDE.md](CLAUDE.md#working-on-it).
- QA: `mise run qa:py:kboat` (ruff, `ty`, pytest, plus a per-file coverage floor); autofix with `mise run fmt:py:kboat`. `mise.toml` defines the workspace-wide gates, and the [root README](../../README.md) has the layout and the setup order.
