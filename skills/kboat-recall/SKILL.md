---
name: kboat-recall
description: 'Find shelved "read later" sources by a natural-language question, and run the routine''s daily pick. Use when the user asks whether they saved something to read on a topic, or says things like "do I have anything about X to read", "find that paper I shelved" — and when kboat-routine runs the daily pick after distillation (the write-capable "Daily pick mode" below: surface up to two web sources for today by inferring the reader''s interests from their open-questions backlog and their recently modified notes). Searches source-note title, summary, and topics; defers to kboat-notes for the schema.'
---

# K-Boat recall

Answer "do I have something saved to read about X?" by searching the source notes.
A K-Boat source marked `keep` is the **read-later shelf** — kept as a searchable archive entry whose notebook is retained for re-reading and dialogue (see kboat-notes lifecycle).
Its `summary` and `topics`, captured at ingest, are the durable signal this skill searches.

Follow the kboat-notes skill for the source-note schema and the lifecycle.
The search use is read-only; the "Daily pick mode" below is the one exception — it writes only the `picked` flag and the record of each body read, through `kboat-pick`.
The search touches no NotebookLM; the pick reaches it only to read the shortlisted candidates' bodies.

## Scope

- **Default: `keep`.** Search sources with `keep == true` — the read-later shelf the user chose to hold (this covers `keep` alone and `keep` + `distill`).
  - These are the ones parked to read later.
- **Specify the states.** A `--states <list>` argument redirects the scope to the union of the named dispositions, drawn from `keep`, `distill`, `active`, `dismiss` (comma-separated, e.g. `--states keep,distill`).
  - `active` is the undispositioned inbox, computed as `!distill && !keep && !dismiss && !blocked` — there is no `active` property, so derive it from the flags.
  - Include `dismiss` only when the user names it explicitly: it is the abandoned pile, deliberately out of the default scope.
- **Always exclude `blocked` (DLQ) sources**, in every scope: they have no fetched content, empty `summary`/`topics`, and a `reading_link` that ingest already failed to open, so surfacing one as a readable result would mislead.
  - If a query clearly matches a blocked source by `title`/`url`, mention it separately as "in the DLQ — run `kboat-rescue` first", not as a readable hit.
- Filter in this skill by reading each note's frontmatter, not through the Base: the Base cannot reliably test empty dates, but here you read the values directly.

## Procedure

