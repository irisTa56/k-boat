# CLAUDE.md

The `kboat` package — K-Boat's deterministic mechanical core (the library that the K-Boat skills call).
This file covers only what is specific to working on the library; the K-Boat product architecture and the shared workspace conventions are in the [root CLAUDE.md](../../CLAUDE.md).

## What this package is

The library surface is described in [README.md](README.md): its fifteen console scripts, and these thirteen shared modules.

- `kboat.frontmatter`
- `kboat.schema`
- `kboat.canonical`
- `kboat.naming`
- `kboat.write`
- `kboat.io_utils`
- `kboat.lock`
- `kboat.cli`
- `kboat.json_text`
- `kboat.model_call`
- `kboat.nblm`
- `kboat.judgement`
- `kboat.run_report`

Its **spec** is split (both at the repo-root `skills/`): the shared vault contract — naming, the schema/validate/write contract, durability and the vault lock, Base discipline — is the `kboat-vault-conventions` skill, and K-Boat's note-type field semantics and lifecycle are the `kboat-notes` skill.

## Working on it

- Change the spec first. Edit the owning spec — `kboat-vault-conventions` for a shared convention, `kboat-notes` for a K-Boat note type or lifecycle — then the code (`src/kboat/`) and its tests (`tests/`), then reconcile the schema tables (the `test_doc_schema_sync` gate checks them against `kboat.schema`).
  - GitHub routing runs the other way: the code is the authority on which link is a repository, a file to read as a source, or neither, so change it and its tests first and bring `kboat-notes`' summary after.
    - It is in two places, and "neither" is decided in both: `kboat.repos.identity` reads the URL, and `gather`'s existence probe asks `gh` about everything the URL rule does not already settle.
- `kboat.lock` and `kboat.io_utils` are the vault's concurrency and durability floor.
  - Take the lock at a CLI edge, never inside a writer: an `flock` is per open file description, so a nested acquisition waits out its own hold.
    - `kboat.ingest` takes it around each write instead, since a notebook takes minutes between two of them, so a caller of `ingest_page`, `backfill` or `drain` must not hold it.
    - `kboat.distill` takes it only once the model has judged, so a caller of `distil_source`, `distil_book` or `run_phase` must not hold it either.
    - `kboat.studio` takes it around each write too, so a caller of its `run_phase` must not hold it.
    - `kboat.repos.catalogue` does the same, so a caller of `catalogue` must not hold it.
    - `kboat.routine` holds it only while it writes its report and notes the checks of quizzes that the report tells of, since each phase it starts takes it.
  - Never add a second file-writing path beside `atomic_write_bytes`, which `atomic_write_text` goes through.
- `kboat.io_utils` also owns whether a name is free, which is not what `Path.exists()` or a glob answers: both swallow a refusal, and `exists()` follows a dangling symlink.
  - Ask its probes rather than `pathlib`; they raise rather than guessing, so a caller owes a boundary.
  - Which to ask where, and at what granularity, is `kboat-vault-conventions` "The write contract".
- A check on how a model's text renders, such as `check_shown`, is there for the model's slips and the plain form of an attack, not for text crafted to get past it.
  - Where crafted text still gets past, state that limit, as I29 of [THREAT-MODEL.md](../../THREAT-MODEL.md) does, rather than closing it form by form; closing it is the user's decision, on a stated gain.
- Keep runtime dependencies few: add one only where it replaces logic this package would otherwise maintain by hand.
  - `kboat.frontmatter` stays a scanner rather than moving onto PyYAML, because the vault writers put back each entry's verbatim source, which a YAML loader does not return.
    - It hands PyYAML one entry at a time, for a string that runs over several lines, and keeps that entry's source itself.
- `tests/test_nblm.py` runs every `kboat.nblm` operation through the installed library with HTTP refused and a deprecation as an error, which is what stops an auto-merged release from removing a call unnoticed.
- Ruff is configured workspace-wide in the root `pyproject.toml`; `ty` and pytest in this package's own. `mise run qa:py:kboat` runs this member's gate, and the repo root's `scripts/coverage_floor.py` is the binding coverage floor rather than pytest's own `--cov-fail-under`.
