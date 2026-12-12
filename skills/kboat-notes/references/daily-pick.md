# Daily pick

The daily-pick step turns "what do I read first?" from scanning a flat inbox into a pull: the routine reads two signals of what you want to read now — your recently modified notes (the ambient signal) and your standing open-questions backlog (the deliberate one) — infers your current interests from both, and surfaces the sources that fit.
Two pieces implement it: the `kboat-pick` tool does the deterministic, purely-local vault I/O — `kboat-pick candidates` reads both interest signals (the recent note bodies and the open-questions backlog) and the web inbox, `kboat-pick set` writes `picked`, `kboat-pick assess` records what each body read found — and `kboat-recall` infers the interests from those signals, ranks the candidates between them, and reads the shortlisted candidates' NotebookLM fulltext for the final judgment.
The routine runs the whole step after distillation; this section is the spec all three follow.

**Input — your recent notes, no prescribed format.**
The step reads the bodies of the notes directly in your `Notes/` folder that were modified within the look-back window — date-named daily notes and topic notes alike, whatever you wrote, in any structure — along with each note's name, which for a topic note is its title.
There is no required heading: an explicit question or wish becomes a strong signal, but a passing note of a topic you are chewing on counts too, and `kboat-recall` infers your interests from that content.
The notes also hold what says nothing about what you want to read or learn — errands, shopping lists, schedules, done tasks, unrelated journaling — and that is meant to be set aside, not ranked on.
A note is a signal only for the interests it shows: one that shows none adds nothing, and one that mixes an interest with errands adds only the interest.
The step only reads the notes — it never writes one, so they stay human-authored.

