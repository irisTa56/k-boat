# Review note (`Reviews/*.md`)

A review report (`Reviews/YYYY-MM-DD.md`, or [a fixed name](#a-fixed-name-for-the-days-note) while it is the day's own, written by the daily run and by kboat-distill) is a plain Markdown document, not a schema'd note: it sits outside `kboat.schema`, so `kboat-note` never writes it and `kboat-validate` never checks it.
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
date: YYYY-MM-DD
done: false
---
```

- `date` — the day the note is of, which is also its name but where the day's own has [a fixed name](#a-fixed-name-for-the-days-note).
- `done` — whether the note is off the reader's list: no longer the day's own, and with nothing in it left to tick.
  - What hides a note by a property does not see the checkboxes in its body, so the daily run sets it from them ([Checkboxes in the body](#checkboxes-in-the-body)).
  - The reader may tick it too, for a day they want off the list with boxes left unticked, and it stays ticked until something new is added to that note.
  - It is written with the file, since the daily run sets only a `done` that is there.

## A fixed name for the day's note

`KBOAT_LATEST_REVIEW_NAME` names the day's own note, without its `.md`, so that something that opens one fixed file, such as a plugin's folder note, opens the review of the day.
With `Reviews` the day's note is `Reviews/Reviews.md`; unset, it has its date from the start.

- The first write of a day, whether the daily run's or a distillation's, renames the note an earlier day left there to `Reviews/<its date>.md`, and then starts a new one.
- A link to a review always names the date, so one to the day's own leads nowhere until that rename.
  - Clicking it in Obsidian before then makes an empty note of that name, which the rename replaces while it holds nothing but blanks.
- A day has one note: where `Reviews/<today>.md` is there already, as when the name is set partway through a day, the next write of the day gives it the fixed name.
  - One whose `date` is not today keeps its name, and is written to until the day ends.
- The note at the fixed name is not to be made by hand: an empty one has no `date`, and stands in the way.
- Nothing at the fixed name is renamed or written over where one of these holds, and the day's note then has its date for a name, so that no report or distillation waits for a person:
  - `Reviews/<its date>.md` is taken by more than an empty note;
  - it has no `date`, or one that is no day or a later day;
  - it cannot be read, or is no file;
  - `KBOAT_LATEST_REVIEW_NAME` is itself a path, a name ending in `.md`, or a date.
- Each daily run says so among what needs a person, and notifies it, until it is put right:
  - for a name that is taken, move what is worth keeping out of the note that has it, and delete that note;
  - for a `date`, write the day the note is of, or give the note its date for a name;
  - for anything else at the fixed name, such as an empty note, delete it or move it away.
- Before unsetting or changing the variable, rename the note at the fixed name to its date by hand, since nothing looks for it there afterwards.

## Checkboxes in the body

A `- [ ]` marks each line that waits for the reader, so a line without a box is a record that asks for nothing.
A quiz to answer has none, since its grades alone say that it was.

- Ticking one is the reader's own mark that it is dealt with, and does nothing else.
- Two kinds are the exception, and say in their text what they are for:
  - the one that silences a notebook no note references ([The run's report](#the-runs-report));
  - the two of a merge candidate, one for each answer (kboat-distill "Review report").
    - They count as one box here, unticked until exactly one of them is ticked.
- Each `kboat-routine` run whose preconditions hold and that writes its report then sets `done: true` on every review of another day with no unticked box left, one that never had a box included.
  - A review's day is its name, or its `date` where its name is no date.
  - So the day's own review stays on the list whatever it holds, and an older one leaves it at the next run after its last box is ticked.
  - Every task item counts, one the reader wrote included.
  - `done` cleared by hand is set again by the next run where no box is unticked.
  - A review that cannot be read or written, or has no `done`, is left as it is, and so is one at the fixed name whose `date` is no day, or a later one.
- What adds an unticked box to a review the reader has set `done`, a later run or distillation of the same day, sets it back to `false`.
  - A box the reader adds or unticks there does not, so they clear `done` themselves.

## The quizzes

A `## Quizzes` part (`kboat.studio.review`) opens the note, above the reading lists, on a day with a quiz to list ([Offering a quiz](studio.md#offering-a-quiz)):

```markdown
## Quizzes

To drop a quiz and its remaining rounds, tick `quiz_dropped` in its source note.

- [<title>](<the quiz>) — Round 1 ([[Sources/<slug>|source note]])
  - may be wrong, as numbered when checked: [[Sources/QuizErrors/<slug>-5|Question 5]]
```

- The title opens the quiz itself, since a notebook can hold several of one name.
- Under it stands each question that may be wrong and that the reader has not marked `done` ([A question that may be wrong](studio.md#a-question-that-may-be-wrong)).
  - It is a link and not an embed, to keep what gives the answer away out of the review.
- One that could not be checked has a line that says why.
- One that is listed only so that it can be dropped has no round, and a line that says what became of it; why is among what the run's report says needs a person.
- The part holds nothing of its own, neither a box nor what was found, so a later run of the day writes it anew, and takes it out where no quiz is to be listed any more.
  - A run that lists none leaves it as it stands where it did not come to look into the quizzes, or could not read every source note.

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
  - Some of the first is not notified, being no failure of the run, though a later run seldom ends it either, such as a file iCloud evicted, a concept note that does not name its reading, or a repository GitHub no longer shows.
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
- What the ingest did is not in it: `kboat-ingest run-scheduled` runs apart from it all day, notifies its own failures, and leaves its reports in the `ingest-*.json` logs in the same folder.
- A `## Distillation` heading closes it, under which the readings' sections stand.
- No line of it is a `Source:` line, since kboat-distill knows a reading the note holds already by that.
- Where the vault does not take it, it is a `routine-*.md` file beside the logs, and the run notifies.
