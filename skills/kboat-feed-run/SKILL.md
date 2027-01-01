---
name: kboat-feed-run
description: Run one feed-filter pass — `feed-filter run-articles` gathers new entries from registered article sites (forums are the kboat-forum-run skill's), judges each against prompts/selection.md and writes keeps as Feeds/ notes in the Obsidian vault; this skill reads its report, self-heals broken scrape patterns, and writes the run summary. Use for a manual article run, such as healing a scrape site after a scheduled run reported an anomaly (the scheduled run itself is `feed-filter run-scheduled`, with no skill).
---

# feed-filter article run

One pass of the filter: gather unseen entries across every enabled article site, judge each against `prompts/selection.md`, write the keeps into the vault, and record everything processed as seen.
`feed-filter run-articles` does all of that in one process, calling the model only for each verdict; what is left to this skill is reading its report, healing a scrape pattern that stopped matching, and the run summary.
A paused site is not in that set — the gather drops it before any fetch, so it raises no error and appears nowhere in the report's `sites`.
Absence from `sites` is not itself a pause, though: more than one thing keeps a site out of it.
Read the site's `enabled` field off `feed-filter list-sites`; `kboat-manage-feed-sites` is where a paused site comes back on.
Forums are not this run's: `run-articles` skips them, and `kboat-forum-run` is the pass that judges their topics.

Run every `feed-filter` command from the repo root.
The session already has the workspace venv on `PATH` (root [`CLAUDE.md`](../../CLAUDE.md#environment), "Environment"), so call `feed-filter` bare, each command a single Bash call.
The run must be **local** — the vault is the local iCloud Obsidian folder (`OBSIDIAN_VAULT_PATH`), so a cloud run cannot write keeps into it.

## Procedure

### Step 1: Run the pass

Run `feed-filter run-articles` as a background Bash command (`run_in_background: true`), and read its output once the notification that it finished arrives.
A capful of entries, some judged from the fetched page, can outlast a foreground call's timeout, and a pass cut off there has written what it judged without printing its report.

- **Nothing on stdout, exit 1** — the pass failed before it had a report to print, and the `error: …` line on stderr says why.
  - Report the line, or the traceback, verbatim.
    - Where it names the selection criteria (no file at the path it gives), add that the file must be created at that path by copying `prompts/selection.example.md` — never judge with no criteria.
  - The pass writes its log, `packages/feed-filter/logs/run-articles-<epoch>.json`, only once its gather has finished, and fills it in even when it fails partway.
    - Where one is stamped after this pass started, the pass failed partway and the log holds what it wrote: name it.
    - Where none is, the pass failed before judging anything, and nothing was written.
- **A report on stdout** — the exit is 0, or 1 where the report's `stopped` is set.
  - `log` names the file the same report was written to.
  - `stopped` is `null` for a pass that ran to the end; otherwise it says why the pass stopped early: a write failure that will recur, several judgments failing in a row, or every judgment of a pass too small for that failing.
    - Either way every entry not yet written was left unseen, so the next run gathers it again.
  - Each item of `entries` carries:
    - the entry's `site_id` and `url`
    - its `outcome`
    - the judge's `verdict` (`null` where judging failed)
    - the judging `error`
    - `write`, which is set only for the two outcomes below that name it
  - `totals` counts the entries by `outcome`, and adds `cost_usd`, the judging cost of the pass.
  - Each `sites` entry is `{site_id, zero_links, error, unexpected_error, consecutive_failures, persistent}`.
    - `consecutive_failures` is a durable per-site count of consecutive runs whose gather errored, reset to 0 the moment a run succeeds; `persistent` is the CLI's verdict that the failures have gone on long enough, in hours as well as in runs, to escalate.
    - `unexpected_error` means the CLI absorbed an exception it could not classify — the failure did not arrive as a fetch error — and nothing more about whose fault it is (step 3).
    - `persistent` is decided by the CLI, not re-judged here — a stateless run has no memory of prior runs, so the durable counter is what tells you a failure is chronic rather than a one-run blip.
    - A `zero_links` scrape does not count as a failure — it is a pattern that matched nothing, not an outage, and step 2 says how to tell a broken pattern from a one-off and what to do when the run cannot heal it.

Each entry's `outcome` is one of:

- `kept` — written as a `Feeds/` note and recorded seen.
- `walled` — the page was a login wall or paywall rather than the article, so it was written as a note flagged `wall` for a human to read, and recorded seen.
- `dropped` — recorded seen with no note.
- `error_fallback` — judging failed, so it was written as a note whose summary says so, and recorded seen: handed to a human once rather than judged again or lost.
- `locked` — a K-Boat run held the vault longer than the write waits (kboat-vault-conventions "Durability and the vault lock"), so nothing was written or recorded; the holder finishes, so the next run writes it.
- `repeated_key` — the entry's note names each of `write.keys` on more than one line, so nothing was written or recorded (kboat-vault-conventions "The write contract"); it returns on every run until a human deletes the line not meant in the note at `write.path`.
- `write_failed` — the write was refused for a reason that will recur, given in `write.error`, and the pass stopped on it.
- `not_written` — the pass stopped before this entry's disposition was written, so it was left unseen.

### Step 2: Self-heal flagged scrape sites

For each site in `sites` with `zero_links == true`, read [Self-heal flagged scrape sites](references/self-heal.md) and follow it: it says when the run heals the site and when it reports it instead.

### Step 3: Surface errors

For each site in `sites` with a non-null `error`, that site's gather failed; nothing was gathered from it, so it retries naturally next run.

- Two independent fields decide what to write: `unexpected_error` says what **kind** of failure it was, and `persistent` says how hard to **escalate**.
  - **Kind — `unexpected_error == true`**: the CLI could not classify this failure — it did not arrive as a fetch error.
    - That is all the flag asserts: it is usually a feed-filter bug, but a page feeding the parser something it rejects looks the same.
    - So report the `error` **verbatim** with the site id and say it is unclassified, rather than narrating it as an unreachable site; do not diagnose it beyond what the message says.
  - **Escalation** — by design there is no backoff, so the durable `consecutive_failures`/`persistent` fields carry it (both kinds count toward them):
    - **Not `persistent`** (the common case): report the `error` in the summary and move on.
      - A transient failure self-heals; the durable counter resets on the next successful gather, so do not escalate on a single bad run.
      - An `unexpected_error` is worth reporting even on one run, because a failure the CLI could not classify is not self-evidently transient — report it, but still do not escalate it.
    - **`persistent == true`**: the site's gather has errored for `consecutive_failures` consecutive runs (the CLI has already decided this crossed the threshold — do not re-judge it as "transient").
      - Escalate: **flag it as actionable in the run summary** (see Run summary), recommending the two-step investigation below.
        - The CLI never auto-disables — disabling stays your decision, because a persistent failure is as often a recoverable move as a dead site.
        - When it is also an `unexpected_error`, say so and lead with the message: the investigation may end at "this is a bug to fix", but a chronically failing site still needs one.
        1. **Check first for a moved or renamed feed/index URL.**
           - A "persistent" 5xx/4xx is frequently a site migration, not a dead site: e.g. the sibling forum path saw `elixirforum.com` move to the `forum.elixirforum.com` subdomain, its apex serving an unrelated 500 landing page that read as a chronic outage until the URL was updated.
           - An `error` saying the response `is not a feed` names the URL that answered: the feed was usually dropped or moved while the site lives on, often redirecting to its home page, so a `feed-filter discover` of the site is what finds the replacement.
           - If the site moved, pointing it at the new URL restores it with its id and config intact.
           - Name the move as the likely cause in the summary and leave the registry alone — the edit is a hand-edit of local config and belongs to the user (see "Fix a site that moved" in `kboat-manage-feed-sites`).
        2. **Only if the site is truly gone**, disable it with `feed-filter disable-site --site-id <id>` (see the `kboat-manage-feed-sites` skill).
           - A long run of failures is not what establishes that — a moved site and a dead one fail the same way, and disabling here ends the very reports that would prompt the user to look.

## Run summary

Emit a run summary as the run's text output — the pass's durable record beside the report's `log`, and the only channel for operational notices (none become feed notes, which are pages only).
Lead with what is **actionable** — a pass that failed or stopped, a gather `error`, a `heal-site` non-zero exit, a `repeated_key` entry, or a flagged site the run could not heal — and name the offending sites so they can be fixed or paused.
A self-heal is worth surfacing too, but as an informational record (the run repaired the scrape pattern itself), not an action.
Routine keeps and walls need no callout — they land in the `Feeds/` notes you'll see in the Feeds Base, and a no-op run is unremarkable too.
A `persistent == true` site is **always** actionable — the escalation the durable counter exists to trigger, not a judgment call: surface it with the persistent site and whichever of step 3's two branches you took, noting the `error` verbatim when it is an `unexpected_error`.
A manual run sends no desktop notification; an unattended run notifies through `feed-filter run-scheduled` instead, which reads the report itself and uses no skill.

- Pass: `stopped` verbatim when it is set, or the stderr line when the pass printed no report, and the report's `log`.
- Counts: sites gathered, entries judged, and each non-zero `totals` count by outcome, with `cost_usd`.
- Deferred: how many entries were `locked` or `not_written`, which the next run gathers again.
- Needing a human: each `repeated_key` entry by its `write.path` and `write.keys`.
- Self-heal: each site healed, with old → new pattern and how many URLs were re-snapshotted.
- Transient: each flagged site whose re-gather in step 2 matched again, informational only, since the stored pattern still works.
- Unhealed: each flagged site the run did not heal, with what discovery returned and which of step 2's two conditions failed, or the `error` its re-gather in step 2 reported.
  - Where the transport was the one that failed, say the pattern is not one to apply — nothing else marks it, and it is the only thing between the reader and a `heal-site` that overwrites the stored pattern with it.
  - A `zero_links` site with no gather error takes the counter's success branch, so nothing escalates it and it keeps yielding nothing under a clean status.
- Errors: each site with a gather `error` (noting whether it is an `unexpected_error`, its `consecutive_failures`, and whether it is `persistent`), any `write_failed` entry's `write.error`, and any `heal-site` re-scrape failure, with its cause.
