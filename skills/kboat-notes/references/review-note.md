# Review note (`Reviews/*.md`)

A review report (`Reviews/YYYY-MM-DD.md`, written by the daily run and by kboat-distill) is a plain Markdown document, not a schema'd note: it sits outside `kboat.schema`, so `kboat-note` never writes it and `kboat-validate` never checks it.
It holds the quizzes to answer ([The quizzes](#the-quizzes)), below them the report of the day's `kboat-routine` run ([The run's report](#the-runs-report)), and last a section for each reading distilled that day (kboat-distill "Review report").
It carries only a small frontmatter block, written once when the first of the two creates the file, to drive the [Review Base](bases.md#review-base):

```yaml
---
type: review
date: <YYYY-MM-DD>
done: false
---
```

- `type: review` — the Base filter key, parallel to `source`/`kindle`/`repo`.
  - It is also what keeps a report *in* the Base: the Base's top filter is `type == "review"`, so a report written without this block drops out of the Base entirely (not just the `done` column) — which is why the block is mandatory, see kboat-distill "Review report".
- `date` — the run date, the same value as the filename; the Base's sort key (the filename is already a date, so date and filename order are identical, but a typed property is the explicit, robust key).
- `done` — whether the note is off the reader's list: no longer the day's own, and with nothing in it left to tick. The always-present boolean here.
  - A Base cannot see the checkboxes in a note's body, so the daily run sets it from them ([Checkboxes in the body](#checkboxes-in-the-body)).
  - The reader may tick it too, for a day they want off the list with boxes left unticked, and it stays ticked until something new is added to that note.
  - It is always present so the Base can filter `done != true`, the same always-present-boolean rule the other Bases follow.

## Checkboxes in the body

A `- [ ]` marks each line that waits for the reader, so a line without a box is a record that asks for nothing.
A quiz to answer has none, since its grades alone say that it was.

- Ticking one is the reader's own mark that it is dealt with, and does nothing else.
- Two boxes are the exception, and each says in its text what it is for:
  - one that drops a quiz ([Offering a quiz](studio.md#offering-a-quiz));
  - one that silences a notebook no note references ([The run's report](#the-runs-report)).
- Each `kboat-routine` run whose preconditions hold and that writes its report then sets `done: true` on every review of another day with no unticked box left, one that never had a box included.
  - So the day's own review stays on the list whatever it holds, and an older one leaves it at the next run after its last box is ticked.
  - Every task item counts, one the reader wrote included, but for the box that drops a quiz, since a quiz the reader goes on with leaves it unticked.
  - `done` cleared by hand is set again by the next run where no box is unticked.
  - A review that cannot be read or written, or has no `done`, is left as it is.
- What adds an unticked box to a review the reader has set `done`, a later run or distillation of the same day, sets it back to `false`.
  - A box the reader adds or unticks there does not, so they clear `done` themselves.

## The quizzes

A `## Quizzes` part (`kboat.studio.review`) stands above the run's report on a day with a quiz to list ([Offering a quiz](studio.md#offering-a-quiz)).

- Each has a level-three heading with its title, linked so that it opens the quiz itself, and its round, since a notebook can hold several of one name.
- Under it stands the box that drops it.
- On the day of its check for errors ([Checking the quiz for errors](studio.md#checking-the-quiz-for-errors)), each question that may be wrong follows under a level-four heading with its number.
  - A checkbox gives the question's text, to be known before answering, since the quiz numbers its questions anew once one is hidden.
  - What is wrong with it is folded in a callout right below, since that gives the answer away.
- One that could not be checked has a line that says why.
- One that is listed only so that it can be dropped has no round in its heading, and a line that says what became of it; why is among what the run's report says needs a person.

## The run's report

`kboat-routine` (`kboat.routine.report`) puts one `## Run HH:MM` part above what the note already held, on every day, a day with nothing distilled included.
A run that was stopped or failed itself writes none, so its absence is no sign that no run was started: see the `routine-*.json` logs under `~/.k-boat/logs/`.

- It opens with what needs a person, each a checkbox with the skill that says what to do, and then what was left as designed or to the next run.
  - Some of the first is not notified, being no failure of the run, though a later run seldom ends it either, such as a blocked source, a page captured again after it was dismissed or distilled, or a repository GitHub no longer shows.
  - A command beside one only takes the same thing again, so the reason has to be cleared first.
    - Beside a notebook that lost its original, it is the command that adds the original back, with nothing to clear first.
  - There is none where nothing is left to take again, or where a second run would hide what the first one found.
- The phases follow, each with how it ended, what it did, why a model judged so of what it wrote or picked, and its log, then the warnings and every model call by its session id.
  - The phases and the model calls are each folded in a callout, so that the readings below are near at hand.
  - The warnings stay open, each a checkbox, and hold what is for a person to look at though nothing notifies it, such as a note that breaks the schema or a notebook no note references.
    - The backlog's counts that are not zero close them without a box, since they take in what the next run clears, and one that waits for a person, or is over the limit the run sets it, is among what needs a person.
  - The box of a notebook no note references is for one made outside K-Boat: ticking it keeps that notebook out of the warnings of every later run, and an unticked one is listed again each day.
    - The tick is kept nowhere but in the reviews, so the notebook is listed again once none of them holds a tick for it.
    - Any review counts, whichever day's, and one that cannot be read is warned of, since a notebook ticked in it is listed again.
    - The count in the folded phases holds the ticked ones too.
  - Why the daily pick passed a source over, and the interests it read, are in its log alone.
- A `## Distillation` heading closes it, under which the readings' sections stand.
- No line of it is a `Source:` line, since kboat-distill knows a reading the note holds already by that.
- Where the vault does not take it, it is a `routine-*.md` file beside the logs, and the run notifies.
