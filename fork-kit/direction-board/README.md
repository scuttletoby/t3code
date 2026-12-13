# direction-board: choose a visual direction from liked, rejected and genuinely different options

Before anyone polishes a piece of art, a page or a scene, the direction has to be chosen, and that goes wrong quietly:
one attractive image sends a whole batch the wrong way, a rejected example is kept without anyone saying why, three
"different" options are one layout in other colours, an option that looks fine large is mush at its final pixel size
or beside its neighbours, a reference that may not be shared ends up in a shared page, and paid image generation runs
with no record of how many images were announced, what they cost or which results came from it.
`direction-board` keeps one board per decision and renders it for T3's HTML preview
([#2042](https://github.com/scuttletoby/t3code/issues/2042)).

No installer: run from a checkout of the fork. Built on [matched-views](../matched-views/README.md) (its PNG reader
and writer, content hashes, thumbnails and page style); Node's standard library only, CPU only. The tool never calls a
model or an image provider: generation happens elsewhere, under the project's rules, and is only recorded here.

```sh
B=fork-kit/direction-board/direction-board.mjs
node $B new board/board.json --question "How should the marker guide the eye?" --width 16 --height 16 --distance "6 m"
node $B add board/board.json liked.png --role liked --note "one shape, one light colour" --source "own sprite" --cleared yes
node $B add board/board.json busy.png --role rejected --reason "turns to noise below 32 px" --source "web search"
node $B receipt board/board.json --id gen-1 --provider image-service --count 4     # before generating
node $B add board/board.json gen-a.png --role option --label "Outline" --receipt gen-1 --cleared yes
node $B receipt board/board.json --id gen-1 --request-id req-7f3a --cost 0.16 --currency USD
node $B add board/board.json gen-a-redraw.png --role option --redraw-of option-1 --cleared yes
node $B add board/board.json wall.png --role neighbour --cleared yes
node $B render board/board.json --out work/ --share share/
```

| Command                                                | What it does                                                                                                                           |
| ------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| `new BOARD --question --width --height`                | starts a board file: the decision and the target (final pixel size; `--distance` the viewing distance; `--scale` the magnification)    |
| `add BOARD IMAGE.png --role ROLE`                      | copies the PNG into `images/<sha256>.png` beside the board and adds an entry pointing to that hash; again, updates the fields given    |
| `receipt BOARD --provider --count`                     | declares a paid generation request before it runs: provider and image count; `--id ID --request-id --cost --currency` records the rest |
| `render BOARD --out DIR [--share DIR] [--threshold N]` | writes `DIR/board.html` and `DIR/report.json`; with `--share`, a shareable `board.html` and `board.json` without entries not cleared   |

## The board

One JSON file per decision ([board.example.json](board.example.json)). `question` is the decision; `target` holds the
final `width` and `height` in pixels, optionally `viewingDistance` (text) and `displayScale` (magnification, default
up to ×16 so the target is about 128 px). Each entry has an `id`, a `role`, the `sha256` of its image, and `label`,
`note`, `source` (where it came from) and `cleared` (`yes`, `no` or `unknown`, the default):

| Role        | Meaning                                                                              |
| ----------- | ------------------------------------------------------------------------------------ |
| `liked`     | a reference to follow                                                                |
| `rejected`  | a reference not to follow; a `reason` is required (the board is refused without one) |
| `option`    | a rough option for the decision                                                      |
| `neighbour` | what the result will sit beside (tiles, components, the rest of a row)               |
| `final`     | the chosen version                                                                   |

`redrawOf` names the entry an image redraws. Images live in `images/` beside the board, named by their SHA-256, so an
entry always means the same pixels; a file that no longer matches its name is shown as unreadable, and adding the right
file again repairs it. Entry and receipt ids share one space; automatic ids (`option-1`, `receipt-1`) skip any taken.

Adding an image already on the board in the same role adds nothing: the fields given (`--cleared`, `--label`, `--note`,
`--source`, `--reason`, `--redraw-of`, `--receipt`) are updated on that entry. Clearing an entry for sharing is
`add BOARD IMAGE.png --role ROLE --cleared yes` with the same image.

## What the board shows

- Liked and rejected references side by side, each rejected one with its reason.
- Options side by side, each also at the target size (nearest neighbour: every target pixel is the source pixel at its
  centre, never a blend) at 1:1 and magnified, and between the neighbours at the same size.
- Options too alike flagged "similar layout", on both cards (each linking the other) and as pairs with small previews
  at the top: a perceptual hash of light and dark layout (16×16 cells, three light levels per cell, 768 bits; each
  pixel over mid grey first, so the colour under a transparent pixel does not count) differs in fewer than
  `--threshold` bits (default 77, about a tenth). A tint, a few stray pixels or another size barely move it, so
  options that differ only in colour are flagged; two distinct layouts are hundreds of bits apart.
- Paid generation: per receipt how many were received of those declared, the cost, results, provider and request id
  (one labelled line each on a phone). A count that does
  not match is flagged, as are a missing request id or cost and results not on the board. Every image among a
  receipt's results is labelled "generated: cannot prove layout or timing" until an entry with `redrawOf` naming it
  exists.
- A list at the top of everything that needs attention; `report.json` holds the same results for a script or an agent.

A missing image is an empty slot; an empty board is a page that says so.

## Sharing

The board in `--out` is private: it shows every entry, and its heading says how many are not cleared. `--share DIR`
writes a copy holding only entries cleared `yes`: no hash, text or picture of the others, and in their place a count of
what was left out. Receipts go into the copy whole (provider, request id, cost and note, so keep prompts out of a
receipt's note) except their results: those not on the board as a cleared entry are counted as withheld, not listed.

The share folder gets `board.html` and `board.json` written over, so it is refused when it is the work folder, the
board's own folder (the copy would replace the board and delete every entry not cleared), or a folder whose
`board.json` is another private board. An earlier shareable copy there is replaced.

## Reruns and the cost

Work files (`DIR/.cache`, `thumbs`, `target`, `strips`) are kept by content hash: an image seen before is not decoded
again, and outputs that would come out the same are not rewritten, so a rerun with unchanged inputs changes nothing.
Every file is written under a temporary name and renamed, so a stopped run leaves no half-written file that a later
run would trust; an unreadable cache record is redone. `add` stores the image before the board names it, and adding the
same image in the same role again with no new field changes nothing. Two `add` or `receipt` commands on one board at
the same time can lose one of the changes (each reads, changes and writes the whole board): run them one after another.
Work files from earlier target sizes or neighbour sets are not pruned; the work folder can be deleted at any time and
the next run rebuilds it. The summary line counts the work:
`entries 8: images 8 decoded, 0 reused; read 10,205 B, wrote 70,662 B; board 20 images; 15 ms`.

Exit codes: 0 done (flags are results, not errors), 2 bad arguments or a board the tool refuses.

## General vs project

Everything here is general. A project supplies its references, palettes, neighbours and options as PNG files, decides
what counts as cleared, and keeps its own art rules (for example which generator to try first, or how many paid images
a batch may use); those rules and the images stay with the project.
