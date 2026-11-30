# frame-time

A composite action, a gate for a graphics project: it **fails a change whose p99 frame time got slower than its
baseline, measured on the same machine**, or is over a scene's budget, scene by scene, and writes a table to the job
summary.

It only judges numbers. Building the two versions, running the fixed scenes and writing the frame times is the
project's benchmark step (on its GPU runner); this action reads what that step wrote.

- **Same machine or nothing.** Every file names the machine it was measured on (`machine`: `id` and any other keys,
  such as the GPU, the driver or the build flags). The baseline and the results must name exactly the same machine;
  otherwise nothing is judged (exit 2). A frame time from another GPU or driver says nothing about the change.
- **p99, nearest rank.** Per scene, the frame at the 99th percentile of the pooled samples (no interpolation). A
  scene is **slower** when its p99 is more than `max_slower_pct` percent _and_ more than `min_slower_ms` above the
  baseline's: the second is the noise floor, so a 2 ms scene does not fail on a few microseconds. A scene as much
  faster is marked `faster` and passes.
- **Budgets.** A scene's `budget_ms` (or the config's, for every scene) is a hard line: a p99 over it fails, whatever
  the baseline says. 144 FPS is 6.94 ms.
- **Nothing measured never passes.** A configured scene that is not in the results, or has fewer than `min_samples`
  frames after warmup, fails (`not-measured`). A scene with no usable baseline (not in the baseline, or fewer than
  `min_samples` frames there: a crashed or cut-off base run) judges nothing (exit 2, the scenes named), even when it
  is within its budget, unless its config marks it `budget_only` (a new scene the base build does not have): then it
  is judged by its budget alone and the report says so. A `budget_only` scene the baseline did measure is compared
  with it as usual.
- **Each file once.** The same file given twice, on one side or as both baseline and results (by its real path, or
  two files with the same content), judges nothing: pooled twice it counts one run twice, and on both sides it
  compares a build with itself.
- **Several runs.** Each `baseline` and `results` line is one run of that build; their samples are pooled per scene,
  each run's first `warmup_frames` frames of a scene dropped first. Interleave the runs (base, change, base, change)
  so a machine that warms up or throttles hurts both sides alike.

It needs Python 3 (standard library only); GitHub's runners and most self-hosted ones have it.

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
jobs:
  frame-time:
    runs-on: [self-hosted, gpu] # the same machine for both builds
    steps:
      # ... build the base and the change, then run each build's fixed scenes, interleaved, writing
      # bench/base-1.json, bench/change-1.json, bench/base-2.json, bench/change-2.json
      - uses: scuttletoby/t3code/fork-ci/actions/frame-time@<release sha> # ci/vN
        with:
          config: .github/frame-time.json # the default
          baseline: |
            bench/base-1.json
            bench/base-2.json
          results: |
            bench/change-1.json
            bench/change-2.json
```

| Input      | Default                   | Meaning                                         |
| ---------- | ------------------------- | ----------------------------------------------- |
| `config`   | `.github/frame-time.json` | the config, a path in the checkout              |
| `baseline` | (required)                | baseline run files, one per line (pooled)       |
| `results`  | (required)                | run files of this change, one per line (pooled) |
| `out`      | (empty)                   | also write the report (Markdown) here           |

| Output   | Meaning                                                                                      |
| -------- | -------------------------------------------------------------------------------------------- |
| `result` | `pass`, `fail` (a scene slower, over budget or not measured) or `error` (nothing was judged) |
| `reason` | why, in one line                                                                             |

Exit 0 pass, 1 fail, 2 error. The step's failure is the gate; test `result` only for "do not go on" (`!= 'pass'`):
a step that did not run leaves it empty.

The config is read from the checkout, so a pull request that loosens a margin or a budget shows it in its diff.

## Files

- **Run file** (one per run of one build):

```json
{
  "version": 1,
  "machine": { "id": "gpu-runner-1", "gpu": "GPU model", "driver": "555.85", "build": "release" },
  "scenes": { "forest": { "frame_ms": [6.8, 6.9, 7.1] }, "city": { "frame_ms": [5.2, 5.4] } }
}
```

`frame_ms` is every frame's time in milliseconds, in the order measured (so warmup frames come first). Scene names
and machine keys are letters, digits, `.`, `_` and `-`; machine values are short lines of text. A scene measured
but not in the config is listed in the report and not judged. Other top-level keys (a run id, a timestamp) are
ignored.

- **Config** (`version` and `scenes` are required; each other key has the default shown):

```json
{
  "version": 1,
  "scenes": {
    "forest": { "budget_ms": 6.94 },
    "city": {},
    "harbour": { "budget_ms": 8, "budget_only": true }
  },
  "max_slower_pct": 3,
  "min_slower_ms": 0.1,
  "min_samples": 1000,
  "warmup_frames": 0,
  "budget_ms": null
}
```

`min_samples` is at least 100 (a p99 needs frames above it). `budget_only` (default `false`) needs a budget (the
scene's or the config's) and only matters while the baseline has no usable frames of that scene. A key this release
does not know is an error: move the pin first.

## Tests

```sh
python3 fork-ci/actions/frame-time/frame_time.test.py
```
