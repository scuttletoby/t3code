# gradle-cache

The Maven local repository a Gradle build reads (`-Dmaven.repo.local`), built from a reviewed lock
on every run: the same bytes on a fresh runner and on a warm one, and never an older jar from `~/.m2`.

- **The lock** (a project file, reviewed in pull requests) lists every file by path and sha256.
- **The bytes** are assets of a GitHub release in the same repository, named `<sha256>-<file name>`.
  The job's own token can read them, so a runner needs no other secret.
- **The cache** is a per-runner folder of files named by sha256. It saves downloads only: the asset
  list is read on every run, so a deleted asset is red on a warm runner too. A cache that cannot be
  made, read or written (another user's, read-only, a full disk) is a warning, and the files are
  downloaded.

## Use in a workflow

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
- id: m2
  uses: scuttletoby/t3code/fork-ci/actions/gradle-cache@<release sha> # ci/vN
  with:
    lock: core/m2-lock.json # project fact
    cache-dir: ~/.cache/my-ci-m2 # optional: keep an existing warm cache
- run: ./gradlew --offline -Dmaven.repo.local="${{ steps.m2.outputs.maven-repo-local }}" build
```

| Input                | Default                         | Meaning                                                                                                                                                |
| -------------------- | ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `lock`               | required                        | The lock file, relative to the workspace.                                                                                                              |
| `out`                | `$RUNNER_TEMP/gradle-cache-m2`  | The folder to stage into: `$RUNNER_TEMP/gradle-cache*` or a folder inside one. It is removed first.                                                    |
| `cache-dir`          | `~/.cache/fork-ci-gradle-cache` | The runner's cache: an absolute path or `~/...` (expanded to the runner user's home). A relative path is refused. Runners on one machine may share it. |
| `cache-max-age-days` | `30`                            | An entry no row of this lock uses is removed after this many days unused.                                                                              |
| `repository`         | `github.repository`             | Where the release is.                                                                                                                                  |
| `token`              | `github.token`                  | Needs `contents: read`.                                                                                                                                |

Output `maven-repo-local`: the staged folder.

## The lock

```json
{
  "release": "m2-jars",
  "files": [
    { "path": "org/example/core/1.0/core-1.0.jar", "sha256": "<64 hex>", "release": "m2-jars" }
  ]
}
```

A row's `release` says which release holds its asset (default: the lock's `release`). `publish`
uploads new versions to the lock's `release` and writes a `release` into every row; a row without
one gets the lock's only when its asset is there, otherwise `publish` refuses.

## By hand: publish, check, prune

Run these on a machine whose `~/.m2` has the version, with `gh` logged in:

```bash
S=fork-ci/actions/gradle-cache/gradle_cache.py   # from a checkout of the pinned commit
python3 -I $S publish --lock core/m2-lock.json --repo OWNER/REPO org.example:core:1.1   # then commit the lock
python3 -I $S check --lock core/m2-lock.json --repo OWNER/REPO                           # needs GH_TOKEN
python3 -I $S prune-lock --lock core/m2-lock.json --keep org.example:core:1.1 org.example:core:1.0
```

- `publish` uploads the version's jar, pom, module and `maven-metadata-local.xml` (no sources or
  javadoc), then writes the rows.
  - A second run changes nothing. A version named twice gets one set of rows.
  - A row whose asset is gone or unfinished gets that asset uploaded again.
  - A path the lock already has with other bytes is refused, because a version is never reused.
  - For a new path, a listed asset with the same filename and a different SHA also stops the
    whole publish before any upload. Even an unfinished upload counts because it may finish.
    After an interruption, retry with the original bytes. Give a rebuild a new version.
  - Asset names omit the group and directory. If another path owns the asset, its lock row
    must match the release, SHA and full filename. Restore that row if it is missing.
  - The check covers the lock's current release and every release a lock row names, so a version
    that a branch uploaded to the old release before a move is found. It does not search a release
    this lock does not name: a branch from before the move cannot see the new one, and rows dropped
    with `prune-lock` no longer count. If one of those releases is gone, a new version is refused.
  - After its uploads, `publish` lists the releases again before it writes the lock. When two
    publishes upload different bytes for one version at the same time, at most one writes its
    lock. Both can be refused; then publish a new version. Uploaded assets are never deleted.
  - Two publishes that write the same lock file at once can still drop each other's rows. Run the
    one whose rows are missing again; it uploads nothing new.
- `check` downloads nothing. Run it on a schedule, so a deleted asset shows up before a build needs it.
- `prune-lock` keeps the rows of the named versions only. Name every version a build or a rollback
  may still need. It never deletes assets, so older commits still stage.

**Never delete an asset** of a lock that any commit you may re-run still uses: that commit's stage
turns red.

**A full release** (GitHub allows 1000 assets per release), in this order:

1. `publish` a version the lock already has. It uploads nothing new; it writes the current
   `release` into every row that has none (a lock from before per-row releases has none).
2. Set the lock's `release` to a new tag.
3. `publish` the new version. The new release is created only when a new row needs it.

Older rows keep their `release`, and `publish` of an older version still repairs its assets in that
older release, never in the new one. If step 1 was skipped, `publish` refuses before any upload and
names the rows that have no `release` of their own; set the lock's `release` back and start at step 1.

## Troubleshooting

| Message                                                                                                    | Cause                                                                                                                                                                      | What to do                                                                                                                                                                                                                             |
| ---------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `... has no asset <sha>-<file>`                                                                            | The asset was deleted, or a lock row was written without its upload.                                                                                                       | Run `publish` for that version from a machine whose `~/.m2` has the same bytes. Or upload the runner's cached copy: `cp <cache>/<sha> <sha>-<file> && gh release upload <tag> <sha>-<file>`.                                           |
| `the upload of ... never finished`                                                                         | An upload was killed.                                                                                                                                                      | Run `publish` for that version: it replaces the asset (`--clobber`).                                                                                                                                                                   |
| `the asset has digest ..., the lock says ...`                                                              | Other bytes were uploaded under that name.                                                                                                                                 | Delete that asset, then `publish` the version from the machine that has the locked bytes.                                                                                                                                              |
| `the download has sha256 ...`                                                                              | As above, for an asset with no listed digest.                                                                                                                              | As above.                                                                                                                                                                                                                              |
| `GitHub answered 404`                                                                                      | The release is gone, or the token cannot read it.                                                                                                                          | Check `permissions: contents: read`. If the release is gone, recreate it with `publish` for every locked version.                                                                                                                      |
| `... is not empty`                                                                                         | The script was called directly on a folder that has files.                                                                                                                 | Use the action, which empties `out` first, or pass a new folder.                                                                                                                                                                       |
| `... cannot be read` / `no "release"` / `bad path` / `listed twice`                                        | The lock is broken.                                                                                                                                                        | Fix the lock in the pull request. Nothing is staged from a lock that cannot be read.                                                                                                                                                   |
| `GitHub allows 1000 per release (asset limit)`                                                             | The release is full.                                                                                                                                                       | Follow "A full release" above (publish a locked version first, then move `release`).                                                                                                                                                   |
| `... rows have no "release" of their own and the release ... has no asset for them` / `does not exist yet` | The lock's `release` was moved before every row had its own, or such a row's asset was deleted. `publish` cannot tell which older release holds it, so it changed nothing. | Moved: set `release` back and follow "A full release". Deleted: write `"release": "<tag>"` into those rows (the tag the asset was in), then `publish` the version to put it back. Never re-upload an old version into the new release. |
| `a version is never reused`                                                                                | `~/.m2` differs from the lock or a listed asset for the same filename.                                                                                                     | Retry with the original bytes or publish a new version. If another path owns the asset, restore its lock row.                                                                                                                          |
| `It came from another publish while this one ran`                                                          | Two publishes uploaded different bytes for one version at the same time. This one did not write its lock.                                                                  | Publish a new version. The other publish stands if it wrote its lock.                                                                                                                                                                  |
| `after the uploads GitHub does not list ... as finished`                                                   | An upload failed (the text after `gh:` says why), or the new listing does not show it yet.                                                                                 | Run the same `publish` again. It uploads only what is missing.                                                                                                                                                                         |
| `locked rows name the release ..., which is gone`                                                          | A release that holds locked assets was deleted.                                                                                                                            | Restore it by hand, or drop its rows with `prune-lock` if no build or rollback needs them.                                                                                                                                             |
| `out ... must be a folder RUNNER_TEMP/gradle-cache*`                                                       | `out` is outside `RUNNER_TEMP`, is `RUNNER_TEMP` itself, or names another folder there (the runner's own `_*` folders, another tool's).                                    | Use `$RUNNER_TEMP/gradle-cache-<name>`, or leave `out` empty.                                                                                                                                                                          |
| `cache dir ... must be an absolute path`                                                                   | `cache-dir` is relative (it would be a folder in the checkout, wiped on every run).                                                                                        | Use an absolute path or `~/...`.                                                                                                                                                                                                       |
| `WARN: cache ... cannot be used / read / written`                                                          | The cache dir is another user's, read-only, or the disk is full. Stage still works.                                                                                        | Fix the folder's owner or free space; until then every run downloads.                                                                                                                                                                  |

## Python API

A project's tool outside a workflow (a deploy script that stages the same jars) loads this module from the release
it pins, checked by blob id ([`pinned`](../pinned/README.md): `load(config, 'gradle-cache', 'gradle_cache')`).
Callers may import exactly these names; anything else may change in any release.

| Name                                                                 | What it does                                                                          |
| -------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `stage(lock_file, out, gh, cache=CACHE, max_age_days=30, say=print)` | the `stage` step: every lock file into the empty folder `out`, whole or not at all    |
| `check(lock_file, gh, say=print)`                                    | the `check` command: every lock row is a listed, finished asset that matches          |
| `GitHub(token, repo)`                                                | the `gh` argument: the two read calls, with a token that can read the repo's releases |
| `Refused`                                                            | the error for anything that is not as the lock says (nothing is staged)               |
| `CACHE`                                                              | the default cache folder (`$XDG_CACHE_HOME/fork-ci-gradle-cache`)                     |

`publish` and `prune` are commands only: run them with `python3 -I gradle_cache.py ...` (or `pinned.py run`).

## Tests

```bash
python3 fork-ci/actions/gradle-cache/gradle_cache.test.py
```

The fork's `workflows` job runs this test (listed in `docs/fork/ci-tests/`). No test reaches GitHub or
runs `gh`.
