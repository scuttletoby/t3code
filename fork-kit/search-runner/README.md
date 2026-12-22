# search-runner: a seeded search that keeps genuinely different finalists

Trying many cheap variations of a design (a staging, a lesson order, a cut) goes wrong quietly: the search rewards one
trick and its "top N" is N copies of that trick; a search stopped half-way starts over from zero; old scores stay
trusted after the evaluator changed; and a variant that wins only in a cheap simulator ships without anyone seeing
that the real product check disagrees. `search-runner` makes seeded variants, runs the project's generator and
evaluators on each, keeps different finalists and shows the evidence on one page
([#2452](https://github.com/scuttletoby/t3code/issues/2452)).

No installer: run from a checkout of the fork. Node's standard library only, reusing the PNG code, content hashes,
atomic writes and view names of [matched-views](../matched-views/README.md). CPU only: the runner calls no model, GPU or
paid provider. The generator and evaluators are the project's commands (adapters); the fork holds no project logic.

```sh
node fork-kit/search-runner/search-runner.mjs run --spec search.json --out runs/entrance [--jobs N] [--retry-failed]
```

It prints one line per finalist, a flag line for each warning and a summary:

```text
finalist 1: variant 17 score 0.93 (best of 9); best north 0.97, worst east 0.41
FLAG finalist 1: wins only in the simulator: product failed
finalist 2: variant 4 score 0.81 (best of 3); best north 0.84, worst south 0.62
handmade current: score 0.78; beaten in the product check by finalist 2
FLAG handmade current: finalist 1 beats it only in the simulator (product check worse)
search-runner: 40 variants (1 failed); generated 2, reused 38; evaluated 3, reused 77; 6 groups, 3 finalists; 812 ms
page: /abs/runs/entrance/search.html
```

Exit codes: 0 done (failed variants and flags are results, not errors), 2 bad arguments, spec or a folder another run
is using, 4 anything else (a bug, the disk).

## The spec

One JSON file ([search.example.json](search.example.json)); commands run in its folder.

| Field           | Meaning                                                                                                                     |
| --------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `format`        | `"t3-search/1"`                                                                                                             |
| `seed`, `count` | the search's seed (0 to 2³²−1) and how many variants                                                                        |
| `params`        | name → `{"values": [...]}` (text, numbers, true/false) or `{"min", "max", "step" (optional)}`                               |
| `generator`     | `{"command": [program, args...], "version": "..."}`; `timeoutSeconds` optional; `steps` for a [rehearsal](#rehearsals)      |
| `evaluators`    | a list of `{"id", "command", "version"}`; `kind` `simulator` (default) or `product`; `stage` `all` (default) or `finalists` |
| `rank`          | the evaluator whose `score` ranks the variants (default: the first); it must run on all of them                             |
| `features`      | the names of the numbers the rank evaluator reports to tell variants apart                                                  |
| `finalists`     | `max` (default 3) and `distance` (default 0.15, from 0 to 1): how far apart two finalists must be                           |
| `run`           | `jobs` (default 1) commands at a time, `via` a command put before every command (the machine's capacity wrapper)            |
| `handmade`      | optional: versions made by hand to set the finalists against (see [Handmade entries](#handmade-entries))                    |
| `title`         | the page's heading                                                                                                          |

Variant `i` depends only on the seed, `i` and each parameter's own range: the same seed gives the same variants on every
machine, a larger `count` keeps the earlier ones, and a new parameter leaves the others' draws alone. Each variant also
gets a seed of its own for the generator's randomness. An empty parameter space (no parameters, a parameter without
values, or `count` 0) is an honest empty result: no command runs and the page says why.

**Versions.** Change a command's `version` whenever its results can change. A new generator version makes every
variant again (and scores it again); a new evaluator version scores again without generating.

**Tools.** Every program a spec runs (each command's first word, `run.via`'s and each command's optional `needs`: a
list of the programs a wrapper script calls, such as `["blender"]`) is found before anything runs. A missing one stops
the run with exit 2, naming the command and the program, and writes no record: installing it later needs no
`--retry-failed`.

**Capacity.** With `"via": ["heavy", "--kind", "search", "--mb", "1024"]` every command waits in heavy's memory queue
and runs in its capped slice ([heavy](../heavy/README.md)); `jobs` is how many may wait or run at once.

## The adapters

Each command gets one JSON object on stdin, and the same in environment variables:

| stdin      | environment       | Meaning                                                           |
| ---------- | ----------------- | ----------------------------------------------------------------- |
| `variant`  | `SEARCH_VARIANT`  | the variant's key (16 hex digits from its seed and parameters)    |
| `seed`     | `SEARCH_SEED`     | the variant's own seed                                            |
| `params`   | `SEARCH_PARAMS`   | its parameters (JSON)                                             |
| `dir`      | `SEARCH_DIR`      | the generator's output folder (the generator writes here)         |
| `evalDir`  | `SEARCH_EVAL_DIR` | evaluators only: a folder of the evaluator's own (views go here)  |
| `handmade` | `SEARCH_HANDMADE` | a handmade entry's id (empty for a variant)                       |
| `step`     | `SEARCH_STEP`     | rehearsals, generator only: this step's number (1 to `steps`)     |
| `steps`    | `SEARCH_STEPS`    | rehearsals: how many steps the variant has                        |
| `prevDir`  | `SEARCH_PREV_DIR` | rehearsals, generator only: the step before's folder (empty at 1) |

`index` and `evaluator` (the evaluator's id) are on stdin too. For a handmade entry `variant` is `handmade-<id>`, and
`index` and `seed` are null (empty in the environment) and `params` is `{}`. A command fails with a non-zero exit; its last stderr
lines are kept. An evaluator prints one JSON object on stdout:

```json
{
  "score": 0.82,
  "pass": true,
  "features": { "openness": 0.4, "brightness": 0.9, "routeLength": 31 },
  "approaches": [{ "name": "north", "score": 0.95, "view": "north.png" }]
}
```

`score` (higher is better) is required from the rank evaluator, with a number for every feature; another evaluator
gives `score`, `pass` or both. `approaches` are optional: the ways a person meets the variant (an entrance, a starting
point, a learner type), each with a score and optionally a PNG view relative to `evalDir`. A
[view-coverage](../view-coverage/README.md) run makes such views: its states are approaches and its weakest state is
the worst.

## Scene adapters

A scene (an OpenUSD stage, a Blender file) is made and looked at by project commands like any other design: the
generator writes the scene into `dir` (a `.usda` file is text, so it needs no library), and an evaluator renders its
approaches with the project's own tool into `evalDir` as PNG views. The kit itself depends on neither tool.

```json
"generator": { "command": ["./adapter/make-stage.py"], "version": "2" },
"evaluators": [
  { "id": "walk", "command": ["blender", "-b", "--python", "adapter/walk.py", "--"], "version": "4" },
  { "id": "render", "stage": "finalists", "command": ["./adapter/usd-views.sh"], "needs": ["usdrecord"], "version": "1" }
]
```

On a machine without Blender or OpenUSD the run stops before it starts, naming what is missing (see **Tools**).

## Rehearsals

A design that only shows itself over time (a season, a town growing, a longer history) is one variant with
`"steps": N` on the generator. The generator is called once per step: step `k` writes `out/step-<k>/` (its `dir`) and
reads the step before from `prevDir`. Evaluators run once all steps are done, with `dir` the variant's `out/` (every
step's folder) and `steps`.

The variant's record is rewritten after each step that ended. A run stopped in step 7 resumes at step 7 (its
half-written folder made again), not at step 1; a step that failed is the variant's error ("generator step 7 of 12")
and, with `--retry-failed`, the next run resumes there. A larger `steps` keeps the steps done and runs only the new
ones; a smaller one drops the later step folders. Either scores the variant again. A new generator version, or adding
or removing `steps`, makes every variant again.

## Finalists

Features are scaled to 0..1 over the scored variants. In score order, a variant joins the nearest group whose best
variant is within `distance` (a share of the largest possible distance), else it starts a group; the best of each group
is its candidate, and the first `max` groups are the finalists. Two near-identical winners are one finalist, "best of
2 similar variants", and the next finalist is a different design. Evaluators with `"stage": "finalists"` (the slow or
real-product checks) run only on finalists.

Per finalist the page shows its parameters and features, the views of its best and worst approach (from the rank
evaluator, else the first evaluator that reports approaches), and the product checks beside the simulator score. It
flags a finalist a product check fails ("wins only in the simulator") or could not check, and a product score that
orders two finalists the other way round than the simulator. The views are copied to
`finalists/views/<finalist>@best.png` and `@worst.png`, with `finalists/views.json`, so
`matched-views compare` can set them against another folder of the same names; a view changed since it was scored is
not copied and shows as changed.

## Handmade entries

To see whether the search found anything better than what a person already made, name one or more handmade entries:

```json
"handmade": [
  { "id": "current", "title": "Current entrance", "dir": "handmade/entrance" },
  { "id": "sketch", "command": ["./adapter/export-sketch.sh"], "version": "2" }
]
```

`dir` is a folder the project supplies (relative to the spec's folder); evaluators read it as `dir` / `SEARCH_DIR`
and must not write to it. `command` (with `version`, `timeoutSeconds` optional) writes the entry into `dir` like the
generator does. Every evaluator scores every handmade entry, the `"stage": "finalists"` ones too, through the same
records as the variants. A handmade entry never takes a finalist's place: it is scored after the finalists are picked
and is not part of the grouping.

Its card sits beside the finalists' cards, and `search.json` gets a `handmade` list with its score, `pass`, features,
best and worst approach, product checks and, per finalist, `compare`: `simulator` and `product` each `better`,
`worse` or `equal` (from the finalist's side); `product` is also `mixed` (better in one check, worse in another),
`unchecked` (a check has no result on one of them) or `none` (no product check). A pass beats a fail; otherwise the
higher score wins. `beatenBy` lists the finalists the product checks rank above it: the ones that really beat it.
`simulatorOnly` lists those that beat it only in the simulator, each flagged. Its views are copied as
`finalists/views/handmade-<id>@best.png` and `@worst.png`.

A folder entry's records are trusted only for the same content (a hash of every file's path and bytes, shown as its
`version`): change a file and it is scored again. A folder that is gone is shown as not scored (never with its old
scores); bring it back unchanged and its records are used again. A command entry is made again when its `version`
changes. Without handmade entries the report has no `handmade` key: the same `search.json` bytes as a spec that never
had any, and a results folder made before handmade entries existed is reused as it is.

## Output, stops and reruns

`DIR/search.json` is the whole result for a script or an agent (no times in it: a rerun with the same inputs writes
the same bytes); `DIR/search.html` is one self-contained page for T3's HTML preview or any browser.

Work is kept under `DIR/variants/<key>/` (handmade entries: `DIR/handmade/<id>/`): the generator's `out/` (a
rehearsal's `out/step-<k>/`),
`generated.json`, and per evaluator `eval-<id>/` and `eval-<id>.json`. A record is written (to a temporary name, then renamed) only after its command ended, so a run stopped
half-way leaves no record that is later trusted, and the next run does only the missing or stale variants. A run first
removes the previous `search.json` and `search.html`, so a stopped run leaves no report a reader could take for it.
Failed variants are not retried unless `--retry-failed` is given. One run at a time per `DIR` (a lock whose process is
gone is taken over). Delete `variants/` to start over; folders of variants no longer in the spec are kept as a cache.

## What stays with the project

The parameter space, the generator, the evaluators and their rules, the feature names, the views and what counts as
a pass in the product. The runner never reads a project's own formats; it only runs the commands the spec names.
