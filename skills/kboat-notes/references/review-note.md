# Review note (`Reviews/*.md`)

A review report (`Reviews/YYYY-MM-DD.md`, written by the daily run and by kboat-distill) is a plain Markdown document, not a schema'd note: it sits outside `kboat.schema`, so `kboat-note` never writes it and `kboat-validate` never checks it.
It holds the report of the day's `kboat-routine` run ([The run's report](#the-runs-report)), and below it a section for each reading distilled that day (kboat-distill "Review report").
It carries only a small frontmatter block, written once when the first of the two creates the file, to drive the read-tracking [Review Base](bases.md#review-base):

```yaml
---
type: review
date: <YYYY-MM-DD>
read: false
---
```

- `type: review` — the Base filter key, parallel to `source`/`kindle`/`repo`.
  - It is also what keeps a report *in* the Base: the Base's top filter is `type == "review"`, so a report written without this block drops out of the Base entirely (not just the `read` column) — which is why the block is mandatory, see kboat-distill "Review report".
- `date` — the run date, the same value as the filename; the Base's sort key (the filename is already a date, so date and filename order are identical, but a typed property is the explicit, robust key).
- `read` — the **human's** read-tracking flag, the always-present boolean here.
  - The routine writes it `false` when it creates the file and never reads or rewrites it — what comes later goes below the block; you toggle it (inline in the Base or in the note) once you have read the report.
  - It is always present so the Base can filter `read != true` for an unread view, the same always-present-boolean rule the other Bases follow.

## The run's report

`kboat-routine` (`kboat.routine.report`) puts one `## Run HH:MM` part above all else in the note, on every day, a day with nothing distilled included.
A run that was stopped or failed itself writes none, so its absence is no sign that no run was started: see the `routine-*.json` logs under `~/.k-boat/logs/`.

- It opens with what needs a person, each with the skill that says what to do, and then what was left as designed or to the next run.
  - A command beside one only takes the same thing again, so the reason has to be cleared first.
  - There is none where nothing is left to take again, or where a second run would hide what the first one found.
- The phases follow, each with how it ended, what it did, why a model judged so of what it wrote, restored or picked, and its log, then the warnings and every model call by its session id.
  - The phases and the model calls are each folded in a callout, so that the readings below are near at hand.
  - The warnings stay open, and hold what is for a person to look at though nothing notifies it, such as a note that breaks the schema, a notebook no note references, or the backlog's counts that are not zero.
  - A notebook no note references is a checkbox, for one made outside K-Boat: ticking it keeps that notebook out of the warnings of every later run, and an unticked one is listed again each day.
    - The tick is kept nowhere but in the reviews, so the notebook is listed again once none of them holds a tick for it.
    - Any review counts, whichever day's, and one that cannot be read is warned of, since a notebook ticked in it is listed again.
    - The count in the folded phases holds the ticked ones too.
  - Why the daily pick passed a source over, and the interests it read, are in its log alone.
- A `## Distillation` heading closes it, under which the readings' sections stand.
- No line of it is a level-three heading or a `Source:` line, since a section of kboat-distill's opens with those, and it knows a reading the note holds already by the second.
- Where the vault does not take it, it is a `routine-*.md` file beside the logs, and the run notifies.
