# CLAUDE.md

K-Boat is a personal reading pipeline, and this repo is its umbrella.
K-Boat reads content through Google NotebookLM and matures what it learns into a knowledge base.
This file is the umbrella project doc — the shared conventions plus the K-Boat product architecture; each member package has its own `CLAUDE.md` for its internals.

## What this repo is

A uv workspace (mise + uv). K-Boat is not an application.
It is a Claude Code skill package plus a thin Python environment: K-Boat's skills at the repo-root `skills/` are the product, and most "code" is prose an agent executes.
The exception is the deterministic, purely-mechanical core, extracted into a tested Python library — the `kboat` package (`packages/kboat/`) — so the model neither re-derives it nor pays tokens for it.
NotebookLM is reached through `notebooklm-py`, a dependency of `kboat`: the skills call its CLI, and `kboat.nblm` its Python API.

Claude Code finds each skill through `.claude/skills/<name>`, a relative symlink to `skills/<name>/`, one link per skill; a new skill needs its link in the same change.
Edit a skill under `skills/`, never through its link: Entire records no edit under `.claude/`, which Claude Code declares protected, and whether it records one made through a link is unverified.
The links are one per skill because Claude Code's docs promise a symlinked skill directory, not a symlinked `.claude/skills` as a whole.
They sit at the root rather than in a package: Claude Code only surfaces a nested `packages/x/.claude/skills/` skill when working under that dir, and a scheduled task cannot invoke it by unqualified name.

Two workspace members under `packages/`:

- **`kboat`** — see [packages/kboat/CLAUDE.md](packages/kboat/CLAUDE.md).
- **feed-filter** — the upstream triage stage, which writes into the same vault. See [packages/feed-filter/CLAUDE.md](packages/feed-filter/CLAUDE.md).

Two roots, both read from `mise.local.toml` (the values in `mise.toml` are only defaults):

- `OBSIDIAN_VAULT_PATH` — an iCloud Obsidian vault, the reading side.
  - `kboat.schema` declares where the vault keeps things, and `kboat-vault-conventions` says what a missing one means and how far a run may proceed without it.
  - Its lock file lives outside it, under `~/.k-boat/locks/` (`kboat-vault-conventions`), and the lock's mechanics are `kboat.lock`'s.
  - Each Base belongs to whichever skill owns its note type.
- `KBOAT_KNOWLEDGE_PATH` — the distilled side: concept notes managed as a Basic Memory knowledge graph.
  - It may live outside the vault (for K-Boat it is a Git-managed directory).
  - Defaults to `<OBSIDIAN_VAULT_PATH>/Knowledge` when unset.

## Environment

