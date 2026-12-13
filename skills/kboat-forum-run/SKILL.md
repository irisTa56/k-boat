---
name: kboat-forum-run
description: Run one forum-filter pass — `feed-filter run-forum` gathers Rule-A and Rule-B candidates from registered Discourse forums, judges each against prompts/selection.md, writes keeps as Feeds/ notes in the Obsidian vault and advances each topic's poll counter; this skill reads its report and writes the run summary. Use for the scheduled forum routine or a manual forum run.
---

# feed-filter forum periodic run

One pass of the forum filter: gather due Rule-A and Rule-B candidates across every enabled Discourse forum site, judge each against `prompts/selection.md`, write the keeps into the vault, and advance each topic's poll counter.
`feed-filter run-forum` does all of that in one process, calling the model only for each verdict; what is left to this skill is reading its report and the run summary.
A paused site is not in that set — the gather drops it before any fetch, so it raises no error and appears nowhere in the report's `sites`.
Absence from `sites` is not itself a pause, though: more than one thing keeps a site out of it.
Read the site's `enabled` field off `feed-filter list-sites`; `kboat-manage-feed-sites` is where a paused site comes back on.
Article sites are not this run's: `run-forum` skips them, and `kboat-feed-run` is the pass that judges their entries.

Run every `feed-filter` command from the repo root.
The session already has the workspace venv on `PATH` (root [`CLAUDE.md`](../../CLAUDE.md#environment), "Environment"), so call `feed-filter` bare, each command a single Bash call.
The routine must run **locally** — the vault is the local iCloud Obsidian folder (`OBSIDIAN_VAULT_PATH`), so a cloud run cannot write keeps into it.

## Procedure

### Step 1: Run the pass

Run `feed-filter run-forum` as a background Bash command (`run_in_background: true`), and read its output once the notification that it finished arrives.
A capful of candidates, some judged from the fetched topic page, can outlast a foreground call's timeout, and a pass cut off there has written what it judged without printing its report.

- **Nothing on stdout, exit 1** — the pass failed before it had a report to print, and the `error: …` line on stderr says why.
  - Where it names the vault (unset, absent, or refused) or the selection criteria (no file at the path it gives), nothing was judged: report the line and stop.
    - For missing criteria, report that the file must be created at that path by copying `prompts/selection.example.md` — never judge with no criteria.
  - Any other line, or a traceback, may have come after some candidates were written: report it verbatim, and name the newest `run-forum-*.json` under `packages/feed-filter/logs/`, which holds whatever the pass recorded before it failed.
- **A report on stdout** — the exit is 0, or 1 where the report's `stopped` is set.
  - The report is `{complete, log, stopped, entries, polls_finalized, sites, discourse_fetches, totals}`, and `log` is the file the same report was written to.
  - `stopped` is `null` for a pass that ran to the end; otherwise it says why the pass stopped early: a write failure that will recur, or several judgments failing in a row.
    - Either way every candidate not yet written was left unrecorded, and its topic was not advanced, so the next run gathers it again.
  - Each item of `entries` is one judgment — a Rule-A topic's opening post, or one Rule-B trigger post — and carries `site_id`, `rule`, `topic_id`, `post_id` (`null` for Rule A), `topic_url`, its `outcome`, the judge's `verdict` (`{keep, title, summary, reason}`, or `null` where judging failed), the judging `error`, and `write`, which is set only for the two outcomes below that name it.
  - `polls_finalized` counts the topics whose poll counter the pass advanced: each polled topic none of whose judgments was left unwritten.
    - Any other due topic re-polls next run — the global cap cut it, its gather did not complete, or one of its judgments was not written — and the report does not tell these apart, so report the count rather than inventing a breakdown.
  - `discourse_fetches` is the count of Discourse HTTP calls the gather made, a coarse politeness metric; it does not include the judges' fetches of a topic page.
  - `totals` counts the entries by `outcome`, and adds `cost_usd`, the judging cost of the pass.
  - Each `sites` entry is `{site_id, zero_links, error, unexpected_error, consecutive_failures, persistent}`.
    - `zero_links` means the forum's `latest.rss` answered, yet listed no topic (step 2).
      - A quiet run is not this: `latest.rss` still lists the forum's newest topics when none of them is new.
    - A site with a non-null `error` may still have produced entries: the gather contains a failure to the smallest unit it can, so a partly-failed site is the normal case, not an anomaly (step 2).
    - `unexpected_error` means the CLI absorbed an exception it could not classify — the failure did not arrive as a fetch error — and nothing more about whose fault it is (step 2).
    - `consecutive_failures` counts consecutive runs the site's Rule-A admission returned no reachability verdict — every discovery feed failed, or the admission raised and so returned none at all.
      - The count tracks that and nothing else, so a Rule-B gather failure never moves it however many runs it repeats on.
    - `persistent` is decided by the CLI and never re-judged here — a stateless run has no memory of prior runs, so the durable counter is what tells you a failure is chronic rather than a one-run blip.

Each entry's `outcome` is one of:

- `kept` — written as a `Feeds/` note and recorded.
  - A topic kept under both rules has one note, which the second write updates.
- `dropped` — recorded with no note.
- `error_fallback` — judging failed, so it was written as a note whose summary says so, and recorded: handed to a human once rather than judged again or lost.
- `locked` — a K-Boat run held the vault longer than the write waits (kboat-vault-conventions "Durability and the vault lock"), so nothing was written or recorded; the holder finishes, so the next run writes it.
- `repeated_key` — the topic's note names each of `write.keys` on more than one line, so nothing was written or recorded (kboat-vault-conventions "The write contract"); it returns on every run until a human deletes the line not meant in the note at `write.path`.
- `write_failed` — the write was refused for a reason that will recur, given in `write.error`, and the pass stopped on it.
- `not_written` — the pass stopped before this judgment's disposition was written, so it was left unrecorded.

### Step 2: Surface errors

For each site in `sites` with a non-null `error` or with `zero_links == true`, read [Surface errors](references/surface-errors.md) and follow it: it says what to report about the site, and when the site is actionable.

## Run summary

Emit a run summary as the run's text output — the pass's durable record beside the report's `log`.
Lead with what is **actionable** and name the offending sites: a pass that failed or stopped, a `repeated_key` entry, or a `persistent` or `zero_links` site (step 2).
A gather `error` on its own is reported, not led with.
Routine keeps need no callout — they land in the `Feeds/` notes you'll see in the Feeds Base, and a no-op run is unremarkable too.
A `persistent == true` site is **always** actionable — the escalation the durable counter exists to trigger, not a judgment call: surface it with the persistent site and whichever of step 2's two branches you took, noting the `error` verbatim when it is an `unexpected_error`.
Whether to escalate this summary to a desktop notification is the unattended routine's concern — it owns the notification's fixed-string set; a manual run just reads the summary.

- Pass: `stopped` verbatim when it is set, or the stderr line when the pass printed no report, and the report's `log`.
- Counts: sites gathered, topics with Rule-A judgments, topics with Rule-B judgments, each non-zero `totals` count by outcome with `cost_usd`, and `discourse_fetches`.
- Poll advances: `polls_finalized`.
- Deferred: how many judgments were `locked` or `not_written`, which the next run gathers again.
- Needing a human: each `repeated_key` entry by its `write.path` and `write.keys`.
- Zero admission: each `zero_links` site, with the moved-URL check step 2 recommends.
- Errors: each site with a gather `error` (noting whether it is an `unexpected_error`, its `consecutive_failures`, and whether it is `persistent`), and any `write_failed` entry's `write.error`.
