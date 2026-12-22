# edit-scope: check that an edit changed only what it was allowed to

An agent told to change one part of a piece of work (prune one branch, move one prop, shift one heading) can also
move parts nobody asked it to touch: a rerun with a new seed shifts a kept branch, a regrown shape fills an opening
that had to stay clear, a locked size drifts. `edit-scope` compares a neutral part list exported before and after an
edit against the edit's constraints and reports every change outside them
([#2444](https://github.com/scuttletoby/t3code/issues/2444)).

No installer: run from a checkout of the fork. Node's standard library only; CPU only, no model or GPU calls. It
never reads a project's native format: a project adapter exports the part lists.

```sh
node fork-kit/edit-scope/edit-scope.mjs check before.json after.json --constraints constraints.json --out preview/
node fork-kit/edit-scope/edit-scope.mjs check before.json after.json --constraints constraints.json --out preview/ \
  --views-before caps/before --views-after caps/after --views views.json --coverage coverage/report.json
```

Options: `--views-before DIR --views-after DIR` two [matched-views](../matched-views/README.md) capture folders
(with `--views FILE` its expected views and `--tolerance N` its pixel tolerance); `--coverage FILE` a
[view-coverage](../view-coverage/README.md) `report.json` taken after the edit; `--plan-axes A,B` the two axes of the
top-down plan (default `0,1` for 2D bounds, `0,2` for 3D).

Exit codes: 0 pass, 1 a violation, 2 bad arguments or input (nothing is guessed).

## The part list (what a project adapter exports)

[parts.example.json](parts.example.json): `"format": "edit-scope/parts@1"`, optional `params` (named values of the
whole work) and `parts`, each with:

| Field       | Required | Meaning                                                                                      |
| ----------- | -------- | -------------------------------------------------------------------------------------------- |
| `id`        | yes      | A stable ID that names the same part before and after (letters, digits and `._@+/:-`).       |
| `kind`      | yes      | What it is, in the project's words.                                                          |
| `bounds`    | yes      | `{min, max}`, 2 or 3 numbers each, the same number of axes for every part and region.        |
| `hash`      | yes      | The content hash of the part's own data in the native format (any string the adapter makes). |
| `transform` | no       | Its placement in any JSON shape (a matrix, a position and rotation).                         |
| `seed`      | no       | The seed that made it, so a regrown part shows as changed.                                   |
| `params`    | no       | Named values of this part.                                                                   |

Any other field is kept and compared too. A part list with a part without an ID, a repeated ID, or a part without a
kind, bounds or hash is refused (exit 2): an ID is never guessed from a position or a name.

## The constraints

[constraints.example.json](constraints.example.json): `"format": "edit-scope/constraints@1"` and any of:

- `allowed`: `{"change": [...], "add": [...]}`: the parts the edit may change or remove, and the new parts it may
  add. An entry is an ID or a prefix ending in `*` (`limb-2/*`). Nothing may change unless it is listed.
- `protected`: part IDs that must stay exactly as they were. Any difference fails: moved by any amount (`bounds` or
  `transform`), a changed hash, seed or value, or removed. A protected ID that is also allowed is refused.
- `emptyRegions`: `{name, min, max}` boxes no part may enter after the edit (overlap with a size on every axis; a
  part that only touches a face does not count). A part already inside before the edit fails too, marked so.
- `lockedParams`: `{param}` for a value of the whole work, `{part, param}` for one part's value.
- `protectedViews`: matched-views names whose capture must not change (identical, or no changed pixel within the
  tolerance); a missing capture fails.
- `protectedTargets`: view-coverage targets that must not be flagged after the edit.

A protected part or locked value missing from the before list, or a protected target missing from the coverage report,
is refused. Protected views or targets without captures or a report are listed as "not checked", not passed.

## Output

- `report.json`: `pass`, counts, every violation (`rule`: `protected`, `outside-allowed`, `empty-region`,
  `locked-param`, `protected-view`, `protected-target`), what was not checked, the per-part diff and `revert`: what
  restores the before state, per part (`restore` with its before entry, or `remove`) and per locked value (`set`).
  Nothing here changes the work: the project's adapter applies a revert if a person wants it.
- `preview.html`: one self-contained page for T3's HTML preview: the verdict, the violations, a table of changes
  with how to undo each, and a top-down plan of the bounds (before dashed, after solid, regions that must stay empty
  filled), with a link to the before/after sheet.
- `views/`: the matched-views output (`sheet.html`, `report.json`, thumbnails) when captures are given.

The previous `report.json` is removed before anything is written and the new one is written last, each file under a
temporary name and renamed, so a run stopped half-way leaves no report a later reader would trust. An unchanged rerun
(the same input bytes, captures and options) reuses the report and writes nothing. Empty part lists give an empty
pass. Errors in the inputs are found before the output folder is touched.

## General vs project

General here: the part list and constraints formats, the guard, the preview and the use of matched views and view
coverage. A project supplies an adapter that exports a part list from its native format (stable IDs, bounds, hashes,
seeds), the constraints of one edit, and optionally its captures or a coverage report. Native formats, editors,
exporters and approvals stay in the project.
