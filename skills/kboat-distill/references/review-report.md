# Review report (`Reviews/YYYY-MM-DD.md`)

The review is the durable, **user-facing** record of what each distillation taught — read for memory consolidation, not a run log.
`kboat-distill` writes it (`kboat.distill.review`), and a day on which no source or book was distilled gets no section; what is operational stays out of it, in the [run summary](../SKILL.md#step-2-report) or the [daily run's report](../../kboat-notes/references/review-note.md#the-runs-report) above the sections.

The day's file opens with the frontmatter block of kboat-notes [Review note](../../kboat-notes/references/review-note.md#review-note-reviewsmd), written once.
A section added later sets its `done` back to `false`, since the section has a box to tick.
Each pass over a source or book adds a section of its own at the end, carrying what that pass did, and leaves the earlier ones as they stand.
Where the day's file already holds a section of the same reading, the new one is added all the same and the run's `warnings` say so.

```markdown
### {title}

Source: <url> (for a Kindle book: ASIN:<asin>)

#### Summary

- the few points most worth remembering rather than all the original covers, with what makes one point joined in one bullet, though never what the source states with what only a dialogue added
- one point to a bullet, each legible on its own: the original's key points, what the dialogues added, and **what the reader was after** — the questions they raised and the points they doubted
- a question or doubt the source itself answers is told in the bullet that gives the source's point, not in one of its own, and takes no `#dialogue`
- a point the source does not itself state ends in `#dialogue`
- what the source note's `summary` says already is not repeated

#### Basic Memory Report

- `created:` new concept notes.
- `appended-to:` existing concept notes that grew, each with a `（…）` note of what was added.
- `related in KB:` existing concepts this reading connects to in a way worth noticing, each with a `（…）` note of how.
- `kept from dialogue:` `#dialogue` claims written as the dialogue stated them.
- `skipped (dup of):` claims dropped as duplicates.

#### To check

- [ ] `summary:` the points above, for the reader to tick once read.
- [ ] `corrected from dialogue:` a claim written after an error of the dialogue was fixed, with what changed, so that the reader can audit it.
- [ ] `uncreated candidate:` what no note was made of: a concept too vague or broad, one the reading only touched on, a dialogue's claim that could be neither confirmed nor corrected, or a note whose write did not land.
- [ ] `merge candidate:` a pair for `kboat-curate`.
```

Under `#### Basic Memory Report` each key holds one line, its items separated by `; `, or `none`.
Under `#### To check` each item has a line and a box of its own (kboat-notes [Checkboxes in the body](../../kboat-notes/references/review-note.md#checkboxes-in-the-body)), and a key with no item has no line.
The Summary and the phrases are in the language of the source note's `summary`, and names of notes stay as they are, as plain text and never `[[wikilinks]]`: the concept notes are in another root, where a link from `Reviews/` cannot resolve.

The marks are fixed literals, as the keys are:

- after an item of `appended-to:`, set off by an em dash:
  - `provenance only` where the note gained this reading's provenance line and no claim;
  - `no claim added` where it gained neither, such as a relation alone;
  - `opening revised` where the prose above its claims was rewritten;
- after an item of `skipped (dup of):`, `already written by an earlier pass` for a claim an earlier pass over this same reading wrote;
- after an `uncreated candidate:`, `create not made` or `append not made` for a write that did not land, which keeps the source ripe.
