# Studio outputs

What K-Boat makes with NotebookLM's Studio, the part of a notebook that generates material from its sources: a quiz and an infographic.

A source marked `distill` is reviewed by answering a quiz in its notebook, three times over about a month.
NotebookLM makes the quiz and grades it, the reader answers it there, and the routine offers it when it is due and reads the result.
The infographic is for taking in the whole at a glance, and is no part of the review.

A Kindle book has no notebook, so it has neither.

## Making the quiz

The routine's `studio` phase (`kboat-studio run`), which runs before the distillation, makes one for each source that is `distill && !dismiss && !blocked`, holds a notebook, and has neither a `distilled_in` nor a `quiz_id`.
So the first quiz is offered on the morning `filed_date` is stamped, not after the cooldown.

- It draws on everything the notebook holds, saved dialogues included, and is in the account's output language, which the note's `summary` is in too.
  - So none is made where the notebook does not show the original, and the next run looks again.
- It is of the smaller size NotebookLM offers, with every type of question.
- `quiz_id` is written as soon as NotebookLM accepts the request, since the id is the finished quiz's own.
  - Where the request fails, the field stays empty and the next run asks again.
    - One that failed in a way no later run clears, such as an answer in a new shape, notifies.
  - A source is not distilled by the routine before it has its quiz, whatever kept the quiz from being made, and each run notifies of one that is ripe and has none.
    - Why the request failed decides nothing here, since a failure cannot be told for sure to last and a discarded notebook cannot be had back.
  - A quiz that a later run finds to have failed is asked for again there and then, whether or not the source is distilled by then, and the report warns of it each time.
    - Where that request fails too, or the quiz made in its place does, it is among what needs a person, since dropping it is what lets the notebook go.
  - The notebook of a source distilled with no `quiz_id`, which only a person has done, goes as if there were no quizzes.
- The notebook's chat persona is set again first ([Procedure: set the notebook chat persona](procedures.md#procedure-set-the-notebook-chat-persona)), so that an older notebook answers a question about the quiz in the quiz's language too.

## The infographic

- One is asked for right after a source's first quiz, in the same language, and never again: a source without one lacks nothing the review needs.
- The distillation saves the newest finished one as `Infographics/<slug>.png`, as NotebookLM made it, and shows it open in the source's review section.
  - The reader may so see it before a later round it gives an answer of, which is accepted: below the day's quizzes, it is at least not met on the way to one.
- It is fetched once the model has judged the reading, so that one asked for in the same run may be finished by then.
- Whatever goes wrong with it holds nothing back, and is a warning of the run.
  - One still unfinished by then, or failed, is such a warning, and the vault gets none.
    - The reader can still save an unfinished one from the notebook, once it is finished and while the notebook stands.
  - A notebook that holds none at all is no warning.

## Checking the quiz for errors

NotebookLM can take a wrong answer for right, or say something false in explaining one, and a reader who is there to learn is the last to notice.
So the daily run has a model look for that in each quiz it offers, once for each quiz, against the texts the notebook holds and what is known beside them.

A question is at fault only where a reader, taking its text, options, rationales and hint together, comes to one of two harms:

- understanding the article, they give another answer than the one the quiz accepts;
- believing the quiz, they are wrong afterwards about what the question is there to teach.

Each sentence is taken for the point it makes in the question: where that point is true, an exception to its wording, an example that does not quite fit, or something more that could be read into it is no fault.
A false alarm costs the reader the time to look into it and gives part of the answer away, so such inexactness goes untold.

How the daily run makes the check and tells of it:

