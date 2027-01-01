# Accretion policy

What becomes a claim, which note it goes in, and what is never done to the base.
`kboat-distill` follows it in code: its prompts (`kboat.distill.judging`, and `kboat.distill.doubts` for the check of what was written) restate the judgments for a model that cannot open this file, so change this file first, then them.
`kboat-record-dialogue` follows it by hand, and [Writing by hand through Basic Memory](#writing-by-hand-through-basic-memory) is how.

A distillation is unattended, so nobody approves a note before it is written: every create, append and skip is logged in the review for the human to reverse later.

- **Append first.** A claim about a concept that has a note goes into that note, and a concept is looked for under other names than the one the reading used before it is taken for new.
- **Create only specific concepts.** Make a note only for a clearly named concept: an algorithm, a system, a protocol, a paper.
  - A vague or broad concept gets none, and is logged under `uncreated:`, where the human can find one to promote.
  - Nor does one the reading only touches on, in a sentence or two: it is logged the same way, and what the reading says of it goes under the concept it was mentioned for, where it bears on that one.
    - Placing the claims never splits off a note for something they only mention: such a claim goes in the note of the concept it was drawn for, or in another it fits better.
    - This holds back only what nobody asked for: `kboat-record-dialogue`, whose user confirms each note, proposes one however short.
  - Title it with none of the characters kboat-notes [Concept notes](../../kboat-notes/references/concept-notes.md#concept-notes-kboat_knowledge_path) forbids in a title, and open its content under no `# <title>` heading, as that section also says.
- **Make every note the reading earns.** There is no limit on how many one source or book creates: a concept that meets the bar above gets its note in the run that distils it, and the reader deletes one they do not want.
- **Ground every claim.** The **original**'s own text is the authority.
  - Tag each observation by grounding: `#grounded` where the original supports it, `#dialogue` where only the conversation brought it in, from a dialogue saved into the notebook or an answer left in its chat.
    - The tag covers the whole claim, so a `#grounded` one holds only what the original states: leave out a cause, a contrast, a purpose, a consequence or a wider scope that the writer would add, and keep the original's own qualifiers.
  - Never let a `#dialogue` claim read as if it came from the source.
- **Correct dialogue-derived claims; don't just reject them.**
  - A `#dialogue` claim is not source-grounded, and it came from the reading-time dialogue's speed-first model (Gemini Flash), so it is to be *upgraded* by a more capable one and not merely gated: repair what the fast model got wrong instead of discarding it, while still refusing the genuinely unverifiable.
  - Verify each claim against the source and what you know, then take one of three actions:
    - **Holds as stated** — accret it, tagged by grounding: `#grounded` if the source supports it, else `#dialogue`.
    - **Wrong but fixable** — when the fast model erred on a point you can confidently fix, from the source or from knowledge you are sure of, accret the *corrected* claim. Never invent a correction you cannot ground — that is the "state your limits" line, not a licence to rewrite freely. Accreting one means to:
      - preserve the reader's original point
      - change only what was wrong
      - tag it by grounding just as above (`#grounded` if the source now supports it, else `#dialogue`)
      - log it under `corrected from dialogue:` so the human can audit the intervention
    - **Neither confirmable nor confidently fixable** — drop it and log it under `uncreated:`.
- **Capture the reader's interest, not only the dialogue's facts.** The questions the reader raised, the claims they doubted, and what they found surprising mark what mattered to *them*, a signal the source text alone does not carry.
  - Let it weigh in which claims are drawn, so that the distillation reflects the reader's line of inquiry instead of flattening it into source facts.
- **Note the knowledge-base context, lightly.** Record under `related in KB:` a concept this reading plainly connects to, or one that now draws on several sources.
  - Only a note that was read may be named, never a guessed link; the systematic tidy-up (orphans, merges, missing links) is `kboat-curate`'s.
- **The opening prose may follow the claims.** Where a reading's `#grounded` claims change what the concept is or where it stands, not where they only add a detail, revise the prose above `## Observations` to take them in (kboat-notes [Concept notes](../../kboat-notes/references/concept-notes.md#concept-notes-kboat_knowledge_path)).
  - Take in no `#dialogue` claim, so a dialogue record never revises it; kboat-notes says what else the prose may state, and why.
- **Always record provenance.** Every run of claims a source places in a concept note is followed by that source's provenance observation `- [source] <title> — <url>` — again on a later pass that places more, even where the note already carries the line — carrying, inside angle brackets, the source note's `url` exactly as the note holds it — not a re-derived form of it, so every line naming one source reads the same (for a Kindle book, `- [source] <title> — ASIN:<asin>`, where `<asin>` is its note's filename) — it records that this source fed the concept, regardless of grounding; the per-claim `#grounded`/`#dialogue` tag records whether the claim came from the source or from external dialogue knowledge (a claim from a saved dialogue note shares the original source's URL — it gets no separate provenance, since the dialogue happened over that source).
  - The source/Kindle note lives in the vault, a separate root, so a wikilink could not reach it; the URL or ASIN is root-independent and keeps each autonomous decision traceable.
  - (Relations *between concepts* stay wikilinks; both ends are in this root.)
- **Reuse facet tags from the vocabulary.** A concept note's frontmatter facet tags come from the canonical set in the `meta/Tag vocabulary` note (`memory://k-boat-knowledge/meta/tag-vocabulary`): reuse one where it fits, and mint a new one only where none does, adding it to that note under the right family in the same change.
  - This keeps the tag set from drifting into near-duplicate variants (for example `inference` vs `llm-inference`).
- **Mark up formula notation.** When an observation states a formula, equation, or named quantity (not a symbol mentioned in prose), wrap it per kboat-notes [Math and formula notation](../../kboat-notes/references/concept-notes.md#math-and-formula-notation): code for an ASCII-faithful expression, `$`/`$$` for notation needing math typography, defaulting to code.
  - This keeps the boundary of what is a formula explicit rather than leaving a bare expression to read as running text.
- **Never auto-merge.** Merging concept notes is destructive and hard to reverse, so a pair that seems to be one concept is logged for the human to decide on, and `kboat-curate` makes the merge with them.
- **Stay idempotent on replay.** A source left ripe is distilled again from the start, into notes that already hold part of what it yields, so write only what a note does not already hold, read off the note itself.
  - Skip a claim the note already states — the same assertion, in whatever words and under whichever `###` group — and log what it duplicates.
    - Where that is this reading's own claim from an earlier pass, say so, since reversing that skip would write a second copy.
    - A claim another reading's provenance holds only as `#dialogue` is not a copy of one this source grounds: write it, tagged `#grounded`, as this reading's claim.
      - This source's own `#dialogue` copy is a duplicate like any other, whatever this pass now judges its grounding.
  - A **reading the note does not yet name** owes its provenance line even where every claim it brought was already there: this line is the only record that a second reading reached the same point.
    - Place it at the end of the group holding the claims it repeated (the last such group where they sit in several, and directly above `## Relations` on a flat note), opening no group and so owing no heading.
  - Skip a relation `## Relations` already carries, the same relation to the same target.

## Writing by hand through Basic Memory

For a writer that adds claims with the Basic Memory tools rather than through `kboat-distill`.
Every call passes `project="k-boat-knowledge"`.

- **Look for the note.** Before creating one, `bm_search` with at least three query variations: the exact title, a paraphrase, and the key English term if the concept has one.
  - The project's embedding model is English (`bge-small`), so semantic recall on Japanese titles is weak — lean on these lexical variations.
- **Where the claims go.** This source's claims go into `## Observations`, and its provenance line directly after them.
  - `###` **reading groups**, one per reading, are the shape that section takes once a second reading adds claims to the note, so a reading new to the note opens a group of its own, headed by what it taught about the concept, even where its claims only deepen a point an earlier group made (kboat-notes [Reading groups](../../kboat-notes/references/concept-notes.md#reading-groups)).
  - A heading you mint keeps kboat-notes' heading rules under [Reading groups](../../kboat-notes/references/concept-notes.md#reading-groups): it repeats no heading the note carries at any level, contains no `/`, and does not end in `[<number>]`, since the anchors below name a heading by its text and `bm_edit` resolves none of those by it.
    - Nor does it open with a bracketed category or hold a word that starts with `#`, one after a space inside a code span included, either of which Basic Memory indexes as an observation.
- **Which shape the note is in.** `bm_read` the hit with `output_format="json"` and run `kboat-concept shape '<file_path>'` on the `file_path` that read returns.
  - The record's one key says whether the section carries any `###` group at all, which is not the same as whether every claim in it is under one — a note with claims bare above its first heading answers `grouped`, so read that from the text; it says nothing about whether the note can be written to.
  - **Never assume a shape it did not give**: where it answers with anything but that record, report it as an error for this concept and add no heading — the placement below needs no shape, and a guessed `flat` on a grouped note mints a heading over that note's real first group, which the write accepts and no later run reports.
  - A read that returns an error has not got the note; report it as an error for this concept, as above.
  - Give the path as it came back, single-quoted, writing a `'` inside it as `'\''`, and pass no `--knowledge`: the root comes from `KBOAT_KNOWLEDGE_PATH`, and the option goes before `shape`, so a call carrying it no longer starts with the `kboat-concept shape` its permission rule matches.
- **Whether this reading is new to the note** is read off the text: it is new unless the note already carries this source's provenance line.
  - A new reading's claims go in a new group at the end of the section; a reading the note already names puts the claims it adds at the end of its own group.
  - A reading whose line the note carries only as provenance alone has no group of its own yet, so the first claim it adds opens one as a new reading's would.
  - Only the heading's wording is your judgement; whether a group opens is not.
- **Where a placement goes.** `bm_edit(command="insert_before_section", section=…)` anchored on **the heading that follows where the claims belong** — the next `###` group's heading, or `## Relations` where nothing follows.
  - That lands them at the end of the block they belong to, which is what keeps the section oldest-first.
  - New relations go in with `insert_after_section` on `## Relations`, unchanged; never plain `append` for either, which lands past the sections.
  - A new group's own heading goes in with its claims, in the same placement.
  - A new group on a `flat` note owes one more edit: `insert_after_section(section="## Observations")` carrying a blank line and then the `###` heading naming what the older reading taught, and nothing else.
    - Make it **after** the placement, and only where the placement landed.
      - The two commute, so the order decides only what a failed second edit loses: a lost heading leaves every claim in the note where lost claims leave nothing, while a heading over a placement that did not land separates nothing — the reading it would separate from never arrived — and the note reads `grouped` from then on, so nothing here gives it one again.
  - **A note that already carries a `###`, with claims still bare above the first one**, owes those claims a heading too, whatever else this append does to it.
    - They are a reading nothing has headed, and no later run comes back for them: this is where a wrap that did not land, or a run that stopped between the two edits, is repaired.
- **Read what each call returned.** A `bm_edit` that cannot resolve its anchor returns an error and changes nothing, so any error means that these claims did not land.
  - `bm_write` does not overwrite by default, so never issue a second one for the same concept.
  - A `bm_write` that timed out can still have created the note, so read it back before taking it for not made.
