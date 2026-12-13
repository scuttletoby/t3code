# review-notes: keep and change requests that survive revision

A person reviewing visual work marks a detail to keep or to change, leaves, and comes back after the work was revised.
`review-notes` binds each note to the exact bytes it was made on (their SHA-256) and, on the next version of that
view, shows it as "on the previous version: check" with the old and the new crop at the same spot
([#2040](https://github.com/scuttletoby/t3code/issues/2040)). It works on a
[matched-views](../matched-views/README.md) compare: that compare's `report.json`, thumbnails and content hashes.

No installer: run from a checkout of the fork. Node's standard library only; CPU only, no model or GPU calls. This is
the first, file-based trial: notes are a JSON file, the review is an HTML page for T3's HTML preview.

```sh
node fork-kit/matched-views/matched-views.mjs compare v1/ v2/ --out sheet/
node fork-kit/review-notes/review-notes.mjs add --evidence sheet/ --view card --side before \
  --kind keep --text "Keep the recommendation visible when typing" --author reviewer --x 40 --y 300 --w 320 --h 60
node fork-kit/review-notes/review-notes.mjs review --evidence sheet/              # sheet/review.html
node fork-kit/review-notes/review-notes.mjs review --evidence sheet/ --shareable  # sheet/review-shareable.html
```

| Command                                                       | What it does                                                                                                           |
| ------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `add --evidence DIR --view NAME --kind K --text T --author A` | adds one note on the view's `--side` (default `after`) at `--x --y --w --h` (native pixels) or `--from --to` (seconds) |
| `add --file PATH --notes FILE --view NAME ...`                | a note on any media file by its hash (for example an interval on a recording)                                          |
| `review --evidence DIR [--shareable]`                         | writes `DIR/review.html` and `DIR/review.json` (`review-shareable.*` with `--shareable`)                               |

Other options of `add`: `--notes FILE` (default `review-notes.json` beside `DIR`, so the compares of later versions in
sibling folders share it), `--destination private|shareable` (default `private`), `--version LABEL` (default the
capture's folder name) and `--parent SHA256` (default: for an `after` note, the `before` file's hash when it differs).
A note's destination is not part of its id: adding the same note again with another `--destination` is refused
(exit 2) and the note is kept as it was; change it by editing `destination` in the notes file.

## The note record

`review-notes.json` holds `{"tool": "review-notes", "version": 1, "notes": [...]}`; each note:

| Field                  | Meaning                                                                                    |
| ---------------------- | ------------------------------------------------------------------------------------------ |
| `id`                   | 16 hex digits from the view, hash, place, kind, text and author                            |
| `view`                 | the view name, as in matched-views                                                         |
| `sha256`               | the content hash of the media the note was made on                                         |
| `version`, `parent`    | a version label, and the hash of the version before it when known                          |
| `region` / `interval`  | `{x, y, w, h}` in the capture's native pixels, or `{from, to}` in seconds (one of the two) |
| `kind`                 | `keep` or `change`                                                                         |
| `text`, `author`, `at` | what, who and when (ISO time)                                                              |
| `destination`          | `private` (default) or `shareable`                                                         |

## How a note is placed

A note is matched by content hash only, never by file name. In a compare of the previous version (`before`) against
a new one (`after`):

- `current`: made on the new version's bytes (or on unchanged bytes), shown with its crop.
- `carried`: made on the previous version, and the new one lines up: "On the previous version: check", with the old
  and the new crop at the same region.
- `carried-flagged`: made on the previous version, but matched-views reports a size, crop or scale mismatch (or the
  new file cannot be read): the old crop is shown and the region is **not moved**; find the spot by eye.
- `carried-alone`: the view has no new version in this comparison.
- `file-changed`: the bytes now under the compared file name are not the compared ones: no crop is made from them;
  run compare again. (Compared bytes that do not decode here, for example over the pixel limit, keep the note's state
  and show no crops, with a flag that says so.)
- `other-version`: made on bytes that are in neither side (for example an older version, or bytes that were
  replaced under the same name): listed, never attached to the bytes now there.

Notes on views that are not in the comparison are listed at the end.

A note carries one step: from the version it was made on to the next one. A note made on v1 shows in a v2 → v3
compare only as `other-version`; add it again on v2 (or compare v1 → v3) to check it there.

## The page

One self-contained page per review (thumbnails and crops embedded). Each view shows its two versions side by side with
numbered note regions (dashed on the new version: where a note made on the previous version was, said under the
pair); regions that start at the same spot share one badge with all their numbers. Each note shows its kind, text,
author, time, destination, version and its crops; long unbroken text wraps rather than widening the page. At phone
width (640 px and less) the two versions are shown one at a time, full width, with a Previous / This version switch at
the same spot. Each crop's caption gives its native size; on wide screens small regions are enlarged in whole steps
(pixelated) and large ones shown smaller, with the percentage; at phone width every crop is fitted to the width and
the caption says so.

## State, reruns and privacy

- `add` with the same note again adds nothing and does not rewrite the file. `review` with the same inputs writes the
  same bytes (no time stamp in the output).
- Files are written under a temporary name and renamed, so a stopped run never leaves a half-written notes file or
  page. One `add` writes at a time (a lock file beside the notes; a lock older than 30 s is from a stopped run).
- A missing or blank notes file is an empty review ("No notes yet"). A notes file that does not read as notes (not
  JSON, no `notes` list, a note without one of its fields, or a format `version` newer than this tool's) is refused
  (exit 2) and left as it is: `add` never replaces it. `add` keeps any other top-level field of the file.
- `review --shareable` leaves out every private note: its text, id and crops are in neither the page nor the JSON.
  The full page says how many private notes it holds and not to share it. An export with no shareable notes says
  "No shareable notes in this export", with nothing about the notes left out.

The fork holds the tool only: captures, notes and pages stay in the project's own folders, and owner decisions stay in
the project's own process. Later (separate): notes held by T3's server and tied to the thread, reopened after a
restart, answered from another device, and timed pins on event replay.

Exit codes: 0 done, 2 bad arguments or input files.
