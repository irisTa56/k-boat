# Review report (`Reviews/YYYY-MM-DD.md`)

The review is the durable, **user-facing** record of what each distillation wrote, with what in it waits for the reader set apart.
It holds no summary of the reading: a source is reviewed by its quiz (kboat-notes [Studio outputs](../../kboat-notes/references/studio.md)).
`kboat-distill` writes it (`kboat.distill.review`), and a day on which no source or book was distilled gets no section; what is operational stays out of it, in the [run summary](../SKILL.md#step-2-report) or the [daily run's report](../../kboat-notes/references/review-note.md#the-runs-report) above the sections.

The day's file can have [a fixed name](../../kboat-notes/references/review-note.md#a-fixed-name-for-the-days-note) while the day lasts, and opens with the frontmatter block of kboat-notes [Review note](../../kboat-notes/references/review-note.md#review-note-reviewsmd), written once.
A section added later sets its `done` back to `false` where the section has a box to tick.
Each pass over a source or book adds a section of its own at the end, carrying what that pass did, and leaves the earlier ones as they stand.
Where the day's file already holds a section of the same reading, the new one is added all the same and the run's `warnings` say so.

```markdown
### {title}

Source: [[Sources/<slug>|source note]] (for a Kindle book: [[Kindles/<asin>|kindle note]])

![[<slug>.png]]

> [!info]- Basic Memory Report
> - `created:` new concept notes.
> - `appended-to:` existing concept notes that grew, each with a `（…）` note of what was added.
> - `related in KB:` existing concepts this reading connects to in a way worth noticing, each with a `（…）` note of how.
> - `kept from dialogue:` `#dialogue` claims written as the dialogue stated them.
> - `skipped (dup of):` claims dropped as duplicates.
> - `uncreated:` what no note was made of: a concept too vague or broad, one the reading only touched on, a dialogue's claim that could be neither confirmed nor corrected, or a note whose write did not land.

#### To check

- [ ] `corrected from dialogue:` a claim written after an error of the dialogue was fixed, with what changed, so that the reader can audit it.
- `merge candidate:` a pair of concept notes that may be about one concept.
  - [ ] merge
  - [ ] keep separate
```

The infographic is left out where the vault was given none.
The Basic Memory Report is folded, being a record that asks nothing of the reader.
In it each key holds one line, its items separated by `; `, or `none`.
Under `#### To check` each item has a line of its own, with a box or, for a `merge candidate:`, a box for each answer, and the subsection is left out where there is none (kboat-notes [Checkboxes in the body](../../kboat-notes/references/review-note.md#checkboxes-in-the-body)).
The phrases are in the language of the source note's `summary`, and names of notes stay as they are, as plain text and never `[[wikilinks]]`: the concept notes are in another root, where a link from `Reviews/` cannot resolve.

The reader answers a `merge candidate:` by ticking one of its boxes:

- `merge` has the next `kboat-curate` they start propose the merge, whichever day's review it stands in, and a `- merged YYYY-MM-DD` line goes below the boxes once it is made;
- `keep separate` leaves the two notes as they are, and the line stays as the record of that.
  - No distillation reads it, so a later one can name the same pair again.

With neither ticked, or both, the candidate still waits.
The reader may add words after an answer, or lines of their own anywhere below the candidate but for a heading: the tick is read all the same.

The marks are fixed literals, as the keys are:

- after an item of `appended-to:`, set off by an em dash:
  - `provenance only` where the note gained this reading's provenance line and no claim;
  - `no claim added` where it gained neither, such as a relation alone;
  - `opening revised` where the prose above its claims was rewritten;
- after an item of `skipped (dup of):`, `already written by an earlier pass` for a claim an earlier pass over this same reading wrote;
- after an item of `uncreated:`, `create not made` or `append not made` for a write that did not land, which keeps the source ripe.
