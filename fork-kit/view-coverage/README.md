# view-coverage: the weakest view a person can get of a web page

A cue a person needs (a recommendation, a reply box, a send button) can be on the page and still be out of sight: a
sticky footer covers it on a short laptop screen, large text pushes it below the fold, or the on-screen keyboard
hides it once an input has focus. Captures at one comfortable size never show this. `view-coverage` loads the page in
each of those states, measures how much of each target a person can see, names what covers the rest and picks the
worst state ([#2044](https://github.com/scuttletoby/t3code/issues/2044)).

No installer: run from a checkout of the fork after `pnpm install` (it uses the Playwright that `apps/web` already
has; Chromium once: `node apps/web/node_modules/playwright/cli.js install --only-shell chromium`). CPU only: the
browser's layout data and hit tests, no model or GPU calls.

```sh
node fork-kit/view-coverage/view-coverage.mjs run --plan plan.json --out coverage/ [--url URL] [--fresh]
node fork-kit/matched-views/matched-views.mjs compare old/views coverage/views --out sheet/ --views coverage/views.json
```

It prints one line per target and a summary, for example:

```text
FLAG reply: 67% visible at short@z100: covered by div#actions.bar.sticky-bar (33%)
ok   title: fully visible in every state
FLAG help: missing in 12 of 12 states
states 12: 3 captured, 9 reused; page loads 4; 1.8 s
```

Exit codes: 0 no target flagged, 1 a target flagged, 2 bad arguments, plan (a selector the browser cannot parse
included) or `--out`, 3 the browser or the page failed (also Chromium dying mid-run), 4 anything else (a bug, the
disk). Once the plan is accepted and the run has the output folder, it removes the previous `report.json`,
`coverage.html` and `views.json`. Check the exit code before reading results. Errors before the run starts (such as invalid JSON or a
busy folder) leave the previous output alone. The browser checks selectors after cleanup.

## The plan

A project writes the plan ([plan.example.json](plan.example.json)); `--url` overrides its `url` (a dev server's
port is often known only at run time, for example from a playtest claim).

| Key          | Default                                                                              | What                                                                                                                                                                     |
| ------------ | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `url`        | required                                                                             | The page: `http`, `https` or `file`.                                                                                                                                     |
| `targets`    | required                                                                             | `{name, selector}`: what must stay visible. `minVisible` (0 to 1, default 1) the share below which it is flagged; `required: false` when it may be absent.               |
| `viewports`  | desktop 1280×800, short 1280×600, phone 390×844                                      | `{name, width, height}`, `mobile: true` for touch and a mobile layout, `keyboard`: the emulated keyboard's height in pixels (phone: 336).                                |
| `zooms`      | `[100, 200]`                                                                         | Text zoom in percent: the browser's default font size, so text in `rem` or `em` grows and text in `px` does not, as in a real browser.                                   |
| `focus`      | none                                                                                 | `{name, selector}`: inputs to focus, one state each per viewport and zoom; where the viewport has a keyboard it is open.                                                 |
| `scroll`     | `"top"`                                                                              | The last useful position before the action: `"top"` (as loaded), `"end"` (the page and every scrolling box at their end) or a selector scrolled into view at the bottom. |
| `appearance` | `"dark"` ([the app's default look](../../packages/contracts/src/forkDefaultLook.ts)) | The color scheme the page is told. `"light"` only when the change touches the light look. An app with its own saved pick ignores it.                                     |
| `settleMs`   | 250                                                                                  | A pause after the page loads and its fonts are ready (animations are reduced).                                                                                           |

## States and measures

Each state is a viewport, a zoom and optionally one focused input: `short@z200`, `phone@z100@focus-reply`. With the
keyboard open, the bottom `keyboard` pixels of the viewport are covered, as on a phone that shrinks the visual
viewport; the focused input is moved above it as a mobile browser does: scrolled (its closest scrolling box first,
then the page) and, for what scrolling cannot reach, the visual viewport panned down over the page by up to the
keyboard's height, so the rows at the top leave the screen (drawn as a dimmed strip).

Per target and state, a grid of up to 12×12 points over the target's box (its first match) is judged once each:
`off-screen (above)` (or below, left, right), `on-screen keyboard`, `outside <box> (scrolled or clipped)` for a box
that clips it, or a hit test; an element on top there covers it, named by its outermost ancestor that does not hold the
target (`div#actions.bar.sticky-bar`, with its `data-testid` or `aria-label`). The status is `visible` (every point),
`partly`, `hidden` (no point, or not rendered, `visibility: hidden` or opacity 0) or `missing` (no element matches):
a missing target is never 0% visible. The worst state is the lowest share among the states where the target exists.

Known limits: an overlay with `pointer-events: none` is not seen by hit tests; real keyboards, glass and translucent
layers can differ from the emulation. Confirm a finding on a real device before a large change.

## What it writes

- `views/<state>.png`: what a person sees in that state (the viewport), with the findings drawn on it (target boxes
  green or red with their share, covering elements dashed, the emulated keyboard). The marks use a transparent host and a
  closed shadow root to keep page styles out. Labels move to a free row above or below. If the screen fills up,
  the report still lists every finding. The file `views/<state>.json` records the capture conditions.
  With `views.json` (the states with a note each) this is a
  [matched-views](../matched-views/README.md) folder: compare two runs' `views/` folders for before and after.
- `report.json`: every target's share and covers per state, its worst state and why it is flagged.
- `coverage.html`: one self-contained page (T3's HTML preview or any browser): a card per target (its verdict, the
  minimum it needs, its worst state and that state's capture, which opens at full size), then a table of every
  state's share with the target column pinned. Partly clipped values hide until fully in view. Tapping or focusing
  a cell brings its value into view and shows the target, state, share
  and what covers it. An optional target that is absent is shown as `Optional · absent`, not as fine.
- `states/<state>.json`: the record of a finished state.
- `.view-coverage`: written first; `--out` must be a new or empty folder or one holding it, so a run never changes or
  removes files it did not write.

Captures, `report.json` and `coverage.html` hold whatever the page shows, its URL (query string included) and the
`aria-label`s and ids of covering elements: run it on pages with made-up data before posting results in a public
repo or pull request.

## Runs again, stops half-way, old or empty state

Use a separate output folder per machine. A second local run in the same folder exits with code 2 before cleanup.
The next run removes locks left by dead processes. Both report files are staged before publication. The HTML
page is published first, so `report.json` marks a finished run.

One page load first hashes the page (its markup and readable style rules) and checks every selector of the plan. A
state whose inputs (url, target names and selectors, scroll, settle time, state, page hash) are unchanged and whose
capture still has the hash its record names is reused. An unchanged rerun loads the page once and restores any
missing or changed capture metadata from the record. A change to the capture format invalidates old captures.
`minVisible` and `required` change only the report, so changing them reuses every capture. A changed page or plan
captures every state again; `--fresh` does so regardless. The hash does not see images, fonts or the rules of
cross-origin style sheets (only their URL), and it is taken at the first viewport and 100% text: a change that only
those make, or that a script makes only at another size, reuses old captures; use `--fresh` then. Each result is
written under a temporary name and renamed, and a state's record is written last, so a run stopped half-way leaves
finished states that the next run reuses and nothing half-written that it trusts; temporary files left by a killed run
are removed at the next start. States the plan no longer has (also a capture whose run stopped before its record) are
removed from `views/` and `states/`; only files named as states are touched. Pages whose markup changes on every load
(clocks, random ids) are captured every time.
