# Procedures

- [Procedure: ingest a source](#procedure-ingest-a-source)
- [Procedure: verify a source in its notebook](#procedure-verify-a-source-in-its-notebook)
- [Procedure: capture summary and topics](#procedure-capture-summary-and-topics)
- [Procedure: set the notebook chat persona](#procedure-set-the-notebook-chat-persona)
- [Procedure: restore a source's original into its notebook](#procedure-restore-a-sources-original-into-its-notebook)
- [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook)
- [Procedure: record a blocked source (DLQ)](#procedure-record-a-blocked-source-dlq)
- [Procedure: rescue a blocked source](#procedure-rescue-a-blocked-source)
- [Procedure: abandon a blocked source](#procedure-abandon-a-blocked-source)
- [Procedure: discard a source's notebook](#procedure-discard-a-sources-notebook)
- [Procedure: create or update a Kindle note](#procedure-create-or-update-a-kindle-note)
- [Procedure: create or update a repo note](#procedure-create-or-update-a-repo-note)
- [Procedure: refresh repo metadata](#procedure-refresh-repo-metadata)
- [Procedure: backfill repo fields](#procedure-backfill-repo-fields)

## Procedure: ingest a source

`kboat-ingest` ingests a source from its URL, and its code owns the steps: `kboat-ingest queue` takes every capture in the queue (the `kboat-ingest` skill), and `kboat-ingest url '<url>' --title '<link text>'` takes one.
It de-dups by slug before anything fetches the URL, decides whether the URL serves a page or a PDF, writes the note, builds the notebook and checks what it holds, and captures `summary` and `topics`.
Never assemble an ingest from `notebooklm` calls.

The note is the commit point: from then on it stands for the source, whatever becomes of the notebook.
The note's `notebooklm_id` is written only once the checks have passed, so a notebook no note names is one the run deletes.

### How an ingest ends

The report's `outcome` is one of these, with `reason` saying why where the source is not there to be read and asked about.
A capture is removed on every outcome but the last two.

- `ingested` — the note has its notebook, and `summary` and `topics` unless `warnings` says they were not captured, which a later run retries.
- `already_ingested` — the note had its notebook already, so nothing was done and nothing is owed.
- `already_blocked` — the note is a DLQ entry awaiting `kboat-rescue`.
- `already_dismissed` — the note is `dismiss`ed.
  - That is a disposition the human set, so ingest does not clear it, and a notebook built under it would be discarded once the cooldown has run.
  - To read the source, the human unticks `dismiss` and captures the URL again.
- `already_distilled` — the source was distilled and its notebook discarded.
  - A notebook built here would be one nothing ever discards, `distilled_date` keeping the source out of the ripe set.
  - The way to have one again is [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook), which settles the dispositions first.
- `blocked` — the source went to the DLQ ([Procedure: record a blocked source](#procedure-record-a-blocked-source-dlq)).
- `rejected` — NotebookLM took a PDF and could not process it, which is a durable verdict on those bytes.
  - The note and `PDFs/<slug>.pdf` are kept, and the notebook, which could never answer anything, is discarded.
  - It is not a DLQ case: the file is here and reads in Obsidian, and rescue would supply the same bytes.
  - What helps is a different or re-exported copy, since such a file may carry good text and be corrupt, encrypted, or oversized: the human replaces `PDFs/<slug>.pdf` with it and reactivates the source.
- `unreadable` — a PDF reached `ready` and its extracted text is empty or garbled.
  - The note, the file and the notebook are all kept.
    - The notebook stays because this verdict is **ours**, and it is the only place the text it was made on can be read: an image-only scan looks perfect in Obsidian.
    - It costs a `summary`/`topics` retry on each run that the guide may never satisfy, which a reactivation or a `dismiss` ends by discarding the notebook.
  - It is not a DLQ case either, since fetching the same file again would extract to nothing again.
  - What helps is a **text-bearing** copy: the human replaces `PDFs/<slug>.pdf` with it and reactivates the source.
  - Say in the same breath that `distill` is not the way to ask for that: set on this source it goes ripe and aborts every run, distillation re-checking this very extraction.
- `retry` — something passing went wrong, such as a rate limit, a fetch that did not answer, or another run holding the vault; the next run does it again.
  - A note may stand already, without a notebook, and a PDF's file too; the next run goes on from them.
- `needs_human` — something no run clears by itself, which `reason` names: a note that cannot be read or holds another page's `url`, something other than a usable PDF at `PDFs/<slug>.pdf`, a URL nothing can fetch.

## Procedure: verify a source in its notebook

The checks a source gets once it has been added to a notebook by hand, or is about to be read out of one.
`kboat-ingest` makes the same checks in code; what runs them by hand is a restore, a rescue, distillation's re-check of a ripe source, and the daily pick.
What a failed check is owed is the calling procedure's to say.

### Wait for the add

Adding is async: `notebooklm --quiet source wait <source_id> --notebook <id> --timeout 90 --json 2>/dev/null`.
Branch on `.status`, **not** the exit code, which merges `not_found` and `error` into `1`, and those two want opposite handling.
Keep `--timeout` below the caller's own budget (the Bash tool allows 120s by default), so the CLI lives to report a timeout instead of being killed mid-wait, which would yield no status at all.

- `ready` → go on to the checks below.
- `error` → NotebookLM took the source and could not process it, and that verdict is durable.
  - The library polls through an ERROR status only for a still-unclassified or media source and treats it as terminal for every other type, so it will not report `error` for one that is merely still settling.
- `not_found` or `timeout` → neither says the add failed, so decide nothing from them.
  - `not_found` is a first-poll race against the source appearing (it is raised without retry), and `timeout` says only that we stopped waiting.

### The type check, for a web page

Read `.source.type` from `notebooklm --quiet source get <source_id> --notebook <id> --json 2>/dev/null`, before the article check: "is this the article or a wall?" is a question about a web page.
It is NotebookLM's own verdict on the bytes its fetcher retrieved, in the same vocabulary as this schema (`web_page`, `pdf`).

- A `pdf` against a `web_page` note is a URL that serves a PDF to NotebookLM and something else to us.
- Any other type (`youtube`, `epub`, `docx`, …) stays a `web_page` and is reported, the schema having only these two values.
- A call that fails (rate limit, auth, network) gives no type rather than a `web_page`, so decide nothing from it.

### The article check, for a web page

A **successful fetch** means the source's text is the real article — not empty, and not a wall (a login / JS-required / Cloudflare / paywall page NotebookLM fetched instead of the content).

- Write the text to a temp file with `notebooklm --quiet source fulltext <source_id> --notebook <id> -o <tmpfile> --force` and read it — `-o`, not stdout, which truncates at 2000 chars, and `--force`, without which an existing file at that path is kept and the text lands under a renamed one.
  - `<tmpfile>` is a path unique to this source — name it by the slug or the `source_id`, never a fixed name reused across sources.
    - With `--force` in play, a write to a shared path clobbers whatever is already there instead of renaming around it, so two callers sharing one name overwrite each other's extract and each judges the other's text.
    - This binds every site that hands the path to a subagent that can run alongside another working a different source — `kboat-recall`'s per-candidate daily-pick subagent among them.
- Judge wall-vs-article by reading, not by keyword: page chrome such as a `Log in` link or a noscript `enable JavaScript` notice alongside the real text is normal.
- **Search the extract for the article's body; do not judge it from its head.**
  - A page's template can put a long run of chrome ahead of the post — a cookie-preference block, navigation, related-post lists, a blog's whole tag index — and more of it inside and after the post, so in a large extract the body can start most of the way down.
  - An opening that is all links or page chrome is a reason to look further down, never a verdict.
  - The body is consecutive paragraphs of prose on the subject the title names, usually just after a byline; neither half is enough alone, since listings repeat the title and a cookie notice is written in sentences.
  - Read the body whole, by paging through the file.
    - A line filter such as `grep`, a truncating `cut`, or `head` is not reading it, because a judgment made from them reads exactly like one made from the body.
  - The text is a wall only where the whole extract holds no body: chrome with a sign-in, subscribe, JavaScript-required, or bot-check prompt, or the article's opening paragraphs cut off by one.
- **A `wall` verdict must survive a second look before anything acts on it**, since acting on a false one costs a source that was there to be read.
  - Read the source guide's `.summary` and `.keywords` (`notebooklm --quiet source guide <source_id> --notebook <id> --json 2>/dev/null`).
  - Where it describes this article's own content — its claims, names, or figures, rather than a sign-in page or the site in general — search the extract again for the body, looking for what the guide names; the verdict stands only if the body is still not found.
  - The guide never overturns the verdict on its own: a paywall teaser is enough for NotebookLM to write a guide specific to the article.
  - Distillation's re-check reads the note's stored `summary` and `topics` as the guide wherever they are non-empty, and calls `source guide` only where both are empty.
    - They are this source's guide captured at ingest — its summary trimmed to a sentence or two, its keywords in English — and the second look uses a guide only to learn what to search the extract for.
  - A guide call that fails leaves the second look untaken, so do not act on the verdict; report the guide failure rather than a wall.
- Where distillation meets a wall, it aborts the source (it stays ripe) and reports it, discarding nothing: the note already references this notebook, so keeping it leaks nothing, and keeping it is what leaves the source replayable.
- The check can run in a cheap subagent.
  - The subagent reads its task rather than this skill, so the task carries this section's rules on where to look, on reading the body whole, and on the second look word for word, with the extract's path, the ids the guide call needs, and at distillation the stored `summary` and `topics` as well.
  - A subagent told only to judge the text samples its head, which is where the chrome sits.
  - The task also carries what [Environment](../SKILL.md#environment) says a subagent reading outside text is told: its commands are the `fulltext` and `guide` calls this section names, and it returns the verdict with what the second look saw.

### The extraction check, for a PDF or an uploaded text

Write the text to a temp file as the article check does, and read it.
An upload cannot fetch a wall, so the failure left is **empty or garbled extraction**: characters decoded wrongly, or page numbers and marks with the prose missing.
Broken lines, formulas and words run together are normal in a readable one.
The check can run in a cheap subagent, whose task carries what [Environment](../SKILL.md#environment) says a subagent reading outside text is told.

## Procedure: capture summary and topics

Every source — web or PDF — gets a `summary` and `topics`, captured at ingest while its notebook still exists.
They are the durable, searchable description the recall skill leans on once the notebook is discarded, and they make the Base browsable.
`kboat-ingest` captures them in code, and `kboat-ingest queue` retries a source whose capture failed earlier (the `needs_summary` set, see [Source lifecycle and state](source-note.md#source-lifecycle-and-state)).
The steps below are for a notebook built by hand, once its source is `ready` and verified.

1. `notebooklm --quiet source guide <source_id> --notebook <id> --json 2>/dev/null` returns `.summary` (a short overview) and `.keywords` (topic tags).
   - The guide follows the notebook's language, so its output may be in either language — normalise it in the next step, do not store it verbatim.
2. Write `summary` = a concise one- or two-sentence summary in **Japanese** (if `.summary` came back in another language, **translate** it first — keep established acronyms and proper nouns as-is — then trim to its lead if it runs long), and `topics` = the `.keywords` list in **English** (translate any non-English keyword).
   - This is normalisation, not re-derivation: the guide already summarised the content; here you only fix the language.
   - It is a write-time convention — `kboat-validate` checks each field's kind and presence, not its language.
   - If the guide call fails, report it and **omit** `summary`/`topics` from the write-back rather than writing them empty (recall falls back to `title`).
     - The note may hold good values already, and the write merges, so an empty one erases the durable description recall leans on.

## Procedure: set the notebook chat persona

Every 1:1 notebook gets the same chat persona, set once right after `create`, so reading-time dialogue stays honest and direct instead of agreeable.
NotebookLM and Gemini share one per-notebook custom instruction, so this single setting governs both the NotebookLM chat and the Gemini view (`gemini_url`); the output language is left to NotebookLM's own language setting, not the persona.
The persona is a per-notebook setting persisted on the notebook (it survives across chats), not a per-message flag.
Set it with `notebooklm configure --notebook <id> --persona "<persona>"` (the bare `--persona` selects NotebookLM's "Custom" goal).

The persona is fixed, and `kboat.nblm`'s `PERSONA` owns its text — the same for every notebook, the honest-dialogue principles below, kept in English per the repo's language policy (output language is set on the notebook, so the persona carries no language directive):

```text
Prioritize factual accuracy and logical consistency. To support my reading, hold to transparent, honest dialogue under these principles:
1. Genuine honesty: avoid easy agreement, sycophancy, flattery, and promotional, exaggerated, or theatrical phrasing; get straight to the point and answer against objective facts.
2. Symmetric certainty: don't answer by speculation. Mark an unverified claim as a guess and keep it out of your conclusion; state what the evidence does establish plainly, without hedging.
3. Leave a way forward: when my premise is mistaken, don't merely negate it — supply the correct information. When no firm answer is reachable, say what is established, what remains open, and what would settle it.
4. Multiple perspectives: for questions without a single answer, present the several sides neutrally, with the information and a recommended direction.
5. Cite sources: for claims that need verification, investigate reliable information (e.g. via web search) and make the basis explicit with source links.
6. Don't stop at the edge of the sources: if the sources don't answer the question, say so, then answer from your broader knowledge (and, where available, a web search) rather than stopping — this is not license to speculate (principle 2): clearly mark which parts rest on the provided sources and which come from outside them. Keep "the sources don't say this" apart from "I didn't find it in the sources", and claim the former only when you are sure.
```

The persona is non-essential: if `configure` fails (rate limit, auth), the notebook is still fully usable, so report the failure and continue rather than treating it as a fatal ingest error.

A bare `notebooklm configure --notebook <id>` (no `--mode`/`--persona`/`--response-length`) **resets** the notebook's chat settings to `default`, wiping any persona, and its `--json` output echoes the arguments rather than the stored state.
So never call it to read back or verify a persona.
The CLI has no getter; read the stored persona through the Python API instead, as the `custom_prompt` of `ChatAPI.get_settings(<id>)`, run with `.venv/bin/python` from the repo root.

## Procedure: restore a source's original into its notebook

For a source whose notebook is still there but no longer holds the original it was built around — NotebookLM has been seen dropping a web source weeks after a fully verified ingest, leaving a notebook that keeps its title and its id while `source list` returns zero sources.
The notebook is not what failed, so nothing here is rebuilt and nothing is discarded: the missing source is added back into the notebook already there.
Everything the notebook carries independently of that source survives — the saved dialogue, the chat persona (a per-notebook setting), and the notebook id, so the note's coordinates stay true and no write is owed.
Nothing here touches the dispositions, `filed_date`, or `distilled_date`: a source vanishing out of its notebook is not a change in what the reader decided about it.

Which way on leads out depends on what failed, and only one of them is free to take.
**What governs is what survived, not which check said no.**
Step 2 runs the verification whole, so every ending it has arrives here, and the cases below are the ones that arise rather than the whole list: where the notebook survives and the article can still be got by hand the way on is the browser capture, where the notebook itself cannot serve it is reactivation, and where neither is true there is none to name.

- **Nothing failed durably** — a rate limit, a network error, a `source wait` returning `not_found` or `timeout`.
  - Step 3 undoes the add and touches nothing; the next sweep re-detects and retries.
  - Keep this apart from the endings below in every report: the reader's response to it is to do nothing, and to the rest it costs the notebook.
- **The notebook itself is gone**, so [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook) is the way on and costs nothing.
- **A PDF's own file defeated the restore** — missing, rejected, or extracting to nothing.
  - Reactivation is the way on but is not free: its step 2 discards the notebook and its step 1 clears the dispositions this procedure protects.
  - Taken before the replacement copy exists it spends the notebook and builds nothing.
  - Report it and leave the source.
- **A web `url` no longer yields the article**, where reactivation is destructive — it discards the notebook and re-records the source `blocked`.
  - Step 3 stops instead and says what spending the notebook actually takes.
- **The ending says the note and the `url` no longer agree** — NotebookLM typing the fetch `pdf` against a `web_page` note, say.
  - There is no way on to name: report what the check returned and leave the source, since which of the two is now wrong is the reader's to settle and neither route fixes it.

### Step 1: confirm the original is really missing

Run `notebooklm --quiet source list --notebook <notebooklm_id> --json 2>/dev/null` (the redirect kboat-notes [Environment](../SKILL.md#environment) requires) and identify the original per [One notebook per source (1:1)](source-note.md#one-notebook-per-source-11).
If the original is there, stop — whether its text is any good is a different question with its own checks.

Two answers are not a missing original:

- A call that **fails** (rate limit, auth, network) yields no listing rather than an empty one, so stop and report.
- A `notebooklm_id` naming **no notebook** fails this call too, with a message reporting a `Not found` RPC and then suggesting a signed-in-account mismatch.
  - It therefore reads like an auth failure.
  - Confirm the notebook is in the account's listing before concluding anything: save it with `notebooklm --quiet list --json 2>/dev/null > <file>`, `<file>` being one in the session's scratch directory, and run `kboat-notebooks resolve --notebooks <file> --id <notebooklm_id>`.
    - It prints `ids`, a `{notebooklm_id, listed}` per `--id` given, which may be repeated for a run with several to confirm against one listing.
    - An exit 2 with nothing on stdout means the file is not a listing, which is what a failed `list` call leaves: that is the failed call above, so stop and report.
  - **Read that listing against the vault's other stored `notebooklm_id`s, not against this one alone.**
    - A listing fetched under the wrong signed-in account returns that account's notebooks, so every id reads as absent, and one id absent out of one satisfies "absent" as readily as a genuinely deleted notebook does.
    - The same report holds that reading as `counts`: `stored_ids` source notes carry an id, and `resolved_ids` of those ids are in the listing; name its `anomalies` beside the verdict.
  - Where the vault's ids are absent wholesale, that is the account or auth problem: decide nothing about this source and report it.
    - An exit 1 from the command means `Sources/` could not be read, which leaves no other ids to read against and decides nothing either.
  - Where the rest resolve and this one does not, the notebook is gone and [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook) is the way on.

**What decides whether to act is not that no match was found, but that nothing present could be the match.**
No match also comes back when the rule was given something it cannot classify, and acting then adds a second copy of a source the notebook already holds — after which distillation grounds on one and accretes the other's article text as `#dialogue`, which nothing downstream catches.

**The source's `type` settles it**, not its `url` and not its title: an original is always a page ingest fetched or a file it uploaded, and everything else is a NotebookLM note the reader saved, which no K-Boat procedure adds.
`url` cannot do this job — a PDF original carries `url: null` exactly as a saved note does.
So **act on a listing in which nothing could be a source ingest added** (an empty one, or one holding only saved notes), and **stop on anything that could be**, whatever its type, reporting what the listing holds.

Read the type names as version-local.
With the notebooklm-py `uv.lock` pins, a fetched page is `web_page`, an uploaded file `pdf`, a pasted-text upload (a rescued page) `pasted_text`, a saved note `gemini_chat`, and a page NotebookLM classified its own way something outside this schema's two values (`youtube`, `epub`, …).
A kind the installed version does not recognise reads as `unknown` instead, not as NotebookLM's answer but because the CLI has no name for the code and says so on stderr, printing `UnknownTypeWarning: Unknown source type code <n>`.
So keep the test and not the literal string: a release that renames a type leaves a name this list does not have, and the test then stops rather than acts.

**Say what ends the stop report, because repeating it tomorrow does not.**
A human looking at the listing beside the note finds one of two things:

- **A leftover** an earlier undo could not delete (step 3), which `notebooklm --quiet source delete <source_id> --notebook <notebooklm_id> -y --json 2>/dev/null` removes so the next check reads the true state.
- **The original** under an identity the rule can no longer match, most likely a rescued page whose note `title` has moved.
  - The mismatch has two sides and either can be aligned: `notebooklm --quiet source rename <source_id> '<title>' --notebook <notebooklm_id> --json 2>/dev/null` moves the notebook's name to the note's, or a note write moves the note's `title` back to the notebook's, which is what [One notebook per source](source-note.md#one-notebook-per-source-11) resolves a text upload by.
  - Prefer the rename unless the reader wants the older title back: the note's `title` is what the Sources Base shows and what `kboat-recall` searches, so rewriting it discards whatever they deliberately changed it to, with nothing recording that it happened.

### Step 2: add the original back

Add it back by the source's kind, and verify it.

- **Web page**: `notebooklm --quiet source add '<url>' --notebook <notebooklm_id> --json 2>/dev/null`, with the note's own `url`.
- **PDF**: `notebooklm --quiet source add "<vault>/PDFs/<slug>.pdf" --type file --mime-type application/pdf --notebook <notebooklm_id> --json 2>/dev/null`.
  - Verify the file first — there, starts with `%PDF-`, non-trivial in size — since a truncated file passes a bare magic-byte check and fails an add and a delete later.
  - Use the absolute vault path and quote it: `source add` silently ingests a path that does not exist as inline *text* rather than erroring.

Read the returned source id, then [verify a source in its notebook](#procedure-verify-a-source-in-its-notebook): the wait, then the type check and the article check for a **web page**, or the extraction check for a **PDF**.
Never skip the wait, since `fulltext` before `ready` makes a sound upload read as an empty extraction.
What a bad ending is owed is step 3's to say.

### Step 3: undo the add on any ending but a verified original

**On any ending but a verified original, undo the add and change nothing else** — naming which ending it was, a transient failure above all, since that one asks nothing of the reader.
Delete the source just added (`notebooklm --quiet source delete <source_id> --notebook <notebooklm_id> -y --json 2>/dev/null`) so the notebook is left as it was found.
`--json` is not optional: without it a failure prints to stderr, which the redirect drops, and the CLI's own fallback line is suppressed by `--quiet` — leaving an exit code and nothing to tell a `NOT_FOUND` (nothing was added, the notebook is clean) from a delete that genuinely failed and left a leftover behind.

**Where the add returned no id, find what to delete by difference.**
`source add` can log a server error and still add the source, so a missing id is not proof nothing was added: re-list and compare **by source id** against step 1's listing.
**An empty difference is not proof either**, and for the same reason the rest of this block settles before deciding: a source that was added can be missing from the listing altogether, not merely unsettled within it — `source wait`'s `not_found` is exactly that state, filtering this same listing, which is why it is a first-poll race rather than a verdict.
So re-list a few times, seconds apart, before concluding anything from an empty difference, and treat a difference that stays empty as *could not confirm* rather than as a clean notebook.

A new id is either your add or a note the reader saved in the seconds between the two listings, and **you cannot tell them apart while the row is still settling**.
A source list row carries its type and its `url` in the same metadata block, the `url` at a later position, so a row whose block has not landed reports `type: unknown` *and* `url: null`, an absent code serializing to the same type an unmapped one does.
Neither value identifies anything while the row is in that state, and your own add passes through it too.

- **Settle before attributing**: re-list until each new row carries a type, a few seconds apart.
- Then attribute by what you handed the add — the note's `url` for the web restore, the note's `title` for the browser capture below, `type: pdf` for the file.
  - A settled saved note is `gemini_chat`, which none of the three adds ever is.
- Delete only what you attributed that way, so a note saved in the window is never in the delete set: it is the reader's own writing, and nothing regenerates it.
- **A row that will not settle is not "nothing was added".**
  - Report it as a source you could not attribute, naming the notebook.
  - Reporting it as nothing added is what leaves it there — and if it was your add it will settle later into something every check identifies as the original, hiding the loss for good and inviting a second copy from the browser capture.
  - Never delete "whatever is there" — step 1 only lets this procedure act on a listing holding nothing but the reader's saved notes, so that is exactly what would go.
  - A web-page leftover is worse than an untidy notebook: typed as a fetched page and carrying the note's `url`, it matches the identification rule next run and reports the source **healthy**, so the loss stops being detected and the daily pick judges relevance on the wall's text.
  - Where a delete cannot be made to succeed, say plainly that the source is now hidden from detection.

**Do not take the ending an ingest would.**
Most discard the notebook or write `blocked: true`, and both are wrong for a notebook that survived; the PDF empty-or-garbled extraction does neither and is refused for its own reason — it keeps the added source, which would then be the only `type: pdf` in the listing and read as the original ever after.

- Discarding destroys the saved dialogue this procedure exists to keep — the reader's own writing, which nothing regenerates, while the original is recoverable from the `url` or the file at any time.
- `blocked: true` says the source is missing the content its path requires, which a source with a working notebook is not.
  - Rescue bounces it back — its step 1 stops on a note that still carries a `notebooklm_id` — so the write buys nothing and costs a round through the DLQ.
  - That gate is also all that stands between this write and a leak: without it, rescue's `create` would overwrite `notebooklm_id` and leave the notebook holding the dialogue referenced by nothing.

A `url` gone walled since the ingest is the ending to expect, and a rescued web source reaches it whenever the wall still stands, its note keeping the walled `url` the capture came from.
Report it and leave the source.
The wall is why this ending is not the unattended run's to clear: only a browser a human is signed into gets past it.

**The way on that keeps the notebook is a browser capture added in place**, and it is `kboat-rescue`'s to drive because that is where the browser is.

- Capture the rendered article through the real browser exactly as [Procedure: rescue a blocked source](#procedure-rescue-a-blocked-source) step 2 does for a web page, judging by reading that what you have is the article and not the wall again.
- Add it into the notebook the note already names — `notebooklm --quiet source add - --type text --title '<title>' --notebook <notebooklm_id> --json 2>/dev/null < <tmpfile>` — which is rescue's own step 3 command with the `create` left out and `--notebook` pointed at the stored id.
- Pass the note's `title` verbatim: the result is a `url: null` text upload, and [One notebook per source](source-note.md#one-notebook-per-source-11) resolves one of those by that title, so a mismatch here is what leaves the next sweep unable to identify it.
- Verify as rescue's step 3 verifies — `source wait` branched on `.status`, then the extraction check — and on any status but `ready`, delete what you added by step 3's own rule and report.
- Nothing is written to the note on success: the coordinates never changed, and `summary`/`topics` are already there.

Where the human cannot get past the wall either, or declines the trip, the source stays as it is with its notebook and dialogue intact and its article unreturned.
**[Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook)** is the other way on and the one that spends the notebook: it discards by the stored id, ingests again, and records the DLQ entry in that order, so nothing leaks and the DLQ entry arrives without a notebook, which is what rescue is for.
Take it only where the article matters more than the dialogue.
Setting `blocked` by hand reaches no rescue at all.

## Procedure: reactivate a source's notebook

What decides is whether a notebook can serve, never whether one exists.
A `keep` source keeps its notebook and a `keep` disposition alone changes nothing about it, so where that notebook still answers, reading, dialogue, and distillation need no reactivation there — adjust the disposition, and for a re-distillation clear `distilled_date` along with it, that stamp being terminal and no disposition overriding it.
Reactivation is for a source with **no usable notebook** — none at all, or one that can serve neither dialogue nor distillation, which a `keep` source is as able to hold as any other.
Sources arrive holding **no notebook** in two ways from outside this procedure.
One is a notebook discarded *after* it did its job: a `distill`-only source after distillation, or a `dismiss`ed one.
The other is narrower than "any failed ingest": only a **PDF left with its file but no notebook**, from the `rejected` ending of [ingest a source](#procedure-ingest-a-source) or the PDF half of rescue's notebook-not-built ending.
Sources arrive **with** one wherever a check condemned text the notebook already held and it was kept anyway, each on its own reason.
A **PDF whose extraction was empty or garbled** (the `unreadable` ending of [ingest a source](#procedure-ingest-a-source), or rescue's ending of the same name) is kept so a human can weigh that verdict against the text it was made on.
A ripe source whose distill-time re-check condemns its original is kept as [verify a source in its notebook](#procedure-verify-a-source-in-its-notebook) says, the article check for a web page and the extraction check for a PDF both being re-run by `kboat-distill`.
Step 2 discards that notebook before rebuilding, keying on the note carrying a `notebooklm_id` rather than on how the source came by one, so nothing else here turns on which it is.
No other ingest or rescue ending arrives here, each having a better way back of its own: a DLQ entry rests there for `kboat-rescue` whatever its `source_type`, and a transient failure keeps its capture for the next run.
A notebook that survives but has **lost its original source** does not arrive here at all, and it is worth saying where it goes instead, because its note reads exactly like a healthy one: the notebook is still there under its own id and title, and only a `source list` shows it holding zero sources (both observed losses), or nothing carrying a content type.
Nobody deleted it — NotebookLM has been seen dropping a web source weeks after a fully verified ingest.
Reactivation is the wrong instrument for it, and destructively so: the notebook is not what failed, and step 2 would discard it along with whatever dialogue it still holds.
[Procedure: restore a source's original into its notebook](#procedure-restore-a-sources-original-into-its-notebook) is that case, and it adds the missing source back without touching the notebook.
What arrives here from that direction is narrower: a **PDF** whose own file defeated the restore, and a source whose `notebooklm_id` names no notebook — the same population as the out-of-band deletion below, reached from the restore rather than from a sweep.
A **web** source whose `url` no longer yields the article does *not* arrive here, however plainly its restore failed — that procedure stops and leaves the reader to choose, because the way on is `kboat-rescue` and reaching it costs the notebook.
That population — a notebook deleted out of band, its `notebooklm_id` left pointing at nothing — step 2 takes without ceremony: `notebooklm delete` is idempotent by contract — deleting an already-absent notebook succeeds — and a stored id is a full UUID, which the CLI passes straight through rather than resolving against a listing, so the discard clears the coordinates as it would for any live notebook.
`kboat-distill` reports one as an anomaly when a ripe source hits it, the only sweep that would notice; this procedure is what settles it.
Reactivation's own `retry` ending returns a source here holding neither notebook nor capture, the only such arrival this procedure makes itself.
It is no new population, though: it is one of these same sources retrying, mid-procedure (see step 2).
The note and, for a PDF, its `PDFs/<slug>.pdf` remain; reading needs no notebook (open `reading_link` in Obsidian), only AI dialogue or distillation does.
Do it in this order, so the source is never in a dangerous intermediate state.

### Step 1: reset the state first, before re-creating the notebook

Clear `filed_date`, and clear every disposition standing on the source **except** `distill` where `distilled_date` stands.
`distill` and `distilled_date` move together: clear both for a re-distillation (the stamp otherwise keeps the source out of the ripe set), or leave both.
Leaving `distill` set on an already-distilled source is safe — `distilled_date` is what keeps it out of the ripe set, so nothing destructive can reach it — and clearing the flag while the stamp stands is the `distilled_without_distill` violation, reported on every run until a human puts the flag back.
Order matters: if the notebook were re-created while a destructive disposition and an already-elapsed `filed_date` still stood, the next routine run could discard the fresh notebook before you finished.
Clear them whatever their provenance, not just the disposition that discarded the notebook: a source that never had one usably built discarded nothing, but it rests in the inbox where a human may since have checked `distill`, and `filed_date` counts from that check — so its cooldown can have elapsed long before you get here.
With the dispositions cleared the source is momentarily back in the inbox, which is harmless; where `distill` stayed it is not back in the inbox at all, which is equally harmless — the notebook it is about to get is what this procedure is for, not the inbox.

### Step 2: re-create the notebook

If the source still carries a `notebooklm_id`, discard that notebook first (see [Procedure: discard a source's notebook](#procedure-discard-a-sources-notebook)) — whatever has become of the notebook it names, and whichever population put it there: an ordinary post-ingest discard, reading the id off the note and clearing the coordinates with it.
Do it before the rebuild rather than after, because the rebuild overwrites that id with the new notebook's.
Discarding afterwards would then read the new id and delete the notebook just built — recoverable, since re-running gets another.
What is not is the notebook the old id pointed at: overwritten, it is referenced by nothing, the leak this procedure guards against everywhere else — and nothing names it again but `kboat-notebook-health`'s list of notebooks no note references, which cannot tell it from one the reader made by hand.
Discarding first leaves every source here with no notebook, which is what the rest of this step takes for granted.
Then run `kboat-ingest url '<url>' --rebuild`, with the note's own `url`.
It builds from what the note holds — its `title`, its `source_type`, and for a PDF the file at `PDFs/<slug>.pdf` — and fetches nothing from the `url` on this machine, so a PDF whose `url` is dead is rebuilt from a file put there by hand.

It ends as [ingest a source](#procedure-ingest-a-source) says, the DLQ among the endings: a web `url` that has gone walled at any point since the first ingest is the DLQ's own case, and `blocked: true` is what returns the source to `kboat-rescue`'s reach.
Two things differ from a capture's ingest:

- There is no capture to keep or remove, so nothing retries a `retry`: report it and run the command again.
- A `needs_human` naming `PDFs/<slug>.pdf` is a file to put there, or something else at the name for a human to clear; its `reason` says which.

Go on to step 3 only from `ingested`, whose notebook has **usable text**, which is what dialogue and distillation, the two the opener above turns on, both need.
Stop at every other ending, reporting where the source landed instead of choosing a disposition on it.

- A **DLQ** ending leaves the source for `kboat-rescue`, and a disposition set on it would sit inert until the rescue clears `blocked`.
- `unreadable` is the ending most easily mistaken for success, since it keeps its notebook and records a `notebooklm_id`; never set `distill` on it.

Two sources arrive here needing more than a re-run:

- A **web source originally rescued** from the DLQ keeps its walled `url`, so the re-fetch gets the wall and the article check records it blocked again.
  - That is its way back to `kboat-rescue`, not a wasted trip — rescue takes only a `blocked` source, so nothing else can put it within reach of the fresh browser capture it needs — but expect the DLQ rather than a notebook.
- A **PDF whose file is why its notebook failed** — `rejected` or `unreadable`, or rescue's endings of the same kind — still holds at `PDFs/<slug>.pdf` the very bytes that failed, so re-adding it unchanged fails the same way.
  - Replace that file first — which copy depends on the diagnosis, per the ending above — and confirm the replacement landed before running this, because nothing downstream will tell you it did not: the command asks only whether the file is a PDF, which the old one also is, so an unreplaced original fails exactly as it failed before.
  - Until such a copy exists there is nothing here to reactivate, which is why those endings send the human for one rather than straight here.

### Step 3: choose the new disposition

`keep` to hold the notebook going forward, or `distill` (optionally `distill` + `keep`) to distil — re-distil, for a source that already was.
Where step 1 left `distill` and `distilled_date` standing, adding `keep` beside them is the whole change; do not clear `distill`.
Step 1 cleared `filed_date`, so the routine re-stamps it and the cooldown counts fresh.

## Procedure: record a blocked source (DLQ)

The DLQ is for sources whose ingest could not obtain what their path requires — the article inside the notebook for a web page, the file at `PDFs/<slug>.pdf` for a PDF — and could not for a durable reason — durability being the whole test, whether or not a real browser can go on to supply it.
Four cases reach it, and no others.
A merely transient failure is never one of them — it keeps its capture and retries (the `retry` ending of [ingest a source](#procedure-ingest-a-source)).

- A **bot-blocked PDF**: the fetch got a bot challenge where a PDF was asked for (an HTML body for a `.pdf` URL, or a Cloudflare-style challenge for a `/pdf/` endpoint like ACM). Recorded as `pdf`.
- A **walled web page**: NotebookLM fetched a login / paywall page instead of the article, so the notebook has no content. Recorded as `web_page`.
- A **PDF the sniff could not see**: a walled URL carrying no PDF marker took the web path, and NotebookLM typed what it fetched a `pdf`. Recorded as `pdf`.
- A **web page NotebookLM could not process**: its wait ended in `error`, which is durable. Rescue is the way out because it re-adds the page as a **text** upload from a browser capture, a different path from the URL fetch that errored. Recorded as `web_page`.

The PDF the sniff could not see is the case worth explaining, since its notebook reads fine — NotebookLM's fetcher is not blocked where `curl` is.
It is a DLQ entry anyway because it is a PDF, and the PDF path needs the **file**: `PDFs/<slug>.pdf` is the durable reading copy, so correcting `source_type` without it would leave a `pdf` source with nothing to read, and only a real browser can get those bytes.
Discarding the working notebook costs nothing here — at ingest it is seconds old and holds no dialogue, and rescue rebuilds it from the file.
Mostly the wall is durable (the motivating host blocks `curl` however it is asked), but a source that landed here through a passing failure is not stranded either: the note keeps its `url`, so rescue completes it like any other.

(An uploaded PDF NotebookLM cannot use is *not* a DLQ case, whether it errors outright or reaches `ready` and extracts to nothing: its file is fine and readable, the notebook is just unusable — re-uploading the same bytes would re-fail, so it is reported, not blocked: the `rejected` and `unreadable` endings of [ingest a source](#procedure-ingest-a-source).
The same test cuts the other way for a rescued web page whose text upload errors: no file, no article, so it stays blocked — see [Procedure: rescue a blocked source](#procedure-rescue-a-blocked-source).)
`kboat-ingest` records the entry itself: `blocked: true` and `reading_link` = the `url`, so a click goes to the original where the human can clear the wall themselves, with any notebook it made discarded.

- The PDF the sniff could not see is the one case where a note's `source_type` changes after it is written.
- A new entry has no `notebooklm_id` and no file.
  - One recorded over a note an earlier ingest wrote keeps any `PDFs/<slug>.pdf` that ingest downloaded, which is why the abandon and rescue procedures check for one before assuming it is absent.
  - It is never recorded over a note that still has its notebook, which stops the ingest before anything is fetched.
- The capture is removed, the durable note having replaced it, and `kboat-rescue` later supplies the content and clears `blocked`.

The `url` is preserved throughout, so identity and provenance survive and the rescue keeps the same note.

## Procedure: rescue a blocked source

Driven by the `kboat-rescue` skill (interactive).
Given a DLQ source by its slug or `url`, supply the content NotebookLM could not fetch and finish ingestion, keeping the same note and `url`.
The content comes through a real browser, which can clear the wall the unattended fetch could not — by passing a JavaScript challenge, or by carrying the user's logins.
A PDF and a web page differ only in how the content is obtained and where the reading copy lives; both end as a normal source in the inbox.

### Step 1: resolve the note

Resolve the note from the slug, or from a `url` through `kboat-note slug`, and read it with `kboat-note list --type source --slug <slug>`.
It must have `blocked: true`.
Its `source_type` selects the branch below.

**Then check `notebooklm_id`, before going any further.**
A DLQ entry usually has none, but one can still carry the notebook an earlier ingest built — the `blocked_has_notebook` row — and such a source is not missing its content at all: the article is already inside.
Rescuing it is worse than pointless, since step 3 creates a fresh notebook and step 4 writes its id over the stored one, leaving the first referenced by nothing, with whatever dialogue it held.

Confirm what that notebook holds (`notebooklm --quiet source list --notebook <notebooklm_id> --json 2>/dev/null`, resolving the original per [One notebook per source](source-note.md#one-notebook-per-source-11)) and branch:

- **The original is there**, so there is nothing to rescue: clear `blocked` under the rule below and stop.
- **It is not**, so the source needs [Procedure: restore a source's original into its notebook](#procedure-restore-a-sources-original-into-its-notebook), not a rescue.
  - Run that **first**, and clear `blocked` only where it ends with a verified original.
  - Clearing ahead of it would take a source whose content is still not obtained out of `blocked_count`, out of the DLQ view, and out of this skill's own eligibility, which is exactly where the walled ending that procedure says to expect lands.
  - Otherwise leave `blocked` standing and report.
- **The call fails**, so confirm the notebook is in the account's listing, as the restore procedure's step 1 does and for the same reason.
  - Where the id names nothing, there is no notebook to protect and this gate does not apply — go on with the rescue, **after** making the restore procedure's step 1 check that the id really names nothing rather than the listing being the wrong account's.
    - Going on under that mistake is what puts `create` over a live notebook and orphans it, which is the whole reason this gate exists.
  - Where the notebook is listed and the call still failed, decide nothing and report.

**Clearing `blocked` is never a one-field write.**
A DLQ entry's dispositions are inert rather than absent and `filed_date` is not cleared while it is blocked (the lifecycle skips a blocked source in both phases), so a `dismiss` ticked before the entry was recorded, with a stamp already seven days old, puts this source in the **next run's discard set** the moment the flag clears — and the notebook goes with it.
A `keep` or `distill` beside a `dismiss` lands as the `ambiguous` violation instead.
This is abandon's gate 3 from the other exit and wants the same care: read the standing dispositions, settle with the human which they still want, and name **all three explicitly** in the one record, since `upsert` merges.
Abandon's gate 2 binds here too — where `distilled_date` stands, `distill` stays checked and only `keep` and `dismiss` are the human's to settle, since unticking it beside the stamp is the `distilled_without_distill` violation and leaves the routine reading an already-distilled source as active again.
For a **`pdf` source the same record carries `reading_link` = `[[<slug>.pdf]]`**, on the ground abandon states at its own two exits: where the entry was recorded over an earlier note, recording it overwrote the link with the `url`, so clearing `blocked` without it returns the source to the inbox with recall offering the bot wall as the way to read a PDF that is sitting in the vault.

### Step 2: obtain the content

Obtain the content through a real browser (which one, and in what order, is the `kboat-rescue` skill's), letting the human solve any CAPTCHA or sign-in.
A wall is what this step expects; a page that turns out to be **gone** rather than walled — a 404, a removed article — has no content to obtain and no re-run will change that, so stop here and offer [Procedure: abandon a blocked source](#procedure-abandon-a-blocked-source) instead of driving on.

- **PDF** (`source_type: pdf`): get the real file to `PDFs/<slug>.pdf` — by saving it from the browser, or by the human downloading it and pointing the skill at the file.
  - Verify it starts with `%PDF-`.
  - This is the durable reading copy.
  - Check for the file before fetching: a re-captured entry may already hold one from its earlier ingest (see [Procedure: record a blocked source](#procedure-record-a-blocked-source-dlq)), and there is nothing to pull through the browser if it verifies.
    - Ask what holds the name as the [`PDFs/` layout](../SKILL.md#layout) says, rather than only whether a file is there, and ask it again before placing a copy the human supplies.
- **Web page** (`source_type: web_page`): navigate to the `url` and capture the rendered article text once the real content is on screen, writing it to a temp file for step 3.
  - There is no vault file — the reading copy stays the live `url` (the human reads it in the logged-in browser).
  - Judge the captured text is the real article, not a wall, by reading it: the same wall-vs-article judgement as the article check ([verify a source in its notebook](#procedure-verify-a-source-in-its-notebook)), searching the capture for the body as it says.
    - Its second look does not apply: it reads a notebook source's guide, and no notebook exists yet for a `wall` verdict here to cost.

### Step 3: build the notebook

Build it from the supplied content: `create` (read `.notebook.id`) → set chat persona (see [Procedure: set the notebook chat persona](#procedure-set-the-notebook-chat-persona)) → add the one source, and read the returned source id from the `--json` output.
Neither branch's source has a `url`; the web-page branch resolves by the note's `title`, which it is given as `--title`, and the PDF by its type:

- **PDF**: `notebooklm --quiet source add "<vault>/PDFs/<slug>.pdf" --type file --mime-type application/pdf --notebook <id> --json 2>/dev/null`.
- **Web page**: redirect the captured text from the temp file with `notebooklm --quiet source add - --type text --title '<title>' --notebook <id> --json 2>/dev/null < <tmpfile>` (the `-` reads the text from stdin and forces a text source, so a long article hits no argument-length or shell-quoting limit).

Then wait for the upload to process, and branch on `.status`, as [verify a source in its notebook](#procedure-verify-a-source-in-its-notebook) says.

- `ready` → run the extraction check there, and capture `summary`/`topics` (see [Procedure: capture summary and topics](#procedure-capture-summary-and-topics)).
- `not_found` or `timeout` → neither says the upload failed.
  - An ingest leaves the add to the next unattended run, but rescue has no next run and its upload came from a human-assisted capture, so **re-run the same `source wait` once** rather than throw that work away — in a *fresh* Bash call, since two 90s waits in one block exceed the 120s budget and are killed, losing the status the retry exists to get.
  - If the retry is still not `ready`, take the notebook-not-built ending in step 4, where it stays the non-verdict it is.
- `error` → NotebookLM took the upload and could not process it, durably.
  - The notebook-not-built ending in step 4, as the one status reaching it that *is* a verdict.

Every ending but `ready` leaves a notebook holding nothing usable, so discard it (see [Procedure: discard a source's notebook](#procedure-discard-a-sources-notebook)) **passing the id `create` returned**: the DLQ note carries no `notebooklm_id` until step 4, so a discard that read the note would find it empty and leak the notebook.

### Step 4: update the note

The wall is now cleared.
Update the note with `kboat-note write --type source` — a `{slug, fields}` record carrying `blocked: false`, `notebooklm_id` (from which the tool derives `gemini_url` and `notebooklm_url`), the captured `summary`/`topics`, and `reading_link` (`[[<slug>.pdf]]` for a PDF; left as the `url` for a web page) — merged over the DLQ note.
`source_type` is unchanged.
The source leaves the DLQ and joins the inbox like a freshly-ingested source.

Three non-clean endings:

- **Wall not cleared** (no real PDF obtained, or the captured text is still a wall): leave `blocked: true` — it stays in the DLQ, where re-running the rescue is the way back.
  - This is the ending for a wall that *held*, not for a source with nothing behind it; a human who decides the wall is not worth another attempt takes [Procedure: abandon a blocked source](#procedure-abandon-a-blocked-source) instead, which is a decision for them to make rather than one to read off this ending.
- **Notebook not built** (step 3 ended on any status but `ready`): the notebook is discarded and there is no `notebooklm_id`. Two independent axes settle the rest — the note follows what the source still *has*, the report follows the status.
  - **The note, by branch.** What the source has is judged by what its path requires, the file for a PDF and the article inside the notebook for a web page (the DLQ's own test, see [Procedure: record a blocked source (DLQ)](#procedure-record-a-blocked-source-dlq)). The status does not enter into it.
    - **PDF** → the real file is at `PDFs/<slug>.pdf`, which is exactly what the PDF path requires, so the wall *is* cleared and this is no DLQ state: write `blocked: false` and `reading_link` = `[[<slug>.pdf]]`, leaving `notebooklm_id` and `summary`/`topics` empty.
      - It lands where an ingest-time failure lands, a readable PDF with no notebook.
      - Clearing `blocked` also takes it out of rescue's reach, so name [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook) as the way back.
    - **Web page** → neither the article in the notebook nor a local copy (its reading copy was to be the still-walled `url`), so it keeps `blocked: true` and rests in the DLQ, where re-running the rescue is the way back.
  - **The report, by status.** The note above records none of this, so the difference lands here.
    - **`error`** → a verdict, and one on the *bytes*: NotebookLM could not process what it was handed, so re-sending the same fails the same way.
      - A PDF needs a different or re-exported copy, not the *text-bearing* one an empty extraction calls for ([ingest a source](#procedure-ingest-a-source) says why the two differ, at `rejected` and `unreadable`); a web page needs a different capture, its text being re-derivable, so another capture — or the skill's manual fallback of a hand-saved file — may upload cleanly.
    - **`not_found` or `timeout`**, having outlived step 3's retry → no verdict on anything.
      - Report only that NotebookLM did not finish in time, and that re-running is the fix.
      - Telling a human their file is bad on the strength of a status that says nothing would be a lie the note itself does not tell.
- **Empty extraction** (PDF only): a fetched PDF that extracts to nothing keeps `blocked: false` (the fetch succeeded), but report the empty extraction — that is ingest's `unreadable` ending, not a DLQ state.
  - Its notebook is kept on the same ground ingest keeps one ([ingest a source](#procedure-ingest-a-source)), and [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook) is the way back once a text-bearing copy exists.
  - A web-page capture has no such case, since the text is supplied directly.

## Procedure: abandon a blocked source

The DLQ's other exit, for an entry no rescue can complete: the `url` now 404s, the page is gone, or the human decides not to pursue it.
Abandoning is **the human's call, never the routine's** — confirm it with them before writing, since it ends the source rather than deferring it.
`kboat-rescue` routes a human here, off its own inspection where the page turns out to be gone or off their word where they simply decide not to chase it.

**Resolve the note and check it before writing anything.**
Read it with `kboat-note list --type source --slug <slug>` and put it through three gates.

1. **`blocked: true`.** `upsert` is create-or-update, so a slug matching no note would have it *create* a phantom tombstone with empty required fields rather than refuse.
2. **`distilled_date` and `distill` agree.** A stamp standing with the flag unticked is the `distilled_without_distill` violation ([Cross-field rules](validation.md#cross-field-rules)); repair it first, because which write applies is read off the stamp and the violation would otherwise survive it.
3. **`notebooklm_id` empty, where the tombstone record is the one being written.** A DLQ entry usually has none, but one can still carry one (the `blocked_has_notebook` row).
   - The tombstone puts such a source in the dismiss branch's discard set once its cooldown elapses — on the next run where a `filed_date` already stands seven days old, a week out where none stands yet, but in neither case never — and clearing `blocked` silences the rule that was flagging it, so nothing in the meantime names what is about to go.
   - Decide before writing: discard the notebook deliberately per [Procedure: discard a source's notebook](#procedure-discard-a-sources-notebook), or leave the entry alone.
   - The `distilled_date` record below is exempt — it leaves the source in the distill branch, where nothing is ever scheduled against the notebook, so let it keep one.

The exit is not a new state — it is the **ordinary dismissed tombstone** the disposition already describes.
One `kboat-note write --type source` record clears `blocked` and writes **all three dispositions explicitly**, whatever the note currently holds:

```json
{"slug": "<slug>", "fields": {"blocked": false, "distill": false, "keep": false, "dismiss": true}}
```

**Name every disposition rather than only the one you want.**
`upsert` merges, and a DLQ entry's dispositions are inert rather than absent — a human who wanted the entry gone may have ticked one and watched nothing happen.
Any left to the merge lands beside `dismiss` as the `ambiguous` violation, trading ageing in `blocked_count` for a permanent finding in the daily report.

**Where `distilled_date` stands, write the other record**: `blocked` and `dismiss` false, `distill` and the stamp left alone, and for a `pdf` source `reading_link` = `[[<slug>.pdf]]` besides.
There is nothing left to abandon — the knowledge is already in the graph — so the source rests in Holding as the distilled source it is.
`keep` is deliberately not named: with `dismiss` false it composes with `distill` legitimately, and clearing it would take the source off the read-later shelf `kboat-recall` searches by default.
The `reading_link` matters for the same reason — a `distilled_date` reaches the DLQ only on a note that already existed, and recording the entry over it overwrote the link with the `url`, which would then be what recall offers as the way to read it.

**The record lands in one write**, `kboat-note write` taking one record and one `upsert` being one atomic write (see `kboat-vault-conventions`, "The write contract"), so no part of the set is ever on disk without the rest.
That matters because neither half stands alone: `dismiss: true` is inert while `blocked` stands, and `blocked: false` lands wherever the existing ticks leave it — no cross-field rule fires on any of those landings, so a half-write produces no signal that it happened.

The tombstone this writes was checked against every cross-field rule, backlog stat, lifecycle branch and Base view, and needs a special case in none of them: it leaves `blocked_count`, is excluded from `summary_unrecoverable` (which passes over `dismiss`ed sources) and `stalled_summaries` (which needs a live notebook), sits in `awaiting_filed_stamp` for the one run that stamps `filed_date`, and after the cooldown reaches the dismiss branch with `notebooklm_id` empty — `dismiss_already_discarded`, no write.
Every view filters it out but Holding, and both recall's default scope and the daily pick exclude it.
Nothing on the note distinguishes it from a source dismissed after being read, and no field records *why*; nothing downstream acts on the difference.

The state is reversible, `dismiss` being a checkbox and not a stamp.
**Untick `dismiss` first, whatever comes next.**
Re-queueing the URL while it still stands gets nothing back: ingest's de-dup stops a dismissed tombstone and reports it as `already_dismissed` ([ingest a source](#procedure-ingest-a-source)).

- A **web page** goes on to [Procedure: reactivate a source's notebook](#procedure-reactivate-a-sources-notebook), which re-fetches the `url`.
  - For a genuinely dead one that re-fetch records the source blocked again.
- A **PDF** takes one of three routes, and `PDFs/<slug>.pdf` picks between them — check for the file first, since reactivation rebuilds from it and builds nothing when it is missing.
  - Ask what holds the name as the [`PDFs/` layout](../SKILL.md#layout) says.
  - **The file is there** — the entry recorded over a note whose file an earlier ingest had downloaded. Set `reading_link` = `[[<slug>.pdf]]` in the record that unticks `dismiss` (recording the DLQ entry overwrote it with the `url`, and nothing on this route writes it back), then reactivate.
  - **No file, live `url`** — the entry ingest recorded. Re-queue the URL: ingest downloads and files the PDF where the wall has dropped, and where it still stands records the DLQ entry again, putting the source back within `kboat-rescue`'s reach.
  - **No file, dead `url`** — put the file at `PDFs/<slug>.pdf` by hand, set `reading_link` = `[[<slug>.pdf]]` in the same record that unticks `dismiss`, then reactivate.

## Procedure: discard a source's notebook

This deletes the source's 1:1 NotebookLM notebook and clears its coordinates.
The `Sources/*.md` note is always kept, and so is a PDF source's `PDFs/<slug>.pdf` — it is the reading copy and stays after the notebook is gone.
Used when a source is `dismiss`ed, or as the final step of distilling a source that is not also `keep`.

1. Resolve the notebook id, which is not always on the note.
   - A discard **after** ingest reads `notebooklm_id` from the source note: a `dismiss`ed or distilled source, and the unusable notebook reactivation clears in its step 2.
   - A discard **while a notebook is being built by hand** — the post-wait one in step 3 of [rescue a blocked source](#procedure-rescue-a-blocked-source) — runs while the note's `notebooklm_id` is empty, since it is written only once the checks pass, so the caller passes the id `create` returned.
     - `kboat-ingest` discards its own.
   - With neither, the notebook is already gone — nothing to do.
     - Never conclude "already gone" from an empty `notebooklm_id` alone when the caller has an id in hand: nothing else references that notebook, so skipping the delete leaks it, and nothing names it again but `kboat-notebook-health`'s list of notebooks no note references, which cannot tell it from one the reader made by hand.
2. Run `notebooklm delete --notebook <id> -y`.
3. Clear `notebooklm_id` on the source note by giving it as `null`, which clears the `gemini_url` and `notebooklm_url` derived from it too (a no-op on an ingest-time discard, where they were never written; `kboat-vault-conventions`, "The write contract").

## Procedure: create or update a Kindle note

The browser mechanics — extracting the metadata from the Amazon product page through a real browser — belong to the `kboat-kindle` skill, which defers here for the schema and these transitions.
This is the same split as source ingest (`kboat-ingest`) and rescue (`kboat-rescue`): the mechanics live in the action skill, the schema and state in this one.

1. Resolve the ASIN.
   - From a Kindle reader URL take the `asin` query parameter (`https://read.amazon.co.jp/?asin=<ASIN>`); a bare ASIN is used verbatim.
   - This is the de-dup key.
2. Read what holds the ASIN with `kboat-note list --type kindle --slug <ASIN>`.
   - An `anomalies` entry with no note, or an exit 1, stops the procedure: report it, since a note that could not be read may be this book.
   - If it returns a note, this is the same book — update it in place (the title or metadata may have changed) rather than creating a second note, and do not re-extract if it is already complete.
   - The filename, being the ASIN, never changes.
3. Otherwise create the note with `kboat-note write --type kindle` (it owns the file write, the same split as sources and repos): a `{slug, fields}` record where `slug` = the ASIN and `fields` carry `type: kindle`, `title`, `author` (a list), `reading_link` = the reader URL, `store_link` = `https://www.amazon.co.jp/dp/<ASIN>`, `published`, and `publisher`.
   - The tool starts `reading`/`finished`/`distill` `false`, leaves `distilled_date` and `tags` empty, and stamps `added_date`.
   - The body starts empty — it is filled later with reading highlights (by hand or via `organize-reading-note`), which is what distillation reads; an update that omits `body` preserves whatever highlights are there.

## Procedure: create or update a repo note

The mechanics — fetching GitHub metadata and judging the classification — belong to the `kboat-repos` skill, which defers here for the schema and these transitions, the same split as source ingest and Kindle ingest.
The note **write itself is owned by the `kboat-repos` tool** (`kboat-repos write`), so frontmatter order, YAML quoting (a `description` with a colon must not break the note), de-dup, and body preservation are guaranteed rather than hand-assembled:

1. `gather` resolves the canonical owner/repo via `gh` and returns `slug`/`url`/`title` plus the ready-to-write `fields`, and the `readme_error` the write sets the note's `readme` mark from.
   - The subagent adds `role`/`domain`/`summary` to that record.
2. Give the augmented record to `kboat-repos write` on stdin.
   - It is a CLI over the shared write contract (Conventions "The write contract") with the repo record shape: it verifies the record's `slug` against the record's own `url` (a slug that is not the one that `url` names is `status: slug_mismatch`, written nowhere — a record `gather` handed over intact cannot be one, since step 1's `slug` and `url` come from the same canonical URL by the recipe the write recomputes), de-dups by slug (a `url` at the same slug that cannot be shown to be this repo is a collision → `status: collision` with a `reason` of `identity_differs` or `unreadable_identity`, written nowhere; a note naming a key on more than one line is `status: repeated_key`, written nowhere too), preserves an existing note's body, `reading`, and original `added_date` on update, clears a ticked `gone` on update (reported as `gone_cleared: true`, since the record's `gather` found GitHub showing the repository), stamps `added_date`/`refreshed_date`, and writes `Repos/<slug>.md` in the canonical field order.

## Procedure: refresh repo metadata

Drain ingestion snapshots a repo once; this keeps the GitHub-derived fields fresh.
It is mechanical and runs over the whole catalogue, so the `kboat-repos` tool does it directly:

1. Run `kboat-repos refresh` (defaults to `$OBSIDIAN_VAULT_PATH`).
   - It skips every note ticked `gone`, counting them in its report and nothing more.
   - For every other `Repos/*.md` it re-fetches via `gh`, rewrites only the GitHub-derived frontmatter (`description`, `homepage`, `language`, `topics`, `stars`, `archived`, `created_at`, `last_commit`, `license`) plus `status` and `refreshed_date`, and leaves `role`/`domain`/`summary` and the `## Notes` body untouched.
   - When `gh` resolves a new canonical `owner/repo`, it adopts the rename (updates `url`/`title`, renames the file to the new slug).
2. It prints a JSON report.
   - The `kboat-repos` skill relays `adopted` (renames it healed), `rename_collisions` (a rename blocked because the slug is spoken for, each entry carrying a `reason` — `taken`, `claimed_this_run`, or `held_by_non_note`; `kboat-repos` step 2 says which of them needs a human), and `failed` (notes this run did not refresh, each with a `reason`: `fetch`, `no_such_repo`, `payload`, `note`, `vault`, or `write`) — the routine never deletes a note.
     - A `failed` note is not quite an untouched one, and which `reason` needs a human rather than the next run is the `kboat-repos` skill's to say ("Procedure: refresh the catalogue" step 2); read it before relaying the report.

## Procedure: backfill repo fields

A repo note written before a field existed has no line for it, and for the fields listed here the schema default is also the honest value for such a note ([Repo note](repo-note.md#repo-note-reposmd)): `readme: unknown`, since which notes were classified without their README was never recorded, and `gone: false`, since nobody has ticked it.
A human runs this, not the routine:

1. Run `kboat-repos backfill --dry-run`, then `--apply` (defaults to `$OBSIDIAN_VAULT_PATH`).
   - It writes each of those fields a `Repos/*.md` has no line naming, at its default, and leaves every other line as it was, `refreshed_date` included.
   - A field the note already has a line for is left as it is, whatever it holds, so a re-run touches only what is still missing.
2. It prints a JSON report.
   - `marked` names the notes it wrote, or under `--dry-run` would write.
   - An `anomalies` entry is a note it could not read as a repo note, and a `failed` entry one it did not write — the write failed, or the note names a key on more than one line (`kboat-validate`'s `repeated_key`, `kboat-vault-conventions` "Schema authority and validation"), which rewriting the note would collapse to the last; neither was marked.
     - Re-run once the cause is gone — a write the vault refused writable again, the line not meant deleted — until neither list names a repo note.
     - An entry whose `type` is not `repo` is never marked, however often it re-runs: that note is misfiled or mistyped, and a human's to fix.
   - It exits 1 when `Repos/` itself could not be read or `failed` names a note.
