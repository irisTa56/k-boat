# Review note (`Reviews/*.md`)

A review report (`Reviews/YYYY-MM-DD.md`, written by the daily run and by kboat-distill) is a plain Markdown document, not a schema'd note: it sits outside `kboat.schema`, so `kboat-note` never writes it and `kboat-validate` never checks it.
It is the one note to open each day, and holds, from the top:

- the quizzes to answer ([The quizzes](#the-quizzes));
- the lists to read from ([The reading lists](#the-reading-lists));
- the report of the day's `kboat-routine` run ([The run's report](#the-runs-report));
- a section for each reading distilled that day (kboat-distill "Review report").

The list of the reviews is the `Reviews/` folder itself.
Leaving the finished ones out of it is for a file-list plugin that hides notes by a property, set to hide `done: true`; without one they stay listed.

It carries only a small frontmatter block, written once when the first of the two creates the file:

```yaml
---
done: false
---
```

- `done` — whether the note is off the reader's list: no longer the day's own, and with nothing in it left to tick.
  - What hides a note by a property does not see the checkboxes in its body, so the daily run sets it from them ([Checkboxes in the body](#checkboxes-in-the-body)).
  - The reader may tick it too, for a day they want off the list with boxes left unticked, and it stays ticked until something new is added to that note.
  - It is written with the file, since the daily run sets only a `done` that is there.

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

A `## Quizzes` part (`kboat.studio.review`) opens the note, above the reading lists, on a day with a quiz to list ([Offering a quiz](studio.md#offering-a-quiz)).

- Each has a level-three heading with its title, linked so that it opens the quiz itself, and its round, since a notebook can hold several of one name.
- Under it stands the box that drops it.
- On the day of its check for errors ([Checking the quiz for errors](studio.md#checking-the-quiz-for-errors)), each question that may be wrong follows under a level-four heading with its number.
  - A checkbox gives the question's text, to be known before answering, since the quiz numbers its questions anew once one is hidden.
  - What is wrong with it is folded in a callout right below, since that gives the answer away.
- One that could not be checked has a line that says why.
- One that is listed only so that it can be dropped has no round in its heading, and a line that says what became of it; why is among what the run's report says needs a person.
- A note holds one part, and each quiz once in it, known by the id in the box that drops it. A later run of the day brings the part up to date:
  - A quiz it lists that the part holds has its round and what is said of its state written anew, and what another check found added below the box. All else there stays, the ticks included.
  - One the part does not hold goes to its top.
  - One that failed and had another made in its place says so.
  - One it no longer lists for another reason, such as one answered since, stays as it was, so that what was found in it is still told.

## The reading lists

A `## Reading` part (`kboat.routine.report`) embeds the Feeds, Sources and Kindle Bases, so that the day's note is where the reader starts from:

```markdown
## Reading

![[Feeds.base]]

![[Sources.base]]

![[Kindles.base]]
```

- It stands below the quizzes and above every run, since the readings below the runs are long enough to bury it.
- No view is named, so each shows the first view of its Base, whichever the reader has put there.
- A note holds one: a later run of the day leaves the part as it stands, whatever the reader made of it, and writes it only where its heading is gone.
- Every daily run that writes its report puts it, one stopped by its preconditions included, and a distillation alone does not.
  - So a review that a distillation made has none until a daily run writes to it.
  - The copy of a report kept beside the logs has none, since nothing there shows a Base.
- An embedded Base shows what the vault holds now and not on that day, so an older review shows the same lists, and it is left there.

## The run's report

`kboat-routine` (`kboat.routine.report`) puts one `## Run HH:MM` part right below the reading lists, above the day's earlier runs, on every day, a day with nothing distilled included.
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
