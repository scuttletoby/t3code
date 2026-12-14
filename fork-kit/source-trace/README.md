# source-trace: trace a built output back to its source

Someone sees a problem in a built result: a wrong texture in a packed archive, an oversized model, a changed file in a
build folder. Before anyone edits, they need to know which editable source produced it, what that source overrode,
and what else an edit to it would change. Web pages already answer this (T3's preview pick returns the component and
its source frame); `source-trace` answers it for outputs that are not page elements: built files, entries inside zip
archives (nested too), images, fonts ([#2041](https://github.com/scuttletoby/t3code/issues/2041)).

It never guesses. A wrong guess sends an edit to the wrong file or lets a rebuild wipe a hand edit, so anything without
a clear match is reported as `unknown`.

No installer: run from a checkout of the fork. Node's standard library only, with the
[matched-views](../matched-views/README.md) kit's content hashes, atomic writes, PNG reader and sheet style; CPU only,
no model or GPU calls.

```sh
node fork-kit/source-trace/source-trace.mjs record --sources src/ --outputs build/ --map mapping.json --out trace/
node fork-kit/source-trace/source-trace.mjs query --out trace/ 'pack.zip!textures/stone.png'
```

| Command                                                      | What it does                                                                                                                                                    |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `record --sources DIR --outputs DIR --map FILE\|- --out DIR` | hashes every source and output (and every zip entry), maps outputs to sources, compares with the last record, writes `DIR/provenance.json` and `DIR/trace.html` |
| `query --out DIR [--json] WHAT`                              | `WHAT` is an output path, a source path or a hash (8 to 64 hex digits): which source won, what it shadowed, what else an edit to it changes                     |

## The mapping (what a project adapter supplies)

The project knows how its build works; the tool does not. A project adapter writes a mapping file (or prints it:
`--map -` reads standard input), see [mapping.example.json](mapping.example.json):

```json
{
  "mapping": [
    {
      "output": "pack.zip!textures/stone.png",
      "source": "layers/top/stone.png",
      "priority": 10,
      "copy": true
    }
  ]
}
```

- `output`: a path under `--outputs`; an entry inside an archive is `ARCHIVE!ENTRY`, nested as `a.zip!inner.zip!file`.
  A plain file whose name holds `!` reads the same as an archive entry: keep `!` out of output names.
- `source`: a path under `--sources`. When one folder is inside the other, each is left out of the other's walk
  (`--sources .` with `--outputs build/` works); the same folder twice is refused.
- `role`: `write` (default) when the source is one of several that may write the output: the highest `priority` wins,
  the others are shadowed (overrides). `input` when the output is built from it together with others (all count).
- `priority`: a number, default 0. The project's own rules (pack order, layer order, fallbacks) decide it.
- `copy`: `true` when the winner's bytes are the output's bytes, so the tool can check them.

Without a mapping entry, an output counts as traced only when exactly one source holds the same bytes ("identical
bytes"). An archive without one is an `archive` (its entries are traced one by one).

## What a record says

Each output gets a status:

- `traced`: the winner (or every input) exists.
- `conflict`: two or more sources write it at the same top priority (the mapping does not say which wins), or a `copy`
  output does not hold its winner's bytes (it holds a shadowed source's bytes, or other bytes).
- `unknown`: the mapped winner or an input is missing (the next shadowed source is not taken in its place), or there is
  no mapping and no single source with the same bytes.
- `archive`: a zip archive without a mapping entry.

After a rebuild, the record compares with the last one: an output whose bytes changed while its mapping entries and
their sources' bytes stayed what they were when its previous bytes appeared is flagged **changed without a source
change** (a hand edit or a nondeterministic build: a rebuild would replace it). A record taken between a source edit
and its rebuild does not count as that point, so the rebuild is not flagged (`builtKey` in the map holds the older
key while the output's bytes stay). The flag stays in the map, with the last built hash, until the output is back to
that hash or a source or the mapping changes. Overrides are listed as kept, changed winner or gone.

Mapped outputs that do not exist, and archives or entries that cannot be read (zip64, encrypted, damaged, nested deeper
than four), are listed as problems; they never stop the run.

## Files, reruns and stopped runs

- `provenance.json`: the map. Sorted, no times, so the same inputs give the same bytes; a run that would not change it
  does not rewrite it (the summary says `unchanged`).
- `trace.html`: one self-contained page for T3's HTML preview or any browser: changed-without-source, conflicts,
  unknown outputs, overrides, identical-bytes matches, then the settled matches in a list that opens on a click, gone
  overrides and problems. Each output shows once, with its output, winner (or "expected source" in a conflict) and
  shadowed sources side by side (PNG previews embedded, full colour) and what an edit to its winner or inputs also
  changes, kept apart from ties and shadowed uses; long lists end with the `query` that lists them all. Up to 100
  rows per section; previews only: open the files for full size.
- Both are written under a temporary name and renamed, the page first and the map last: a stopped run leaves the old
  map, and the next run compares with it (and removes the temporary files a stopped run left). A map that cannot be read or is of another version is not trusted: that run
  starts a new baseline and says so.
- Every file is read and hashed on each run.

Exit codes: 0 done (unknowns and conflicts are results), 1 `query` found nothing, 2 bad arguments or input files.

## Not yet

Picking a pixel in a captured image back to an output (needs a region map from the adapter), font fallback and glyph
resolution, texture coordinate passes, and sources inside archives: see [#2041](https://github.com/scuttletoby/t3code/issues/2041).