**Input — your open-questions backlog.**
A standing list of questions you are chewing on over weeks, not the next day — kept as a flat bullet list in `Notes/Questions.md`, among your notes but read only as the backlog, never as one of them.
`kboat-pick candidates` parses it and returns the questions in a `questions` array, ordered by list position: each entry is `{rank, question, note}`, where `rank` is 1-based and a smaller one (higher in the list) is a stronger interest — this ordering *is* the priority you set — and `note` is the question's nested sub-bullets joined as free context (`""` when none).
The list holds only open questions: you resolve one by deleting its line, and that is the whole lifecycle, so there is no separate staleness flag; the routine only reads the file, never adding, resolving, or reordering a question.
Like the notes it is local-only (the interest signals need no network, and the pick reaches NotebookLM only for the shortlisted candidates' bodies, Stage 2 below), and a question-less file is an empty backlog — no signal this run.
Unlike the notes it is required: a file the tool cannot read at all fails `kboat-pick candidates` rather than reading as an empty backlog, and the step makes no pick that run (kboat-vault-conventions "Vault preconditions").

**Look-back — a bounded window.**
`kboat-pick candidates` returns the notes last modified within a look-back window ending today — the last two weeks by default (`--lookback-days`, default 14, inclusive of both ends) — newest-modified first, each with its name, the day it was last modified, and its body (frontmatter stripped).
Recency is the modification time, not the name or the creation time, so adding to an old note brings it back into scope and a note named for a recent day but untouched since drops out.
The window keeps the pick anchored to what you are engaged with now; notes older than it are out of scope, so a stretch with no recent notes yields no picks rather than dredging up stale interests.
The window the tool used is echoed back as `lookback_days` in its JSON.

**Output — at most two `web_page` picks, marked `picked`.**
With no web candidates the step makes no pick (still clearing any stale `picked`).
With candidates but neither an open question nor an in-window note there is no interest signal, so the step surfaces only an act-early candidate if one exists (Tier 0 below) and otherwise makes no pick.
Otherwise `kboat-recall` infers your current interests from the open questions and the in-window notes, then chooses in two stages — a cheap local pre-filter that shortlists candidates, then a body-read final judgment over that shortlist:

**Stage 1 — local pre-filter (no NotebookLM).**
Rank the active web inbox (`!reading && !distill && !keep && !dismiss && !blocked && source_type == "web_page"`, the candidate set `kboat-pick` returns) from each candidate's `summary`/`topics` alone (for a Japanese note this leans on the Japanese `summary`, since `topics` is English), in the three tiers below — an act-early tier that needs no interest match, above the two relevance tiers — and keep a **shortlist** of the top handful — about three to five, wider than the cap so the body read has room to choose two.
This stage is local and bounds the cost: the act-early recognition reads only `summary`/`topics` too, and only the shortlist is ever fetched.
If nothing clears any tier — no act-early candidate and nothing on-interest — the pick is empty and no body is fetched.

- **Tier 0 — act-early (time-sensitive, theme-independent).** Candidates whose value is perishable or front-loaded — acting on them sooner brings the benefit sooner — regardless of your current interests: security advisories and vulnerabilities, releases and new features of tools or products, best-practice or tooling write-ups worth adopting now.
  - Recognised from `summary`/`topics` alone, so detection stays local, except that a candidate whose body a past run read and recorded `act_early: no` is not Tier 0 (see what a body read leaves behind, under Stage 2 below).
  - Unlike the relevance tiers this needs no interest match: an act-early candidate leads the shortlist and may take a pick slot ahead of a better interest match — the one booster that beats relevance, and the one case the pick surfaces an off-interest read.
  - Order act-early candidates newest-`added_date` first (a fresher advisory or release is likelier still current); they fill the day's slots ahead of interest picks — up to both, if two qualify — and the interest tiers fill whatever remains.
- **Tier 1 — direct interest.** Candidates that directly match a current interest — one that answers an open question, or that matches a clear topic in the recent notes — lead the shortlist.
  - Order within the tier by the deliberate signal first: a match to an open question outranks a notes-only match (a question is explicit, durable, and chosen on purpose), and among question matches order by the question's `rank` (a smaller `rank`, higher in `Questions.md`, is the stronger interest); break any remaining ties newest-note-first.
- **Tier 2 — same-field learning, to fill the shortlist.** If Tier 1 yields fewer than the shortlist size, extend with candidates that, while not a direct match, would teach you something in the field or theme of the open questions or the recent notes — question fields first, then newest-note-first.
  - This is the deliberate relaxation: the pick should not stay empty when a genuinely on-topic read is sitting in the inbox.

**Stage 2 — body-read final judgment (NotebookLM).**
For the shortlist only, read the actual content: resolve each candidate's source id by matching its `url` (then `title`) in `notebooklm --quiet source list --notebook <notebooklm_id> --json 2>/dev/null` (the original source — see [One notebook per source](source-note.md#one-notebook-per-source-11); `--quiet --json` so the status output does not corrupt the JSON), fetch the extract with `source fulltext` and search it for the body as the ingest fetch check does ([Procedure: create or update a source note](procedures.md#procedure-create-or-update-a-source-note), step 3), and re-judge genuine relevance from the body rather than the summary — a candidate the summary suggested answers a question but the body does not is demoted or dropped; one that truly delivers is confirmed.
The body also gives each candidate's length, used by the long-read tie-breaker below: the body's character count, not the extract's, which page chrome can make several times as long.
Then pick at most two from the body-refined ranking, applying the two diversification preferences.

**What a body read leaves behind.**
Each body read is recorded on its source with `kboat-pick assess`: the length as `body_chars`, and whether the body's value is perishable (the Tier 0 test) as `act_early`.
Both describe the body, which does not change while the source waits, so `kboat-pick candidates` returns them and later runs reuse them.
A recorded `act_early: no` keeps a candidate out of Tier 0 in Stage 1, which stops a summary that reads like an advisory or a release from sending the same body to Stage 2 every day; the candidate still enters Tier 1 or Tier 2 when it matches that day's interests.
The relevance verdict is not recorded: it is a judgment against the day's interest signals and the other candidates, which change from run to run, so a candidate on the shortlist again is read again.

**Fallback — degrade to Stage 1 when NotebookLM is unavailable.**
The body read is an enrichment, not a hard dependency: if NotebookLM cannot be reached at all (auth unusable, the CLI failing), skip Stage 2 and pick from the Stage 1 `summary`/`topics` ranking — the pre-enrichment behaviour, Tier 0 included so an act-early pick still fires — so the step still produces a pick.
If only some candidates' fulltext fails (or a candidate's `notebooklm_id` is empty), judge those on `summary`/`topics` and the rest on their bodies.
**Two outcomes are outside this fallback and must not be folded into it.**
The first is a candidate whose notebook no longer holds its original — Stage 2's resolution came back with nothing, or with nothing the rule identifies as the original.
The second is one whose `notebooklm_id` names no notebook at all, which the candidate predicate does not exclude: the listing then fails with a message that reads like an auth problem, and this mode is the only place in a run that meets such a source, so folding it into the fallback loses the only route to it.
`kboat-recall` step 5 owns how to tell them apart.
That is a loss of content, not a call that failed, and the degraded judgment it produces is indistinguishable from a healthy one, so the pick records it separately and the routine's notebook-health step is what acts on it (`kboat-notebook-health`).
Judging the candidate on `summary`/`topics` is still right; letting the fallback be the whole of the response is not.
So the pick runs (degraded) even on a NotebookLM-bad day, and fully whenever NotebookLM is up — including when distillation defers because Basic Memory is down.

