"""The K-Boat repo catalogue.

A GitHub repository is a parallel K-Boat kind (`type: repo`) — a catalogue
entry with no NotebookLM notebook and no distillation, sitting alongside
sources and Kindle books (see the `kboat-notes` skill). Its parts:

- `identity`: parse a GitHub URL to `owner/repo`, build the canonical URL, and
  hash it to the note slug — the same URL-hash recipe sources use, so the two
  kinds share one de-dup story.
- `status`: bucket a repo by days since last push (`recent`/`active`/`slow`/
  `dormant`/`archived`/`unknown`).
- `gather`: fetch a single repo's metadata + README excerpt via `gh`.
- `catalogue`: have a model judge role/domain/summary from that, and write the note.
- `refresh`: re-fetch every `Repos/*.md` note's GitHub-derived frontmatter and
  recompute `status`, preserving the judgement layer (role/domain/summary) and
  the human-edited `## Notes` body.

The schema and the predicates are specified in the `kboat-notes` skill; this
package is an implementation of that spec, not a second source of truth.
"""