- It waits some minutes for a quiz it has just asked for, so that the first offer comes with what was found.
  - One that failed by then is not offered, and the next run asks for another ([Making the quiz](#making-the-quiz)).
  - One that is not ready by then, or could not be checked, as where the notebook no longer holds the original, is offered with the reason, and the next run that offers it checks it.
- Each question at fault gets a note of its own ([A question that may be wrong](#a-question-that-may-be-wrong)).
- Once those are written, the day of the check goes into the source note's `quiz_checked_date`, so that a quiz counts as checked only where the vault holds what was found.
  - Where the vault takes either not, the quiz is offered as one not checked, and the next run that offers it checks it.
  - `kboat-studio run` by hand checks none (`--check` is the daily run's), since what it prints would give answers away.
  - A quiz made anew is checked anew, and one the reader changed after its check is not.
- What the check says is a model's word too, so it changes nothing in the quiz or in how a round is completed.
  - A question whose accepted answer is wrong keeps the round from being completed by the right one: hide it in the quiz, and it no longer counts.

### A question that may be wrong

`Sources/QuizErrors/<slug>-<n>.md` says what the check found in question `<n>` of the quiz of the source at `<slug>`.
Like a review, it is a plain Markdown document outside `kboat.schema`.

```markdown
---
done: false
---

<the source's title> ([[Sources/<slug>|source note]])

Question <n>, as numbered when checked: <the question's text>

> [!warning]- Why (gives the answer away)
> - <what is wrong with it>

Where the answer the quiz accepts is the wrong one, hide the question in the quiz, and it no longer counts.
```

- It gives the question's text because the quiz numbers its questions anew once one is hidden, and `<n>` does not follow.
- What is wrong is folded, so that the reader can see which question is meant before they answer it.
- `done` is the reader's, ticked once they have dealt with it. Until then every review that lists the quiz links to the note ([The quizzes](review-note.md#the-quizzes)).
- The notes last as long as the quiz: whatever clears `quiz_id` deletes them with it, since they tell of nothing the reader can still open.
- Another check of the source's quiz replaces them all.
- The folder is made with the first of them.

## The three rounds

| Round | Due |
| --- | --- |
| 1 | once the quiz is made |
| 2 | 6 days after round 1 is complete |
| 3 | 24 days after round 2 is complete |

Each round is the same quiz.
A round counts from the day the one before it was completed, so a late answer moves the later rounds rather than crowding them.

- **A round is complete** on the day the latest grade of every question is `correct`, counting only the attempts finished since the round was due.
  - So answering the missed questions again completes it, and an attempt made before the round was due counts for nothing.
  - `incorrect`, `incomplete` (a short answer that is right in part) and `skipped` are not `correct`.
  - A grade the reader gave their own short answer counts as NotebookLM's does.
  - A question the reader hid in the quiz is left out.
- The day each round was completed goes into the note's `quiz_completed_dates`, in order, so the number of them says which round is next and the last says when.
  - What NotebookLM keeps of the attempts is read for a round that is due alone, so a round once completed stands, whatever becomes of them.
  - Dates that cannot be read end in `broke` ([What a run asks of a person](#what-a-run-asks-of-a-person)).
- **A quiz whose attempts cannot be read** is neither complete nor unanswered: its notebook stays, and the run reports it for a person.
  - NotebookLM documents no format for them, so a change on its side ends there rather than in a discard.
  - The same goes for a quiz or a notebook that is no longer there.
  - Where the connection or the login failed, or NotebookLM reported a failure of its own or refused for the rate of requests, it is left to the next run.

A question that comes up while answering goes to the notebook's chat, where the quiz's own button for an explanation also puts it.
The distillation reads that chat, so what is asked in round 1 usually reaches the concept notes, and what is asked after the distillation does not.

## Offering a quiz

Until a quiz's round is complete or the reader drops the quiz, every run lists it in the day's review ([The quizzes](review-note.md#the-quizzes)) where one of these holds:

- its round is due
- its attempts could not be read
- it failed and could not be made again
- it met an error no later run clears

One that NotebookLM did not answer for this once is left out that day, and listed again by the next run.
Of these, one whose attempts could not be read and one that met such an error notify ([What a run asks of a person](#what-a-run-asks-of-a-person)).

- A source whose disposition changed to one without `distill` has its quiz offered no more.
- **Dropping a quiz** is ticking `quiz_dropped` on the source note, which a source has from when its quiz is made.
  - It ends all the rounds left, from the next run on.
  - It holds for that quiz alone, since it is set back to `false` with it.
  - There is no time limit: a quiz never answered is offered until it is dropped.

## When the notebook goes

A source with a `quiz_id` keeps its notebook past its distillation.
The `studio` phase discards it once `distilled_in` is on the note and either round 3 is complete or the quiz was dropped, unless the source is `keep`.
`quiz_id`, `quiz_completed_dates` and `quiz_checked_date` are cleared with the notebook, `quiz_dropped` is set back to `false`, and the notes in `Sources/QuizErrors/` are deleted, so a `keep` source has them for as long as its notebook, and once `keep` is taken off the next run discards it.

## What a run asks of a person

The keys of `kboat-studio run`'s report are in its module's docstring (`kboat.studio.__main__`), and `kboat.routine.verdict` decides which endings notify.

- **`unread`** — open the notebook at the note's `notebooklm_url`.
  - Where the quiz or the notebook is gone, drop the quiz: a distilled source's ids are then cleared off its note, unless it is `keep`, and one not distilled yet whose notebook is gone is told of when it is to be.
  - Where the quiz is there and shows its answers, NotebookLM changed how it keeps them, and `kboat.studio.record` has to follow. Until it does, dropping the quiz is the one way to let the notebook go.
- **`not_made` with a `quiz_id`** — the quiz failed, and so did having another made, for the `reason` given. The next run tries again; where the reason stays the same, clear it or drop the quiz.
- **`awaiting_quiz`, of the distillation** — the source is ripe and has no quiz, for the `reason` this phase gives.
  - Where that is `retry` or `not_made` for something passing, the next run asks for the quiz again.
  - Where the notebook does not show the original, that has an entry of its own, the next.
  - Where no quiz can be made of it at all, `kboat-distill source <slug>` distils it without one, for good: it discards the notebook unless the source is `keep`.
- **A `notebook` whose `state` is `lost`, `ambiguous` or `gone`** — the notebook does not show the original, which kept the quiz from being made or checked.
  - [How a check or a restore ends](procedures.md#how-a-check-or-a-restore-ends) says what each is owed. Once the original is back, the next run makes the quiz or checks it.
- **`broke`** — clear what `reason` names before anything runs again: a quiz may have been made whose id the note did not take, and each further run leaves one more in the notebook.
  - Where the reason cannot be cleared, drop the quiz the report lists, if it lists one.
  - A quiz left over that way holds nothing, and can be deleted in the notebook.
- **`stopped`** — NotebookLM did not open, most often for its login, which `mise run nblm:login` renews.
- **`anomalies`** — a note that could not be read.
- **A notebook `discarded` with a `reason`** — it is gone and the note still names it. Where another run held the vault, the next run clears it off the note; otherwise clear `notebooklm_id` and what is left of the quiz as [Procedure: discard a source's notebook](procedures.md#procedure-discard-a-sources-notebook) does in its last two steps.
