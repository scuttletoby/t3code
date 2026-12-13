# blind-review: blind case packs, an answer form and scoring against a sealed key

A reviewer of visual work, person or model, is easily led by what is not the work: file names, the order of
revisions, metadata, knowing which version is new. Models may follow brightness or order. `blind-review` shows cases
blind, mixes in clean controls, and scores the answers against a key the reviewer never sees. Cases held back from
calibration are scored on their own, so a reviewer tuned on the first set is checked on examples it has not seen
([#2043](https://github.com/scuttletoby/t3code/issues/2043)).

No installer: run from a checkout of the fork. Node's standard library only; it reads view folders and PNGs with
[matched-views](../matched-views/README.md) (its file import, content hashes and PNG reader). CPU only. The tool never
calls a model: a model reviewer fills the same answers file a person saves from the form.

```sh
node fork-kit/blind-review/blind-review.mjs build --cases cases.json --seed "$SEED" --out packs/ --key ../sealed/key.json
node fork-kit/blind-review/blind-review.mjs score --key ../sealed/key.json --out score.json answers-*.json
```

| Command                                                    | What it does                                                                                                                                                                          |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `build --cases FILE --seed TEXT --out PACKS --key KEYFILE` | writes `PACKS/calibration/` and, if any case is held back, `PACKS/holdout/`: each a `form.html`, `pack.json` and `images/`; the key goes to `KEYFILE`, which must lie outside `PACKS` |
| `score --key KEYFILE --out FILE [ANSWERS ...]`             | joins answers files with the key, prints one line per set and reviewer kind, writes `FILE`                                                                                            |

## Cases (the project's input)

The cases file names views in matched-views folders (`<view>.png`, a folder per capture run), relative to the cases
file:

```json
{
  "cases": [
    {
      "folder": "after",
      "view": "menu@hover",
      "truth": "defect",
      "note": "hover shows a frame late"
    },
    { "folder": "after", "view": "home", "truth": "none", "control": true },
    { "folder": "other-scene", "view": "start", "truth": "defect", "heldBack": true }
  ]
}
```

- `truth`: `defect` or `none`. `control: true` marks a clean control (truth must be `none`).
- `heldBack: true` puts the case in the `holdout` pack instead of `calibration`; it is never in the calibration pack.
- `name` (default `folder/view`) and `note` go to the key only.

The same image twice in one cases file is refused (it would be shown twice, or leak a held-back case into calibration).

## The pack

Each image is decoded and written again as plain RGBA PNG, so no text, time, profile or other chunk of the source
survives. It is named by an opaque id; the order is shuffled. Ids, order and the pack id come from the seed and the
cases' content hashes: the same seed and cases give the same bytes, another seed another order, and other cases other
ids (answers saved for an old pack are then refused, not scored against the wrong truth). `pack.json` lists only
`id`, `image`, `width`, `height` and the stripped image's `sha256`, in the order shown.

Images keep their native size and are embedded in the form, so a pack of many large captures makes a large page.

The key (`KEYFILE`) holds the seed and, per set, each case's id, name, source (folder, view, original SHA-256),
truth, control flag and note. Keep it away from reviewers; never put it in the pack folder (refused).

## The form

`form.html` is one self-contained page for T3's HTML preview or any browser. For each case it asks what stands out,
what happens next and which detail supports it (drag over the image to mark the region; a click marks a small square;
the box is recorded in the image's own pixels), and a verdict: defect, no defect, cannot tell or neither.

The reviewer first picks person or model and gives a label (both required), then starts. Typing is kept as a draft in
the browser under that reviewer only (pack, kind and label), so the next reviewer who opens the same file in the same
browser starts empty. A reload of the tab resumes the review; in a new tab a reviewer gets their draft back by starting
with the same kind and label. "Start a new review" removes the draft from the browser and empties the form for the next
reviewer. "Save answers file" downloads `answers-<pack>-<label>.json`; "Copy JSON" is the fallback where downloads do
not work.

Answers file (a model harness writes the same):

```json
{
  "tool": "blind-review",
  "kind": "answers",
  "version": 1,
  "pack": "<pack id>",
  "reviewer": { "kind": "person", "label": "R1" },
  "session": "3f9c0a1b2c3d4e5f",
  "saved": 2,
  "answers": [
    {
      "case": "<id>",
      "verdict": "defect",
      "standsOut": "",
      "next": "",
      "detail": "",
      "box": { "x": 10, "y": 20, "w": 40, "h": 30 }
    }
  ]
}
```

`verdict` is `defect`, `none`, `cannot-tell`, `neither` or `null` (unanswered); `box` is `null` or lies inside the
image. `label` must not be empty. `session` (one per started review) and `saved` (counts up with each save or copy)
are optional; a model harness that saves once can leave them out.

## Scoring

Per set (`calibration`; `holdout` scored apart) and per reviewer kind (person, model), never pooled:

| Verdict | Truth defect | Truth none (clean case or control) |
| ------- | ------------ | ---------------------------------- |
| defect  | hit          | false alarm                        |
| none    | miss         | correct rejection                  |

"Cannot tell", "neither" and unanswered are counted as they are, never turned into a hit or a miss. Per case and kind,
the consensus is `defect`, `none`, `no verdict` or `tie` (defect and none verdicts split evenly): a tie is kept, never
broken. `score.json` holds every answer joined with its case (name, truth, note, outcome, text and box).

One reviewer (pack, kind and label, the label compared without case or outer spaces) counts once. Several files of
one review (the same `session`: the form saved again) keep the one with the highest `saved`; the others are listed under
`superseded` in `score.json`.

Refused before anything is written (exit 2): an answers file for a pack not in the key, a case id not in its pack, a
case answered twice in one file, an unknown verdict or reviewer kind, an empty label, a box outside the image, two
files under one label that are not saves of one review (two reviewers: give each their own label), and a key or
answers file of another format version. A missing file or a file where a folder belongs is a one-line message.

## Running again, stopping, old state

- `build` again with the same cases and seed changes nothing ("unchanged"). A pack folder or key that already holds
  something else is refused, not replaced: a pack may already be with reviewers. Packs are built in a temporary
  folder and renamed into place, so a stopped build never leaves a half pack that looks finished; the next build
  removes a temporary folder left by a build whose process is gone.
- `score` again with the same inputs writes the same bytes (no times in the output; "unchanged"); the same answers
  file given twice counts once, and one reviewer's several saves count once (the latest). With no answers files it
  writes an honest empty score.
- The form's draft is one reviewer's, never shown to the next one. The first version of the form kept one draft per
  pack for everyone; the form drops it unread. A draft that cannot be read, or holds values the scorer would refuse,
  starts those answers empty instead. A save that stops half-way leaves the draft as it was; saving again is the same
  review, one save later.
- An empty cases file is refused with a message, not a crash.

## Not yet

Human task trials (one version per fresh participant, consent text), interview notes, links to T3 playtest sessions
and a reveal page: see #2043.