The two diversification preferences shape *which* of the qualified candidates fill the two slots — tie-breakers among the reads that already qualify (on-interest or act-early), never an override: never pull in a read that is neither on-interest nor act-early to satisfy them, and never displace a clearly more relevant or more time-critical pick for a worse one.
They matter only when more than one candidate qualifies for a slot.

- **One older, one newer.** Split the shortlist at the median `added_date`; once the first pick is chosen, prefer the second from the opposite age half, so the day's pair mixes a recent arrival with something that has been waiting.
  - If only one half holds a qualified candidate (on-interest or act-early), take it rather than force the split.
- **Not two long reads.** Estimate each candidate's reading time from the body length captured in Stage 2, language-aware — roughly 600 Japanese characters or 250 English words (~1500 characters) per minute, "long" being about 15 minutes or more.
  - If the first pick is long, prefer a short second; do not make both long while a short qualified candidate exists.
  - A candidate whose body could not be fetched this run takes the length a past read recorded as `body_chars`; with none recorded its length is unknown — neither preferred nor avoided.

Two is a cap, not a quota: stop at two, and if neither an act-early candidate nor anything in the field of the questions or the notes remains, take fewer rather than pad with an unrelated read — an honest short list beats a forced one.
A candidate is picked at most once (Tier 0 over Tier 1 over Tier 2 for the same source).
Each pick is reported with what it matched — the open question, the note by its name, or the act-early reason (a security advisory, a release, a best-practice worth adopting now) — so the inference stays visible and checkable.
PDFs are never picked: a pick is for choosing the next web read, while anything you are already mid-read — PDF or web — surfaces in the Today view via `reading` instead.
An in-progress web page is excluded from the candidate set (the `!reading` term above), not just from the result, for that same reason: it already shows in the Today view whatever `picked` says, so spending one of the two slots on it would surface nothing new, and keeping both slots on unstarted reads keeps the pick a pull toward what to start next rather than a nudge to grow the in-progress pile.
So the candidate set is the Web inbox minus its in-progress reads, a strict subset of what the Web view shows.
Each run `kboat-pick set --slugs` first resets `picked` to `false` on every source, then sets it `true` on the new choices, so yesterday's spotlight never lingers.

The result is read in the Today view of the [Sources Base](bases.md#sources-base), not in your notes — web picks and started reads side by side, which works on mobile where the project CLIs do not.
