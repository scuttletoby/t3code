# Seam entries: one file per upstream file

Fork only. The seam list says which fork lines each upstream file may hold
([updates.md](../updates.md), "Adding a seam line"). Each upstream file's entry is its own file here,
named by the upstream path plus `.json`: the entry for `apps/web/src/main.tsx` is
`docs/fork/seams/apps/web/src/main.tsx.json`. It holds what the entry held in the list's old `files`
map: `why`, `added` and, while lines wait to be added, `announced`. The rest of the list (`pending`,
`forkFiles`, `lost` and their notes) stays in
[`.github/fork-seams.json`](../../../.github/fork-seams.json).
[`fork-seam-check.cjs`](../../../.github/scripts/fork-seam-check.cjs) reads both as one list.

One file per entry, so two pull requests that announce or add lines in different upstream files never
edit the same lines ([#1390](https://github.com/scuttletoby/t3code/issues/1390)). The folder is here,
not under `.github`, because a path under `.github/<folder>/` is a gate path
(`.github/fork-pr-queue.json`), and a seam entry is reviewed like the list was: by the code lens.

Until main's entries move here (a pull request of their own, after the check that reads this folder is
on main), they stay in the `files` map of `.github/fork-seams.json`, and the check reads that layout as
before.

Only entry files (`*.json`) and this page belong here. The check refuses any other file, an entry that
is not JSON or holds a key twice, and a `files` map in `.github/fork-seams.json` next to entry files.

## An open pull request that still edits the old `files` map

Merge `main`; `.github/fork-seams.json` conflicts. Keep main's copy of that file, and write each entry
the pull request added or changed to its own file here (the entry's object, as it was under its path
in `files`). A pull request whose own list still holds `files` is refused with "still holds "files"":
update the branch from main first, which is all one that changes only `pending`, `forkFiles` or
`lost` needs.
