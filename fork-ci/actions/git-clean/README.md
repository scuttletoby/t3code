# git-clean

A composite action for the **first step of a job, before `actions/checkout`**. A self-hosted runner reuses its
workspace, and an earlier job may have run pull request code there. That code can write `.git/config` keys that
`actions/checkout` does not reset: `core.fsmonitor` (a command git runs during the checkout's own git calls),
`core.hooksPath`, `attr.tree` with a merge driver, an include of another file. The next job would run them before any
of its own steps runs pull request code.

- **Self-hosted runner:** it empties the workspace (`GITHUB_WORKSPACE`), so the checkout starts from nothing, as on a
  GitHub-hosted runner. Symlinks are removed as links, never followed (a read-only folder is made writable without
  following one either, also on glibc older than 2.32, where it needs `/proc`). The workspace's real path must be its
  own path below the runner's work folder (no symlink from the work folder down), and the wipe then opens it from the
  work folder one name at a time, never through a symlink, so a symlink swapped in after the check is refused, not
  followed.
  - **Mounts:** a mount point inside the workspace (any kind, a bind mount of a folder on the same disk too; read from
    `/proc/self/mountinfo` on Linux) refuses the step before anything is removed. A folder on another device that
    the walk meets anyway (a mount made during the wipe, or a btrfs subvolume, which has its own device but is not a
    mount) is not entered: the step fails with its path. A subvolume stays until someone removes it by hand
    (`btrfs subvolume delete`). A bind mount made during the wipe (that needs root) has the workspace's device: it is
    entered and its source emptied before its `rmdir` fails.
  - **Moves:** if another process moves a folder out of the workspace while the wipe is inside it, the wipe empties
    that folder (it was the workspace's) and stops red there, before it removes anything where the folder now is.
  - Apart from these, nothing outside the workspace is touched. The walk keeps one folder open at a time and lists
    each folder once, so a tree of any depth or width is removed.
- **GitHub-hosted runner:** each job starts on a fresh disk, so nothing is removed.
- **Both:** it then refuses a `.git` at the checkout path whose config `actions/checkout` does not write (below).

The fork-ci actions that read a checkout with git (docs-scope, job-changed, test-select, head-check, weakened-tests,
pr-queue's tested-base) run the same check as their first step, and every git call of theirs runs with no global or
system config or attributes (`GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_ATTR_NOSYSTEM=1`,
`core.attributesFile=/dev/null`) and with hooks, `core.fsmonitor`, the commit-graph and replace refs off. On a refusal
the report-only actions do not fail: tested-base writes no note, weakened-tests reports `status` `refused` and replaces
its earlier comment. The others fail the step. Their `path` input must be relative to the workspace.

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
jobs:
  build:
    runs-on: [self-hosted, build]
    steps:
      - uses: scuttletoby/t3code/fork-ci/actions/git-clean@<release sha> # ci/vN
      - uses: actions/checkout@<sha>
        with: { fetch-depth: 0 }
```

Put it in every job that runs on a self-hosted runner and checks out code, before the first checkout and before any
other step that writes the workspace. With several checkouts, list their paths (`path: | ...`): all of them are
checked.

**Cost:** the reused `.git` is gone, so every self-hosted job fetches its checkout again from nothing (with
`fetch-depth: 0`, the whole history), as a GitHub-hosted job does.

**Where it is not needed:** a runner whose disk does not outlive the job. In this fork that is every GitHub-hosted
job and the fleet runners `fork-tests.yml` routes jobs to: one-job (JIT) runners of trusted runs, each started from a
fresh copy that is removed afterwards (`.github/fork-fleet.md`). `fork-pr-queue.yml`'s `queue` job does reuse its
disk, but it takes no `pull_request` job and its git runs only in its own checked cache (`../pr-queue/README.md`).

| Input  | Default | Meaning                                                              |
| ------ | ------- | -------------------------------------------------------------------- |
| `path` | `.`     | the checkout path or paths (actions/checkout's `path`), one per line |

No outputs. A refusal fails the step, so the checkout and every later step do not run.

## What is refused

- `GITHUB_WORKSPACE` that is not an absolute folder, is a symlink, is not inside `RUNNER_WORKSPACE` (which a
  self-hosted runner always sets), has a real path other than its path below the runner's work folder (an earlier job
  made `RUNNER_WORKSPACE` or a folder below it a symlink), sits in a work folder (`_work`) that is a symlink (configure
  the runner with the real path instead: `config.sh --work <real path>`), holds `HOME`, `RUNNER_TEMP`,
  `RUNNER_TOOL_CACHE` or the action itself, or holds a mount point: nothing is removed.
- A delete that fails (a file of another user, for example from a container), a folder on another device (a mount
  made during the wipe, a btrfs subvolume), or a folder swapped for a symlink or moved out of the workspace during the
  wipe: the step fails with the path. What is left is removed by the next run once the file can be deleted (or the
  mount or subvolume is gone).
- A checkout path that is absolute or leads outside the workspace.
- `<path>/.git` that is a file or a symlink (a worktree or submodule: git would read another repository), or that holds
  `commondir`, `info/grafts`, `objects/info/alternates`, `objects/info/http-alternates` or `info/attributes` (they
  change a commit's parents, add another repository's objects or change how a file merges; `--no-replace-objects`
  does not turn grafts off).
- `<path>/.git/shallow` other than the one a `fetch-depth: 1` checkout writes (exactly the commit of `HEAD`): a deeper
  shallow fetch (`fetch-depth: 2` or more) is refused too. Check out with `fetch-depth: 0` or `1`.
- A key in `.git/config` or `.git/config.worktree` that `actions/checkout` (v4 to v7) and `git init` do not write, or
  one of those keys with another kind of value. Allowed: the core settings of `git init`, sparse checkout (with the
  `index.sparse` boolean that `git sparse-checkout disable` writes on git 2.43), the object
  format, `gc.auto 0`, `maintenance.auto`/`receive.autogc` off (fork CI's test repositories have them from
  `.github/scripts/fork-ci-git-template`), `remote.origin` url/fetch/partial clone, `branch.*.remote`/`merge`, the token header, the LFS
  filter exactly as `git lfs install` writes it, submodule url (`https://` or `git@host:`, as for origin)/active,
  `user.name`/`user.email`. The include
  checkout writes for its token (`includeIf.gitdir:...path`) only to a `git-credentials-<uuid>.config` in
  `RUNNER_TEMP` that holds nothing but the token header. Everything else is refused by name, among it
  `core.fsmonitor`, `core.hooksPath`, `core.sshCommand` (checkout's `ssh-key` with `persist-credentials`: use
  `persist-credentials: false`), `core.pager`, `attr.tree`, merge/diff/filter drivers, `include.path`, other
  includes, `url.*.insteadOf` and `alias.*`.

The refusal says what to do either way: a key an earlier job left needs git-clean before `actions/checkout`; a key
`actions/checkout` wrote itself (`ssh-key` with `persist-credentials`, a deeper `fetch-depth`) needs another input.

## Runs again, stops half-way, old or empty state

- **Runs again:** an empty workspace is emptied again (nothing to do) and passes. A refusal (a symlinked `_work`, a
  mount, a subvolume) repeats on every run until a person fixes it; it never removes anything it refused.
- **Stops half-way:** a delete that fails stops the step red, so no checkout runs on a half-empty workspace. The next
  run removes what is left, at any depth.
- **Old workspace** (from before git-clean, or any earlier job): emptied like any other; a `.git` in it never reaches
  a checkout.
- **Empty workspace:** passes; the actions' own check (`--require`) then refuses a missing `.git`.
- **GitHub-hosted runner:** nothing is removed; the check still runs.

## Not covered

The runner user's own files outside the workspace (`~/.gitconfig`, the system git config) are not removed: the fork-ci
git calls ignore them, `actions/checkout` does not. A runner that takes pull requests from people who are not trusted
also needs a job home that does not outlive the job. The folders above the work folder (`_work`), such as the
runner's install folder, are trusted as they are: a symlink there is followed (the runner's own path may hold one),
so the runner user must not be able to rename them from a job. A bind mount made inside the workspace while the wipe
runs (root only) is entered (see Mounts above).
