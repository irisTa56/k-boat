# Concept notes (`KBOAT_KNOWLEDGE_PATH`)

Distillation writes concept notes into the Basic Memory project `k-boat-knowledge`, rooted at `KBOAT_KNOWLEDGE_PATH`.
The generic note mechanics are defined by the Basic Memory skills `memory-notes` (note structure) and `memory-curate` (merging), and what goes into a note by kboat-distill's accretion policy.
What `## Observations` looks like once more than one reading has fed a note is K-Boat's own, and this skill owns it: [Reading groups](#reading-groups) below.
One point of `memory-notes`' structure does not apply here: a note's content opens with its prose, under no `# <title>` heading.
The frontmatter `title` already stands as the note's level-1 heading — Markdown linters such as rumdl [count it as one under MD025](https://rumdl.dev/md025/) — so a body `# <title>` is a second one, and a linter's fix for it demotes every heading below, `## Observations` included.
That prose is the note's current account of the concept rather than any one reading's claim, and carries no provenance, so a later reading may revise it to take in what its `#grounded` claims added, provided it then states nothing `## Observations` does not hold — that section is where each point's reading and grounding are named, and the prose carries no tag to say a point was never read from a source.
So it is paragraphs alone, none starting with a bracketed category as an observation does and none holding `#grounded`, `#dialogue` or any other word that starts with `#`, which makes Basic Memory read the paragraph as an observation even where the word follows a space inside a code span: a claim there would be credited to the first provenance line below it, the oldest reading's.
Each sentence of that prose takes a line of its own, so that every note opens in one shape.
In that prose, a claim's line and a heading, write `Vec<T>` in a code span: outside one, Markdown reads `<T>` as an HTML tag, and the note shows only `Vec`, or takes the `<std::string>` of `vector<std::string>` for a link and drops its brackets.
In those same places, write `![` only in a code span, as in `vec![1]`, and add no image or embed: Obsidian requests an image's address as the note opens, and text the note was distilled from can have chosen that address.

