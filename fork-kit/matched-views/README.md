# matched-views: compare two folders of captured views by name

An agent that judges visual work (a page, a game view, a piece of art) needs to see the same views before and after a
change, at the size a person sees them, and to know when the evidence does not line up. A view missing on one side, a
capture cropped shorter or taken at another scale, or a tall page captured short of its full height makes a pixel
comparison lie. `matched-views` shows those gaps before anyone, person or model, is asked to judge
([#2033](https://github.com/scuttletoby/t3code/issues/2033)).

No installer: run from a checkout of the fork. Node's standard library only (its own PNG reader and writer); CPU only,
no model or GPU calls.

```sh
node fork-kit/matched-views/matched-views.mjs compare before/ after/ --out sheet/ --views views.json
node fork-kit/matched-views/matched-views.mjs crop --out sheet/ --view home --x 0 --y 3800 --w 600 --h 400
```

| Command                                      | What it does                                                                                                                            |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| `compare BEFORE AFTER --out DIR`             | matches `<name>.png` in both folders, prints one line per view and a summary, writes `DIR/sheet.html`, `DIR/report.json` and thumbnails |
| `crop --out DIR --view NAME --x --y --w --h` | writes the native pixels of that region of both sides (`--side before` or `after` for one) to `DIR/crops/`, from the last compare       |

Options of `compare`: `--views FILE` the expected views; `--tolerance N` (default 8) the largest channel difference
that still counts as unchanged.

## Views and captures

A view is a file `<name>.png` (letters, digits and `._@+-`; a state is part of the name, as in `menu@hover`). The views
file lists the expected ones ([views.example.json](views.example.json)): `name`, and optionally `fullHeight` (the
whole page's height in pixels) and `note`. Without it, every name in either folder is a view. A sidecar `<name>.json`
beside a capture records its conditions and wins over the list: `{"fullHeight": 5200, "scale": 2}`.

Each view gets one status:

- `missing`: a side has no file; the sheet shows an empty slot. A name in a folder but not in the list is shown too,
  marked "not in the views list".
- `identical`: the same bytes (same content hash).
- `mismatch`: the captures do not line up, so no pixel comparison is made: `crop` (one edge the same, the other cut),
  `scale` (the same shape at another size, or other sidecar scales) or `size` (anything else).
- `compared`: the same size; the changed pixel count, share and the box around them.
- `unreadable`: not a PNG the tool can read.

A capture shorter than its `fullHeight` reports its unseen rows ("1,200 unseen rows (captured 4,000 of 5,200)"), and
the sheet draws them as a hatched block under the thumbnail.

## The sheet and the cost

`sheet.html` is one self-contained page (thumbnails at most 240×720, embedded), for T3's HTML preview or any browser.
Thumbnails are small on purpose: fetch native pixels with `crop` where it matters. `report.json` holds the same
results for a script or an agent, with each file's path, size and SHA-256.

Work is kept by content hash in `DIR/.cache` and `DIR/thumbs`: a file whose hash was seen before is not decoded again,
and a pair compared before is not compared again. The summary line counts it:
`images 6: 2 decoded, 4 reused; read 1.2 MB, wrote 80.0 KB; sheet 6 images; 312 ms`. Every file is still read once to
hash it. Files are written under a temporary name and renamed, so a stopped run leaves no half-written cache entry;
delete `DIR` to start over.

Exit codes: 0 done (missing views and mismatches are results, not errors), 2 bad arguments or input files.
