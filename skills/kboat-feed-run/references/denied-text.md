# A recording call denied for its text

Read this when a `remind`, `mark-seen`, `forum-remind` or `forum-mark-seen` call is denied for what its command text spells, such as a title holding `gh` and a word ("… with gh secure").
The article run (`kboat-feed-run`) and the forum run (`kboat-forum-run`) both point here.

Make the call once more with that text in a file, rather than dropping the entry or rewording its title or summary:

1. Write a JSON object to a file in the scratchpad: `{"title": "<title>", "summary": "<summary>"}`.
   - Leave out the `summary` key for `mark-seen` and `forum-mark-seen`, which take none.
   - The values go in as they would have gone into `--title` and `--summary`, with JSON escaping in place of the shell escaping the run skill describes.
2. Run the same command with `--title` and `--summary` taken off and `--fields-stdin < <that file's absolute path>` put on, every other flag unchanged.

The command line then holds none of the page's text, and the record keeps the title and summary as they were.
A non-zero exit from this second call is handled as the run skill handles one from the first.