Relations between concepts use wikilinks (`- relation_type [[Other Concept]]`); both ends live in this same root, so they resolve in Basic Memory, Obsidian, and Foam.
That holds only while a note's title is also its filename, because Basic Memory resolves `[[...]]` by title while Obsidian and Foam resolve it by filename.
Basic Memory derives the filename from the title with [`sanitize_for_filename`](https://github.com/basicmachines-co/basic-memory/blob/main/src/basic_memory/file_utils.py), which replaces each of `/ \ < > : " | ? *` with `-`, collapses a run of `-` into one, and strips `.` and `-` from both ends.
So a concept title carries none of those characters and no `--`, and neither starts nor ends with `.` or `-`: write `CPU-GPU` or `A and B`, not `CPU/GPU` or `A / B`.
A title that breaks this still resolves in Basic Memory, so nothing there reports the links it breaks.
Nor does a concept title carry `#`, `^`, `[`, or `]`, which Basic Memory leaves in the filename: in a wikilink, [Obsidian](https://obsidian.md/help/links) and [Foam](https://github.com/foambubble/foam/blob/main/docs/user/features/wikilinks.md) read `#` as the start of a heading link and `#^` as the start of a block link, and a bracket ends the link, so `[[C#]]` points at a heading in a note `C`.
Provenance back to a source is different: the source note lives in the vault, a separate root, so a wikilink to it could not resolve.
Record provenance instead as an observation carrying the source note's `url` as the note holds it, inside angle brackets: `- [source] An article — <https://example.com/article>`.
A Kindle book's line carries its ASIN instead, without them: `- [source] A book — ASIN:B0ABCDEFGH`.
The title comes off the page, so it stands as text: put a backslash before each `[`, `<`, backtick or backslash in it, and before a `#` that starts a word.
This is root-independent, stable, and greppable.
Tag each distilled observation by grounding — `#grounded` for claims the source supports, `#dialogue` for external knowledge the reading-time conversation surfaced — so a chat-derived claim is never mistaken for a source claim (kboat-distill defines how the two are sorted and verified).
A claim can also reach the base with no source read at all, from an `ask-kboat` answer the reader chose to keep — [Dialogue records](#dialogue-records) below.
A note's frontmatter facet tags (the categorisation tags, lower-case words joined by `-`, distinct from the per-observation grounding tags above) come from a controlled vocabulary that lives in the knowledge base itself, as the `meta/Tag vocabulary` note (`memory://k-boat-knowledge/meta/tag-vocabulary`), listing the canonical tags and the variant-to-canonical aliases to avoid.
It is data, not skill config — the right tags depend on what the base accumulates — so kboat-distill reads it when tagging: reuse a canonical tag where one fits, and mint a new one only when none does, recording it in that note in the same change.
A family opened there is a `###` heading too, so its name keeps the rule [Reading groups](#reading-groups) gives for a heading Basic Memory would index as an observation.

These notes are plain Markdown and degrade gracefully: the `## Observations` lines (`- [category] content #tag`) and the in-root relation wikilinks read as ordinary bullets and working links in Obsidian or Foam, so the knowledge stays browsable even without the Basic Memory runtime, which is only the search layer.

## Reading groups

A concept note accretes across readings, and its `## Observations` section is where it says which reading contributed which claims.
The section takes one of two shapes, and a write that half-landed leaves a third:

- **flat** — the claims sit directly under `## Observations` with no `###` heading.
  - A note is written this way from its first reading and stays this way while that reading is the only one with claims in it.
- **grouped** — the claims are divided into `###` groups, one per reading.
  - A group opens with a heading naming what that reading taught about the concept — the angle, not the concept's name repeated — and closes with that reading's own `- [source]` provenance observation.
  - Lines of readings that reached the same claims without adding one may follow that line, as below; they open no group and do not make a flat note grouped.

A group is a unit of **reading**: every reading a note does not yet name opens a group of its own, including one whose claims only deepen a point an earlier group made.
A reading is named by its provenance line — the same URL, ASIN, or dated dialogue line — so whether a reading is new to a note is read off the text rather than judged.
The heading is what lets a reader see where one reading's claims end; with only a `[source]` line between two runs of claims, the boundary is easy to miss, and deciding case by case whether a second reading deserved a group of its own left that boundary out in exactly the cases where it was judged not to.
One reading can carry more than one provenance line: a later pass over the same source that places claims the note lacked puts them at the end of that reading's own group and follows them with that source's line again, so no claim ever sits under another reading's provenance.
A reading that adds no claim — every point it made was already in the note — opens no group until a later pass over it adds one: its provenance line goes at the end of the group holding the claims it repeated, where it records that a second reading reached them without becoming the first line below any claim.
Groups run oldest reading first, so a new one is appended at the end of the section, immediately above `## Relations`.
The second reading to feed a flat note is what makes that note grouped, and it owes the claims already there a heading of their own in the same append: leaving them bare would make the first reading the one thing in the note that nothing names.
`kboat-distill` writes both at once; a writer through Basic Memory makes two edits, so a failure or a crash between them can leave the note in the third state — a `###` group with claims still bare above the first heading.
It is not a shape the format admits, and nothing self-heals it on its own: the next append to that note is what heads those claims, which is why every writer owes the heading on any append to a note in it and not only on the one that opens a group.

A reader such as `ask-kboat` takes a claim's origin from the first provenance line below it, so that line has to be the claim's own reading's: a claim without one is credited to whichever reading follows it, with nothing in the text to show otherwise.
So no edit changes which line is the first below a claim already in the note, whoever makes it and whatever else it does, a merge or a hand correction included, and a claim an edit adds has its own reading's line as the first below it.
A writer with no reading to name therefore adds no claim; the two that name one are kboat-distill, for a source that was read, and kboat-record-dialogue, for a kept `ask-kboat` answer ([Dialogue records](#dialogue-records)).

`## Observations` and `## Relations` each appear exactly once, in that order, and no heading in a note repeats another's text, whatever the two headings' levels.
They are anchors, not just structure: every writer positions its inserts relative to them, and Basic Memory finds a section by its heading text at any level and refuses an insert against a name it finds twice or not at all.
A `###` heading also contains no `/` and does not end in `[<number>]`, since Basic Memory reads the first as a path separator and the second as an occurrence index, so in either case the heading's own text no longer names it.
Nor does it open with a bracketed category, as in `[limit] What it costs`, or hold a word that starts with `#`, one after a space inside a code span included: Basic Memory indexes such a heading as an observation, a claim no reading made.

**The shape record.**
`kboat-concept shape '<file_path>'` reads the concept note at `<file_path>`, the path relative to the knowledge root that Basic Memory's `bm_read` returns, and prints `{"shape": "flat"|"grouped"}` — the one key a writer through Basic Memory branches on (kboat-distill's accretion policy, "Writing by hand through Basic Memory").
It reports whether the section carries **any** `###` group, which is not the same as whether every claim in it is under one: a note in the third state above answers `grouped`, so that state is the writer's to see in the text and not the record's to name.
It resolves no title, so it answers about exactly the file the path names, as it stands on disk when it runs.
Text carrying no `## Observations` heading it **refuses** rather than answers: exit 2 — the code for a record the caller has to fix — with an empty stdout and the reason on stderr.
A path with no file behind it exits 2 as well, and a read the OS refuses exits 1.
That is not a third shape but the tool declining to report on something that is not a concept note; that policy's rule is that a shape it did not give is never assumed.
It reads the note as `bm_edit` does when it resolves an anchor, parsing it as CommonMark: the section runs from the level-2 heading `Observations` to the next heading of level 1 or 2, whatever that heading's text, and a group is any level-3 heading inside it.
So a heading inside a fenced code block, an HTML block or the frontmatter is no heading to either, and a `###` inside a list item or a block quote is a group to both.

It answers that and nothing else, and in particular it is not a gate on whether the note can be written to.
`bm_edit` resolves its own anchors and returns an error for one it cannot resolve, for the writer to read; a note whose anchors a hand edit broke still takes an insert in most shapes, so refusing one here would only lose claims that would have landed.

## Dialogue records

An `ask-kboat` answer can carry general knowledge the base lacked, and the reader may decide to keep it; `kboat-record-dialogue` is the path that writes it.
Such a claim was never read from anything, so nothing about it can be source-grounded, and the note has to say so where it is read.

- **Its provenance line** is the one form that names no source: `- [source] ask-kboat dialogue in Claude Code, from general knowledge, not a read source — YYYY-MM-DD`, dated the day of the conversation.
  - It carries no URL because there is none, and says "not a read source" so that no reader of the note, `ask-kboat` included, takes the claims above it for something a source stated.
- **Every claim it covers is `#dialogue`**, whatever the recorder's confidence in it: `#grounded` says a source supports the claim, and here no source was read.
- **It is a reading** for [Reading groups](#reading-groups): its claims open a group of their own, followed by its own provenance line, exactly as a source's claims do.

A claim a dialogue record holds can later be grounded by a source that is actually read.
That source's distillation writes the claim again, `#grounded`, as its own, under its own provenance — kboat-distill's replay rule for a claim another reading holds only as `#dialogue` — and the dialogue record's claim stays exactly as it is.

- Retagging it `#grounded` would put a source-grounded claim under a line that says no source was read.
- Moving it under the source's provenance line would credit the source with the dialogue's wording, which the source may not share.

Removing the dialogue copy once a grounded one sits in the note is the reader's call, made by hand, and never a distillation pass's.

## Math and formula notation

A symbol or expression woven into a sentence as prose stays unformatted: `the ratio scales as O(n)` needs no markup.
This holds even when the same variable also appears inside a wrapped formula on the same line: only the formula is marked up, and the prose mention of that variable stays bare.
Mark up only an expression presented **as** a formula, equation, or named quantity — an expression on its own, a definition, a derivation — and choose the markup by how the notation is written, not by whether the content is "mathematical":

- If plain ASCII represents it faithfully — arithmetic or pseudocode over `= + − × ÷ /`, parentheses, and named variables (`KV bytes = 2 × num_kv_heads × head_dim × dtype_bytes`) — wrap it in **code**: an inline span for a short expression, a fenced block for a multi-line one.
  - This is lossless, since the ASCII already written is the content; it renders the same everywhere with no MathJax dependency; and it is the default whenever the two cases are close.
- If the notation needs math typography that ASCII degrades (`(1/k)·log2(C choose k)`, `Δ̂(t) = Q(e(t) + Δ(t))`), wrap it in **LaTeX**: `$…$` inline, `$$…$$` for a display equation, so Obsidian's MathJax renders it. Such notation includes:
  - stacked fractions
  - Σ/∏/∫ with limits
  - binomial coefficients
  - sub/superscript stacks
  - Greek letters used as variables

A claim is one line, and either form stays inside it where it fits; a `$$…$$` equation always does, since LaTeX takes no meaning from line breaks.
A fenced block goes directly under its claim's line, indented by two spaces and opened with ```` ```text ````, and the line says in words what the block holds, since Basic Memory indexes the line and not the block.

The split keeps the write-time decision objective — "does ASCII represent this faithfully?" rather than the harder "is this math?" — and the code default is always safe.
A single note may mix both: a code-wrapped ratio beside a `$$`-rendered sum is normal.