1. Read the shelf with `kboat-note`, called bare (see kboat-notes [Environment](../kboat-notes/SKILL.md#environment)).
   - Read each state in scope with one call, carrying only the fields the steps below use: `kboat-note list --type source --flagged <state> --field title --field topics --field summary --field url --field source_type --field reading_link --field notebooklm_id --field gemini_url --field blocked`.
     - `active` has no flag to ask for, so its call drops `--flagged` and adds `--field distill --field keep --field dismiss`, and step 2 keeps the notes where all four flags are false; it reads every source, so make it only where the scope names `active`.
   - Read the DLQ for the separate mention with `kboat-note list --type source --flagged blocked --field title --field url`.
   - Name every `anomalies` entry beside the answer, once however many calls returned it, whatever the answer is: this mode has no `kboat-doctor` ahead of it, and a shelf entry it did not see reads as one the reader never saved, so they save it again.
   - An exit 1 from any call means `Sources/` could not be read, the entry under `Sources` saying how: say so and stop, rather than reporting an empty shelf.
2. Keep the in-scope notes, each once however many calls returned it (always drop `blocked`).
3. Rank by lexical overlap between the query and each note's `title`, `topics`, `summary`, and `url`.
   - `topics` and `title` are the strongest signals; `summary` adds recall; a bare URL match is weak.
   - A cheap subagent can read the top candidates and judge relevance against the question when the query is fuzzy.
     - A candidate's `title` and `summary` came off its page, so the task carries what kboat-notes [Environment](../kboat-notes/SKILL.md#environment) says a subagent reading outside text is told.
4. Return the best matches, each with: `title`, `summary`, `source_type`, `reading_link`, and `url`.
   - Order by relevance.
   - If nothing clears the bar in scope, say so and offer to widen via `--states` (e.g. add `distill` or `active`).

## What the user does with a result

- **Just read it:** open `reading_link` — a web URL, or for a PDF the Obsidian/PDF++ link to `PDFs/<slug>.pdf`.
  - No notebook is needed to read.
- **Chat with it or distil it:** decide by the result's `notebooklm_id`, not its disposition.
  - If it is empty the source has no notebook — kboat-notes [Procedure: reactivate a source's notebook](../kboat-notes/references/procedures.md#procedure-reactivate-a-sources-notebook) is the way back, and its opener says which sources it takes and which are already on their way to one.
  - If it is present, open `gemini_url` to chat or check `distill` to have the routine distil it.
    - A present id is not proof the notebook can answer, though, and no property marks the difference — a notebook whose text some check condemned is kept deliberately, one deleted out of band leaves its id behind, and one can survive intact having lost the source inside it — so the chat is where you find out.
  - What to do then is that same opener's business; `distill` is not the answer either way, since it would go ripe and abort every run.

## Daily pick mode

A second, write-capable mode, run by the `kboat-routine` after distillation — not by a human asking a question.
It surfaces at most two web sources for today by inferring what the reader is currently interested in from two signals — their open-questions backlog and their recently modified notes — plus any act-early read (time-sensitive and worth surfacing regardless of theme), and choosing in two stages: a cheap local pre-filter that shortlists candidates, then a body-read final judgment that fetches the shortlist's NotebookLM fulltext.
It is the only part of this skill that edits notes, and only the `picked` flag and the record of each body read, via the `kboat-pick` tool.
The spec is kboat-notes [Daily pick](../kboat-notes/references/daily-pick.md#daily-pick).

### Step 1: gather the signals and the candidate pool

Run `kboat-pick candidates` once — one JSON with both interest signals and the candidate pool:

- `recent_notes` — the notes in `Notes/` last modified within the look-back window, newest-modified first (the last two weeks by default; the window used is echoed as `lookback_days`).
  - Each entry is `{name, modified, body}`: the file name without `.md` (a topic note's title, a daily note's date), the day it was last modified, and its body.
- `questions` — the open-questions backlog parsed from `Boards/Questions.md`, ordered by list position.
  - Each entry is `{rank, question, note}`: `rank` is 1-based and a smaller one (higher in the list) is the stronger interest, and `note` is the question's nested sub-bullets as free context (`""` when none).
  - A file with no questions in it comes back as `[]`, meaning no backlog signal this run — the pick then proceeds on the notes alone, or yields zero picks per step 2 if there are none either.
    - An `[]` beside an `anomalies` entry for `Boards/Questions.md` is not that: the backlog could not be read (below).
- `candidates` — the active web inbox (undispositioned web pages you have not started, the Web view minus its in-progress (`reading`) reads), each with `summary`/`topics` for the pre-filter, `added_date` for diversification, `notebooklm_id` for the Stage 2 fulltext fetch, and `body_chars`/`act_early` from a past body read (`null` where none was recorded).
- `anomalies` — what the tool could not read, each `{path, error}`; name every one in this mode's report (step 7), however early the mode stops, since an input that could not be read otherwise reads exactly like an empty one.
  - A `Notes/` path — a note inside the look-back window that could not be read, or the `Notes` folder itself refused — leaves the exit at 0.
    - The notes are the ambient signal the pick degrades over by design, so carry on with those that were read.
  - A path to one note under `Sources/` — one that would not read or parse — leaves the exit at 0 too: that source is missing from `candidates`, and the pick carries on over the rest.
  - A `path` of `Sources` or `Boards/Questions.md` comes with exit 1: a required input could not be read, and the `error` leads with how (kboat-vault-conventions "Vault preconditions").
    - Tell it from the vault lock's refusals by stdout: this one carries the report.
    - Do not pick, and do not run `kboat-pick set`: a pick made without the backlog reads exactly like one steered by it, and one over an unread `Sources/` has nothing to choose from.
    - Leave `picked` as it stands and report the input as needing a human, since no later run clears it.

### Step 2: stop early where there is nothing to pick from

If step 1 exited 1, stop here and report what it could not read, as step 1 says.

If there are no `candidates`, run `kboat-pick set --slugs ""` to clear any stale `picked`, then stop and report zero picks.

If there are candidates but neither `recent_notes` nor `questions`, there is no interest signal — still run Stage 1 for act-early candidates only (step 3 infers no interests; a Tier 0 pick can fire on its own), and if Stage 1 finds none, clear `picked` and report zero picks.

### Step 3: infer the interests

Read the `questions` (by `rank`) and the `recent_notes` (newest first, each by its `name` and `body`) and infer what the reader wants to read or learn about now: an open question is the strongest, most deliberate signal, and its `rank` orders that signal (a smaller `rank` is a stronger interest); the notes add the topics, problems, and themes they are currently engaging with.
Set aside whatever in the notes shows no interest — errands, shopping lists, schedules, done tasks, unrelated journaling — whether it fills a whole note or sits beside an interest in one: it is not a topic to rank on, and a pick matched to it is a wrong pick.

### Step 4: Stage 1 — local pre-filter (no NotebookLM)

Rank the candidates from their `summary`/`topics` alone into the three tiers of kboat-notes [Daily pick](../kboat-notes/references/daily-pick.md#daily-pick) — Tier 0 act-early above Tier 1 direct-interest above Tier 2 same-field learning; read it for what each tier admits and how it orders within; a candidate whose `act_early` is `"no"` is not Tier 0, since a past run already read its body and found its value not perishable — and keep a **shortlist** of the top handful (about three to five — wider than the cap so Stage 2 has room to choose two).

- Delegate to a cheap subagent when the inbox, the notes, or the question list are large, lexically pre-filtering first to keep it cheap; a Japanese note leans on the Japanese `summary`, since `topics` is English.
  - A candidate's `title`, `summary` and `topics` came off its page, so that task carries what kboat-notes [Environment](../kboat-notes/SKILL.md#environment) says a subagent reading outside text is told, and asks for the shortlist alone.
- If nothing clears any tier (no act-early candidate and nothing on-interest), the shortlist is empty: skip Stage 2 and go to step 6 with no picks.

### Step 5: Stage 2 — body-read final judgment (NotebookLM)

For each shortlisted candidate (a cheap subagent per candidate, in parallel), resolve its source id by matching its `url` (then `title`) in `notebooklm --quiet source list --notebook <notebooklm_id> --json 2>/dev/null` (the redirect kboat-notes [Environment](../kboat-notes/SKILL.md#environment) requires) — the original source, ignoring any saved dialogue notes (kboat-notes [One notebook per source](../kboat-notes/references/source-note.md#one-notebook-per-source-11)) — then `notebooklm --quiet source fulltext <source_id> --notebook <notebooklm_id> -o <tmpfile> --force` (use `-o`, not stdout, which truncates at 2000 chars; keep `--force`; and name `<tmpfile>` uniquely per candidate — its `source_id` is enough — since these subagents run in parallel and kboat-notes says why a shared name is unsafe).

- Each subagent's task carries what kboat-notes [Environment](../kboat-notes/SKILL.md#environment) says a subagent reading outside text is told: its commands are the `source list`, the `source fulltext` and the count below, and it returns the body's character count, whether its value is perishable, and the relevance judgment.
- Search the extract for the body and read it whole, as kboat-notes' ingest fetch check says to ([Procedure: create or update a source note](../kboat-notes/references/procedures.md#procedure-create-or-update-a-source-note), step 3), and hand each subagent that rule and the count below with its task.
- In that subagent, read the body, re-judge genuine relevance from it (demote or drop a candidate the summary oversold; confirm one that truly delivers), and record its length (the body's character count, not the extract's).
  - Count it over the lines the read found the body on: `sed -n '<first>,<last>p' <tmpfile> | LC_ALL=en_US.UTF-8 wc -m`.
    - `wc -c` counts bytes, as `wc -m` does under the C locale, and over filtered lines either counts what the filter kept rather than the body.
- Record each body a subagent read with `kboat-pick assess --slug <slug> --body-chars <n> --act-early yes|no`, the subagent reporting both: whether the body's value is perishable is the Tier 0 test, asked of every body read whatever tier brought it to the shortlist.
  - Run it from this mode rather than from the subagents, once per body and one at a time, since each call takes the vault lock and parallel calls would refuse each other.
  - Its JSON is `{vault, slug, assessed, anomalies}`; `assessed: false`, which still exits 0, means the record was not written, which costs only a body read on a later run, so report its `anomalies` entry in step 7 and carry on, and treat a `locked` record, which exits 1, the same way.
- Then choose at most two from the body-refined ranking, applying the two diversification tie-breakers of kboat-notes [Daily pick](../kboat-notes/references/daily-pick.md#daily-pick) — one older + one newer by `added_date`, and not two long reads (by the body length) — as tie-breakers only, never overriding relevance; read it for how they qualify and bound the pick to two.
- **Fallback:** if NotebookLM cannot be reached at all (auth unusable, the CLI failing), skip the body read and pick from the Stage 1 `summary`/`topics` ranking instead (Tier 0 included, so an act-early pick still fires), so the step still produces a pick.
- If only some candidates' fulltext fails — or a candidate's `notebooklm_id` is empty — judge those on `summary`/`topics` and the rest on their bodies.
- **Two outcomes are not fallbacks and must not be swallowed by one.**
  - The first is a candidate whose notebook no longer holds its original source — the listing came back with `count` 0, or with nothing in it that the [One notebook per source](../kboat-notes/references/source-note.md#one-notebook-per-source-11) rule identifies as the original.
  - The second is a candidate whose `notebooklm_id` names **no notebook at all**: `kboat-pick`'s candidate predicate does not check the id, so a stale one reaches here, and the listing then fails with a message reporting a `Not found` RPC and going on to suggest a signed-in-account mismatch.
    - That message is not evidence about auth and one candidate is not "NotebookLM cannot be reached at all", so it must not trigger the whole-run fallback above — confirm the id against the account's listing — reading that listing as kboat-notes [restore](../kboat-notes/references/procedures.md#procedure-restore-a-sources-original-into-its-notebook) step 1 says to, against the vault's other stored ids rather than this one alone, since a listing fetched under the wrong signed-in account makes every id read as absent — and report a source whose notebook is gone, which only a human-run reactivation clears (kboat-notes [Procedure: reactivate a source's notebook](../kboat-notes/references/procedures.md#procedure-reactivate-a-sources-notebook)).
  - This mode is the only place in the run that meets such a source: the health sweep needs `reading`, the backfill needs an empty `summary`, and distillation needs a disposition.
  - That is content lost after a clean ingest (kboat-notebook-health opens with what is known about it), not a call that failed, and the degraded judgment reads identically to a healthy one, so it would otherwise leave no trace.
  - Judge either candidate on its `summary`/`topics` like any other unreadable one, and **record it separately** for step 7, saying which of the two it was.
- This mode stays read-only against NotebookLM, so it never restores the missing source: `kboat-notebook-health` acts on what this step reports, adding the original back into the notebook that is still there.

### Step 6: set the picked flag

`kboat-pick set --slugs <slug1>,<slug2>` (the slugs you chose, or fewer) → resets `picked` on every source and sets it on your choices.

- Relay its JSON (`picked`, `missing`, `reset`, `anomalies`); a non-empty `missing` is a defect to report.
- An exit 1 carrying that JSON means `Sources/` could not be read by the time `set` ran, named by the `anomalies` entry under its own name: nothing was set, so report it as step 1 says for the same entry.

### Step 7: report the picks

Report the picks — each with what it matched (the open question, the note by its `name`, or the act-early reason: a security advisory, a release, a best-practice worth adopting now), so the inference is visible and checkable — and that they are read in the Today view of the Sources Base (kboat-notes [Sources Base](../kboat-notes/references/bases.md#sources-base)).

- Report every `anomalies` entry steps 1, 5 and 6 returned, by path, each note among them as a note that could not be read rather than one that was not written.
- Report separately every candidate step 5 found with a notebook that no longer holds its original, and every one whose `notebooklm_id` named no notebook, by slug and by which it was, whether or not it was picked: that report is the whole of this mode's part in the loss, `kboat-notebook-health` has nothing to act on without the first, and nothing but this reaches the second.

This mode never writes the reader's notes.
It reads NotebookLM (the shortlist's fulltext) but never writes to it.
The picks are a spotlight, replaced each run.

## Limitations

- Lexical search only.
  - A source whose `summary`/`topics` are empty (the source guide failed at ingest) is findable only by `title`/`url`.
- Semantic / vector search over `summary` is a future enhancement; today this is keyword overlap.