- A SessionStart hook in `.claude/settings.json` writes `mise env`'s output to `CLAUDE_ENV_FILE` and syncs the workspace venv it puts on `PATH`, so every Bash call already has the project environment.
  - It reads `mise env` at the checkout holding its input's `cwd`, with mise's config lookup stopped at that checkout for the session's own later `mise env` calls too, so a worktree session gets the worktree's environment: in a worktree session the desktop app starts, the hook runs at the main checkout ([Claude Code's docs](https://code.claude.com/docs/en/worktrees)), and the worktree sits inside it, so either would put the main checkout's `.venv` on `PATH` and tests there would import the main checkout's code.
  - That environment is `mise.local.toml` over `mise.toml`'s defaults, with the workspace `.venv` (both members' console scripts and the NotebookLM CLI) on `PATH`.
  - The hook runs only when a session starts, resumes, forks, clears or compacts, so a change to `mise.toml` or `mise.local.toml` does not reach Bash calls before one of those.
    - It overwrites the file rather than appending as [the hooks docs](https://code.claude.com/docs/en/hooks#persist-environment-variables) suggest, since appending grows it by a full set of exports on every rerun; that is safe only while Claude Code gives each hook a file of its own, which it does but does not document.
- Invoke a project CLI bare, as a single command: Claude Code checks each subcommand of a compound command against the allow rules on its own, and auto mode leaves the whole call to the classifier when any part matches none, so another part can get even an allowed CLI such as `notebooklm delete` denied.
  - No rule matches `eval "$(mise env)"`, so no rule approves a prefixed call.
  - No rule approves a command that expands a variable either, `$VAR` or `$?`.
    - Give a vault path to a command as the vault's absolute path written out, never as `$OBSIDIAN_VAULT_PATH/…`.
      - `kboat-doctor` and `kboat-queue list` print that absolute path as `vault`.
    - Leave off a suffix such as `; echo "EXIT=$?"`, since the Bash tool already reports a non-zero exit status.
  - Give a CLI its stdin from a quoted here-doc (`<<'KBOAT_RECORD'`) or a `<` redirect from a file inside the working directory, on its own command, never from a pipe, which adds a part the allow rule does not cover.
- Write a value K-Boat did not compose into a command as one single-quoted word, each `'` in it written `'\''`: a URL, title, name, subject or pattern taken from a page, a capture, a discovery record, NotebookLM, or the user's message.
  - Inside double quotes or bare, the shell still runs a `$(…)` or a backtick in it.
  - `kboat-queue` refuses a capture URL holding a character the shell acts on inside quotes, but nothing can refuse a title for its characters, and values from the other sources reach the command unchecked.
- Where the session's environment is missing or stale, prefix each call with `eval "$(mise env)" &&`, since nothing carries between Bash calls. The environment is missing or stale where one of these holds:
  - a bare CLI fails with `command not found`
  - `OBSIDIAN_VAULT_PATH` is unset
  - `mise.toml` or `mise.local.toml` changed since the hook last ran
- A linked worktree has no `mise.local.toml`, so there the environment holds `mise.toml`'s defaults and no real vault; run what touches the vault from the main checkout.
- A secret never goes into mise's environment, so `mise env` prints none; a command that needs one gets it from a secret manager wrapping that command.
- Run Python itself as `.venv/bin/python` from the repo root, never as a bare `python3`.
  - Only the workspace venv carries `kboat`, `feed_filter`, and `yaml`; a bare `python3` resolves by `PATH` order and lands on an interpreter without them.

## Environment gotchas

- The ingest queue is a vault folder that `kboat-ingest` drains, filled by the capture bookmarklet.
  - A capture is tried once, and one that failed goes to `Queue/Failed/`, which no run reads.
  - A capture's title and URL come off the page, so every reader treats them as untrusted text.
- The daily pick's open-questions backlog is the vault file `KBOAT_QUESTIONS_FILE` names (`Boards/Questions.md` when unset), hand-maintained and read via `kboat-pick`.
- GitHub repo metadata is fetched with the `gh` CLI (separate auth from NotebookLM; `gh auth status`).
- Distillation writes concept notes as files under `KBOAT_KNOWLEDGE_PATH`, which the Basic Memory project `k-boat-knowledge` indexes as they change.
  - Basic Memory is only the search/query layer: distillation runs without it, and reports the notes it has not indexed.
  - Where the files themselves cannot be read, distillation defers (it must not extract and then discard a notebook with nowhere to write).
- A script or command run by hand on a throwaway vault sets `KBOAT_LOCK_DIR` to a temporary directory, and `KBOAT_LOG_DIR` too where it runs `kboat`'s code.
  - Without the first, every such vault leaves a lock file in the real `~/.k-boat/locks`, and both test suites list `~/.k-boat` after each test, so the files left there slow them.
  - A run on the real vault is given no lock directory of its own, since it would then shut no other writer out.
- Start a second Obsidian, such as one opened on a throwaway vault to test what it does, with `HOME` set to a throwaway directory as well as `--user-data-dir`.
  - Obsidian puts its CLI's socket at `~/.obsidian-cli.sock` whatever the profile, replacing the one there when it starts and deleting it when it quits, so without that `HOME` the CLI cannot reach the user's own Obsidian until it is restarted.

## Commands

`mise.toml` is the task list and carries its own reasons; `mise run pre-commit` is the gate, run by the git hook its postinstall generates.
The same postinstall installs a pre-push hook running `secrets:push-scan`, one of the shared tasks `mise.toml` includes from dotfiles.
It also installs a post-merge hook, `scripts/post-merge-sync.sh`, which reruns `mise install` in the main checkout after a merge that changed what the environment is built from, then installs the matching Chromium where a feed-filter site needs one.

## Architecture (K-Boat)

Each skill carries its own `description`, which is what says when to reach for it.
Ownership runs one way: a skill defers to `kboat-notes` for K-Boat's note types and their lifecycle or to `kboat-feed-notes` for feed-filter's, and both of those to `kboat-vault-conventions` for the vault mechanics every writer shares.
In the [`kboat` library](packages/kboat/README.md), the schema is code-authoritative for a field's mechanics and the owning skill above for what it means.

No check reads a skill's procedures, though the gate does lint and link-check every skill file — so validate a skill change by running it against the real NotebookLM CLI, the vault, and the `k-boat-knowledge` Basic Memory project.

These invariants cut across skills, so a local edit can break one without any skill's own reader noticing.
Each is named here and specified by `kboat-notes`, or by `kboat-vault-conventions` where marked.

- One notebook per source, throwaway unless the source is `keep`.
- A notebook's existence is never proof it holds its source, so a reader resolves the original rather than trusting the stored id.
- A source is a web page or an uploaded PDF; nothing is read from Google Drive or Play Books.
- The NotebookLM source id is never stored, only resolved on demand.
- The DLQ is exactly the durably un-ingestable set, and both its exits are human-initiated.
- Reading state is one informational checkbox plus three dispositions, acted on after a cooldown from `filed_date`.
- A ripe source's notebook is discarded last, and only where `distilled_in` is on the note, so nothing that leaves the stamp off — a crash, a partial pass, a write the vault refused — loses an undistilled reading.
- A source marked `distill` is reviewed by a quiz in its notebook, which holds the notebook past the distillation until its rounds are complete or the reader drops it.
- `summary` and `topics`, captured at ingest, are what stays searchable once the notebook is gone.
- The daily pick is a routine step rather than a disposition, and reads its signals read-only.
- A concept note's `## Observations` divides into one group per reading that adds claims, even where a later reading only deepens an earlier one; what a group's heading says is the writer's judgement, never the tool's.
- Concept-to-source provenance is an observation carrying the URL, concept-to-concept a wikilink.
- The first provenance line below a claim is its own reading's, so only distillation and a dialogue record add claims.
- Concept facet tags come from a controlled vocabulary, enforced at write time and swept on demand.
- Kindle books and GitHub repos are parallel simpler kinds, with no notebook.
- A Base filters only over always-present values, never `!=` over one that may be missing and never a test of whether a date or a link is empty (`kboat-vault-conventions`).
- Every vault write is atomic and every mutating run holds the vault lock (`kboat-vault-conventions`).
- On this vault "nothing there" is several different situations — absent, refused, or held by something that is not a file — and a run must tell them apart (`kboat-vault-conventions`).

Automation:

- `kboat-ingest run-scheduled` drains the queue every few minutes, apart from the daily run, which ingests nothing.
  - The same scheduler starts it, and notifies the one line it may print, or its first failure in a row.
  - `kboat.ingest.scheduled` owns what it notifies: every ending it does not name as ready to read, or as left for its next start.
- `kboat-routine` runs the rest of the pipeline under one auth refresh, with `kboat-doctor` as its precondition — a vault the precondition could not establish makes every later report a report about a vault that was not there.
  - No agent takes part: each phase is a console script run as a process of its own, and the skills are for the runs a person asks for.
  - A local scheduler outside this repository starts it daily, and notifies the one line it may print.
  - It has to run locally: the queue, the NotebookLM auth cookies, the vault, and the Basic Memory store are all local-only, so no part of this moves to a cloud runner.
  - `kboat.routine` owns the run's shape: the phases and their order, what one hands the next, what ends the run, and what is notified.
    - It notifies every ending it does not name as quiet, so a new value of an outcome, a state or a reason it reads reaches a person until `kboat.routine.verdict` says otherwise.
    - A new key of a phase's report is read by nothing there, so it reaches a person only once `kboat.routine.verdict` or `kboat.routine.report` takes it up.

## Tooling config

The root `pyproject.toml` carries the workspace's ruff configuration along with its own reasons; each member carries its own pytest configuration, and `.rumdl.toml` and `lychee.toml` are workspace-wide.
It defers here for one thing: clearing `required-version` after a ruff minor bump fails the gate.
Diff `ruff check --isolated --show-settings` between the old and the new binary, decide about whatever the new default no longer covers, then widen the range.

The NotebookLM CLI auto-merges with the rest of the workspace's updates, though nothing runs it against the live service before a merge: CI checks only that the CLI starts, and that the API calls `kboat.nblm` makes still exist undeprecated.
The skills state its behaviour and the values it emits as the installed version's, so a release can falsify one with nobody re-reading it.
That is accepted for the fixes to changes on Google's side, which upstream ships as patch releases ([its stability policy](https://github.com/teng-lin/notebooklm-py/blob/main/docs/stability.md)).
Name such a value as the installed version's, never a numbered one, so the statement does not go stale by its version number alone.

The interpreter range (`requires-python`, owned by `packages/kboat/pyproject.toml`) defers here for moving to the next minor, which uv refuses until the range admits it.
CI's `python-minor-check` job (`.github/workflows/ci.yml`) is the reminder that a new minor is out, failing without blocking a merge so this procedure gets noticed rather than skipped.
Move both bounds up one minor in both members' `pyproject.toml`, and `target-version` with them, so that a bare `uv sync` rebuilds each environment on the new interpreter; raising the ceiling alone leaves both where they were.
Then, before the change lands:

- Read the new minor's `pathlib` and `os.path` changes against the `Path.exists` and `Path.glob` premises `kboat-vault-conventions` states.
- Revert each `kboat.io_utils` boundary to the bare `pathlib` call it replaces, and confirm its test fails on the premise rather than on something else.
- Run the NotebookLM CLI against the live service, which CI does not.
- Check that [Dependabot's Python list](https://github.com/dependabot/dependabot-core/blob/main/python/lib/dependabot/python/language.rb) has the new minor, since without it every `uv` job fails and the PR `.github/dependabot.yml` relies on never comes.

The Astral plugin that `.claude/settings.json` enables runs its ty language server as `ty@latest`, while the gate runs the ty the dev group pins, which Dependabot's cooldown holds behind a fresh release.
A diagnostic only the plugin reports is advisory until a python-deps PR brings the pin up; the gate's result is the one a change answers to.

## Tests

A test for a guard whose failure would pass silently — a narrowed `except`, a report of what could not be read — is seen failing with that guard removed before it is committed.
Where a test-driven development skill is available, work that red-green loop through it.
A test rewritten to run quicker still fails on each break the old one failed on, a wait or a limit made longer or shorter included; where it no longer waits one out, it checks the length the code asks for.

A scratch copy to break code in is the whole tree, tested through `uv run` inside the copy:

- Tests read files above their package, such as `uv.lock` and `skills/`, so a copy of the package alone fails before anything is broken.
- The checkout's `.venv` imports the checkout's code, so under it a break made in the copy can go untested.
- Make the copy from the repo root with `git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf - | tar -xf - -C <dir>`, then run `uv run --group dev pytest` in the copy's `packages/<member>`.

## Git workflow

- Never push to `main` directly; branch first, then PR.
  - PRs are merged out-of-band, so verify the current branch before pushing — a merge can leave the tree on `main`.
- A session that opened as a scheduled run hands a change to the repository to a fresh session, as a task chip (`spawn_task`), rather than branching and implementing there.
  - It runs in the main checkout, as the next scheduled run will, so a branch left checked out there is the code that run executes.

## Writing conventions

- In markdown prose (docs and skills), a paragraph runs one sentence to a line, and no line break falls inside a sentence.
  - Sentences share a line only where they fit together inside 100 half-width columns.
  - A list item is not prose in this sense: a long one is a reason to look again at the list's shape, never a reason to break the line its marker is on.
- A key this project emits — in a script's stdout JSON, in `sites.toml` — is `snake_case`, as a note's frontmatter is; `kboat-vault-conventions` owns the frontmatter half.
- Source, repo, and feed notes are named by a URL hash and Kindle notes by their ASIN, with the readable title always in `title`.
  - `kboat-vault-conventions` has the hash recipe, the rule for every other name, and the frontmatter conventions.

## Where a setting goes

Who changes a value decides where it goes.

- What differs by machine is an environment variable, set in `mise.local.toml`; one naming a path expands a leading `~`, which mise passes on as it is.
- What the reader chooses for themselves, such as the feed subscriptions and the selection criteria, is a gitignored file.
- What tunes the code, such as a model, a time limit, a cap or a number of workers, is a named constant at the top of the module whose behaviour it sets, and any other module that needs it imports it.
  - There is no settings module: a value is read with the code it tunes, and changing one is a change to that code.
  - `DEFAULT_` begins the name only of a value that a flag, an argument or a per-site field can override.
  - Where two such values must keep a relation, such as a phase's limit and when it stops starting work, a test holds it.

## Keep this file current

This repository's prose, its toolchain config and the code composing its emitted records are governed by [.claude/rules/one-owner.md](.claude/rules/one-owner.md), which the harness loads with those paths: one owner per fact, when a copy is allowed instead, and what adding a value to a set costs.

The obligation this file owns outright is toward every site no gate here reaches, wherever it turns out to sit.
One outside this repository is drafted and confirmed back rather than applied to: the scheduler's entry for an unattended command, a Claude Code scheduled-task prompt, and a gitignored local copy of a tracked template are the ones that recur.
What such an entry or prompt hardcodes is a command's name, exit codes and printed lines, and for a prompt the report keys it reads — along with the values it branches on inside them, which is what a renamed enum member reaches.
