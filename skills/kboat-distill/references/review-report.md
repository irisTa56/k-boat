# Review report (`Reviews/YYYY-MM-DD.md`)

The review is the durable, **user-facing** record of what each distillation taught — read for memory consolidation, not a run log.
`kboat-distill` writes it (`kboat.distill.review`), and a day on which no source or book was distilled gets no section; what is operational stays out of it, in the [run summary](../SKILL.md#step-2-report) or the [daily run's report](../../kboat-notes/references/review-note.md#the-runs-report) above the sections.

The day's file opens with the frontmatter block of kboat-notes [Review note](../../kboat-notes/references/review-note.md#review-note-reviewsmd), written once, so that a `read: true` its reader has since ticked is never lost.
Each pass over a source or book adds a section of its own at the end, carrying what that pass did, and leaves the earlier ones as they stand; the one thing ever taken out again is [the list of notes put off](#the-list-of-notes-put-off).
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
- `corrected from dialogue:` claims written after an error of the dialogue was fixed, each with what changed, so that the reader can audit it.
- `skipped (dup of):` claims dropped as duplicates.
- `uncreated candidates:` what no note was made of: a concept too vague or broad, one the reading only touched on, a dialogue's claim that could be neither confirmed nor corrected, and a note whose write did not land.
- `merge candidates:` pairs for `kboat-curate`.
```

Each key holds one line, its items separated by `; `, or `none`.
The Summary and the phrases are in the language of the source note's `summary`, and names of notes stay as they are, as plain text and never `[[wikilinks]]`: the concept notes are in another root, where a link from `Reviews/` cannot resolve.

The marks are fixed literals, as the keys are:

- after an item of `appended-to:`, set off by an em dash:
  - `provenance only` where the note gained this reading's provenance line and no claim;
  - `no claim added` where it gained neither, such as a relation alone;
  - `opening revised` where the prose above its claims was rewritten;
- after an item of `skipped (dup of):`, `already written by an earlier pass` for a claim an earlier pass over this same reading wrote;
- after an item of `uncreated candidates:`, `create not made` or `append not made` for a write that did not land, which keeps the source ripe.

## The list of notes put off

A reading that yields more new notes than the create cap allows has the rest listed for the next run, which settles the source by a list the reader edits.

- **The run that reaches the cap** puts a `#### Deferred notes` subsection first in the section, between `Source:` and the Summary, and suffixes `created:` with `(create cap reached, the rest deferred)`.
  - The list has one concept to a line, its title then a `（…）` note of what it is; the reader deletes the lines they do not want, and any line left counts as wanted, whatever became of its bullet.
  - A concept whose create did not land in that run joins the list, beside its `create not made` mark, since the next run makes nothing the list does not name.
- **The next run**, whatever its day, creates exactly the concepts still listed, whatever the cap, and no other, so the source settles.
  - The list is the one in the newest section of the source that has the subsection or the suffix; where the lines or the whole subsection are gone, the suffix says that the reader wants none of them.
  - A claim of any other concept goes into an existing note where one is about it, and otherwise under `uncreated candidates:`.
  - Its own section holds the Basic Memory Report alone, under a `Continues: [[Reviews/<YYYY-MM-DD>|<YYYY-MM-DD>]]` line below `Source:` that names the review the list was in, by its folder since a daily note can share the name, and leaves out of `skipped (dup of):` the claims the earlier run wrote.
  - Once the source is stamped, it takes the subsection and the suffix out of the earlier section, so that they bind no later distillation of the source; a run that did not finish leaves both.
