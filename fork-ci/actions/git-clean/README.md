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
pr-queue's tested-base, root-cause's prove) run the same check as their first step, and every git call of theirs runs with no global or
system config or attributes (`GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_ATTR_NOSYSTEM=1`,
`core.attributesFile=/dev/null`) and with hooks, `core.fsmonitor`, the commit-graph and replace refs off. On a refusal
the report-only actions do not fail: tested-base writes no note, weakened-tests reports `status` `refused` and replaces
its earlier comment, root-cause's `proof` is `could-not-run`. The others fail the step. Their `path` input must be relative to the workspace.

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

Long-lived runners can keep the `.git` a trusted job left instead: see [As a job-started hook](#as-a-job-started-hook-heal).
Or keep only the object store, after any job: see [Keep the object store](#keep-the-object-store).

**Where it is not needed:** a runner whose disk does not outlive the job. In this fork that is every GitHub-hosted
job and the fleet runners `fork-tests.yml` routes jobs to: one-job (JIT) runners of trusted runs, each started from a
fresh copy that is removed afterwards (`.github/fork-fleet.md`). `fork-pr-queue.yml`'s `queue` job does reuse its
disk, but it takes no `pull_request` job and its git runs only in its own checked cache (`../pr-queue/README.md`).

| Input          | Default | Meaning                                                              |
| -------------- | ------- | -------------------------------------------------------------------- |
| `path`         | `.`     | the checkout path or paths (actions/checkout's `path`), one per line |
| `keep-objects` | empty   | `true`: keep the git object store ([below](#keep-the-object-store))  |

No outputs. A refusal fails the step, so the checkout and every later step do not run.

## Keep the object store

Opt-in. With `keep-objects: true`, or `FORK_CI_GIT_CLEAN_KEEP_OBJECTS=true` in the runner's environment (its `.env`:
to try it on one runner; the input wins when it is set), the wipe keeps each checkout path's git object store and
removes everything else. actions/checkout then reuses the objects and fetches only what is new.

- **Kept:** in `<path>/.git/objects`, loose objects (`xx/<rest of the id>`) and each `pack/pack-<id>.pack` with its
  `.idx`, plain files only.
- **Removed:** every other file of the workspace (tracked, untracked, ignored), and in `.git` everything else: config,
  hooks (the samples too), info (exclude, attributes, sparse-checkout, grafts), refs and packed-refs, index, every
  lock file, logs, worktrees, modules, `objects/info` (alternates, commit-graph), multi-pack-index, bitmaps, `.rev`,
  `.promisor`, `.keep`, temporary packs, symlinks.
- **Written new:** a `config` with `core` (format version, `filemode`, `bare`, `logallrefupdates`; the sha256 object
  format when the old one had it) and `remote.origin` (the old url, which must be one checkout writes, and the default
  fetch refspec); `HEAD` detached at the old HEAD's commit; and `refs/git-clean/<commit>` for HEAD and each old
  `refs/remotes/*` tip. A fetch offers only refs as what it already has (not a detached HEAD), so without them the
  checkout would fetch everything again. They are no branch, tag or remote-tracking ref, but `git log --all` and
  `git for-each-ref` list them.

actions/checkout finds a `.git` with its own url and takes its reuse path: `git clean -ffdx`, `git reset --hard HEAD`
(it writes the old commit's files once more), the fetch (only what is new), `git sparse-checkout disable` (when its
`sparse-checkout` input is empty; it writes the index) and the checkout of the new commit.

**Wiped whole instead** (the next checkout fetches everything, as without the input): a `.git` that is not a folder;
a shallow clone (checkout's default `fetch-depth: 1`: the mode gains only with `fetch-depth: 0`); a partial clone
(`filter`); one with `commondir`, grafts, alternates or `info/attributes`; one without `HEAD`, `config` or `objects`
(half deleted); an origin url checkout does not write; a HEAD that is no commit it holds, or whose trees git cannot
all read; a `.git` no checkout has completed on ([below](#broken-objects)); a clone a job's own `--filter` or
`--depth` fetch made partial or shallow ([below](#gain-nothing)); and every `.git` while
`.<workspace>.git-clean-wiping` is there (a wipe that stopped half-way). A `.git` on no checkout path goes too.

<a id="broken-objects"></a>**Broken objects heal on the next run.** An object a job deleted, or a loose object file a
crash or power loss left empty or cut short, makes the checkout fail (a missing or broken object); it does not write
other files. The wipe cannot see it without hashing every object, so it keeps a `.git` only when a checkout has
completed on it (since git-clean last kept it, when it did). The wipe leaves no index and HEAD detached at a
`refs/git-clean/*` commit. Completed means:

- there is an index;
- every file it lists is in the work tree. A `git checkout` that fails on a broken blob still writes the index and
  moves HEAD, but not that file. git reads a copy of the index in an empty repository, never this one's config;
- HEAD has left git-clean's commit (loose or packed `refs/git-clean/<it>`). A checkout that fails on a broken tree or
  commit moves no HEAD and writes no file, and the steps around it write the index anyway (checkout's own
  `sparse-checkout disable` before it, a `git status` in an `if: always()` step after it). So no file's age tells a
  failed checkout from a completed one of the same commit, and HEAD on git-clean's commit counts as not completed.

Then, for a `.git` it keeps, the wipe checks that git can read every tree of HEAD's commit (`git ls-tree -r`, no
blobs): git 2.43's `checkout --force` that cannot read a tree prints `error:`, exits 0, moves HEAD onto it and leaves
the work tree empty. Otherwise the `.git` is wiped whole and the next checkout fetches everything, so a broken object
fails one checkout, not every later one (with `clean: true`, the default, a checkout that failed and was kept anyway
has moved HEAD onto the broken object: the next checkout's `reset --hard HEAD` fails, and actions/checkout then
empties the folder and fetches everything itself). A broken object the checkout does not read (one deep in the
history) is kept, and fails only the later step that reads it (`git log`, `git merge-base`); run once with
`keep-objects: false` (or empty the workspace) to start again.

<a id="gain-nothing"></a>**Job shapes that gain nothing.** Each of these costs the next checkout on that runner one
full fetch (with `fetch-depth: 0`, the whole history, as without `keep-objects`; nothing worse):

- a job that checks out the same commit again, detached, as the job before it on that runner: a re-run of a pull
  request job, or a second job of the same pull request run that lands on the same runner (the job itself fetches
  nothing; the one after it fetches everything). A checkout of the same commit onto a branch (`push` runs: `-B
  main`) moves HEAD and is kept;
- a job that runs its own `git fetch` with `--filter` or `--depth` after its checkout: that makes the clone partial
  (`remote.origin.promisor`, `.promisor` packs) or shallow, so the next wipe throws the whole store away. Keeping
  such a store would not be sound: its refs reach commits whose blobs or parents it does not hold, and the next fetch
  would take them as had. In this repository: fork-checks (`--depth=1 --filter=blob:none`, `--filter=blob:none`),
  fork-tests' head run (`--depth=2`), and fork-secret-scan, whose `fetch-depth: 0` checkout is partial already
  (`filter: blob:none`) and whose own fetches use `--filter=blob:none`. The jobs that make their own clone (`git
  init`, then a `--filter=blob:none` fetch, `--depth=1` too for `tip`: fork-release, fork-follow, fork-ci-release,
  fork-mobile-android, fork-tests) are partial from the start. `keep-objects` gains nothing in any of them;
- a job that runs git-clean but no checkout, whose checkout fails (a broken object, a network error), or that deletes
  a tracked file.

**Accepted risk: the kept objects are trusted as they are.** git does not hash an object again when it reads one. A
job can change what the next checkout writes without touching its work tree: it rewrites an object file (the blob of
a file of the default branch, say), or it only adds files and changes none: a loose object under a name that is not
its hash, or a new pack and index that hold other content under a name the store already has (git looks in packs, the
newest first, before loose objects). The fetch does not notice either: it fetches only what the kept refs do not reach
already. Only `git fsck` (which hashes every object) would see it, and that costs most of what the mode saves. So
keep-objects removes what an ordinary job leaves (a hook, a config key, a file, a ref, a lock, an index flag), not
what a job that sets out to attack the next one writes. Such a job can do as much without it: it runs as the runner
user, who owns the runner folder (see "Not a boundary against a malicious job" under heal). Use it where pull request
jobs come from people with write access only, as for heal.

**Kept objects survive into the next job.** Whatever a job fetched (another branch, a pull request's commits) or
wrote into the store (a file it `git add`ed, a commit, a stash; objects stay when no ref reaches them any more) is
still there for the next job on that runner, which can read it with `git cat-file`. So every job that shares a
runner's object store needs the same data-access rule: use keep-objects only where each of those jobs may read what
any other fetched or wrote, never where a job handles data the next one must not see.

## As a job-started hook (`heal`)

A long-lived runner can run `git_clean.py heal` from its job-started hook (`ACTIONS_RUNNER_HOOK_JOB_STARTED`) in place
of the action step. A `.git` a job has used cannot be shown to be clean: a job can leave replace refs, skip-worktree
flags in the index or a rewritten object, and the next checkout honours each of them. So heal does not try. It keeps
the reused checkout only when the **host's record** says that the job that last ran on this runner:

- ran trusted code: GitHub says its run is a `push` or `schedule` run of a trusted ref (the default branch) of the
  same repository, or a `workflow_dispatch` run there of a workflow the config lists in `dispatch_workflows`;
- used this workspace and finished (its job-completed hook ran).

Anything else empties the workspace as the action does. That includes a `pull_request` job, no record, a record that
cannot be read or has another format, one of another repository or workspace, one of a job that did not finish, and a
record a job could write. So a job after a pull request job fetches from nothing, and a job after a trusted run
fetches only what is new.

Even after a trusted job, these empty it too, because they break the next checkout or a wipe stopped half-way:

- anything `check` refuses (a key, a `.git` that is not a folder, `commondir`, grafts, alternates, a deeper `shallow`);
- sparse or partial-clone state: `core.sparseCheckout` true, `extensions.partialClone`, `remote.*.promisor` true,
  `remote.*.partialCloneFilter`;
- any entry of `.git/hooks` other than git's own `*.sample` files, or a `.git/hooks` that is not a folder;
- `.git/modules` (a job with `submodules:` fetches again);
- a checkout path that is a symlink or holds files but no `.git`, or an entry of the workspace on none of the
  `--path`s (default `.`: every checkout path the runner's jobs use);
- `.<workspace>.git-clean-wiping` next to the workspace (in `RUNNER_WORKSPACE`, where no checkout writes): every wipe
  writes it first and removes it last.

**Accepted risk:** a trusted run's job is trusted to run only its ref's code. The `.git` it leaves is kept without
any check beyond the list above. So every `push`, `schedule` and listed `workflow_dispatch` workflow that can reach
the runner must check out only its own ref: no `ref` or `sha` input, and no reusable workflow called with one, may
check out other code (a dispatch on the default branch with a pull request's SHA would run that pull request's code
in a "trusted" job). The host checks this before it installs heal and before it lists a workflow in
`dispatch_workflows`. A process of an earlier job that outlived it (the runner's orphan cleanup missed it) can still
write to the workspace after heal and before the checkout. That is also true of the action. A job with
`clean: false` on its checkout keeps the untracked files the trusted job left.

**Not a boundary against a malicious job.** Every job runs as the runner user. In a standard install that user owns
the runner folder, so a job can rewrite the runner's `.env` (dropping both hooks), `.path` or its binaries, which takes
effect at the next runner start and bypasses heal and the record. heal protects a trusted job from what an ordinary
pull request job leaves in the checkout. It does not stop a job that sets out to take over the runner. Run pull
request jobs of people with write access only (collaborators) on these runners, or install the runner so its user
cannot write its own folder (owned by root, with only `_work` and `_diag` writable).

**The record.** `git_clean.py record started` and `record completed` write it. The job-started hook runs `record
started` only when heal passed (`heal --then ...`): a job whose heal stopped is never recorded as trusted, and its
job-completed hook (which the runner runs even then) finds no started record and records nothing trusted. The hooks
run as the same user as the job's steps, so a step could run `record` too, with any values. `record started`
therefore takes nothing from its caller. It asks the GitHub API whether that run is a trusted event of a trusted ref
of the repository with exactly one job in progress **on this runner** (by `runner_id`), and records that job's id.
Every record carries the job ids recorded before (the last 1000), and a job id recorded before is never trusted again.
So a step that names a trusted job GitHub still shows in progress here (the API lags, or the runner was restarted
during that job) gets an untrusted record, and so does a hook that runs twice. heal reads the record only when no
job can write it: an absolute path with no symlink, outside the work folder, a file of another user that the runner
user cannot write, in folders that user cannot write (or sticky ones). So the host runs `record` as a separate user,
which also holds the API token.

**Install a pinned copy.** A hook is not pinned through `uses:`, so the host pins it. Fetch `git_clean.py` from a
release commit by its full SHA, check its hash, and install it where the runner user cannot write. A job runs as that
user, so a copy it can change is a copy pull request code can change. In the example, `runner` is the runner user.

```sh
sha=<release sha>   # a commit of ci/vN, as in Usage
curl -fsSL -o git_clean.py \
  "https://raw.githubusercontent.com/scuttletoby/t3code/$sha/fork-ci/actions/git-clean/git_clean.py"
test "$(git hash-object git_clean.py)" = "$(gh api -q .sha \
  "repos/scuttletoby/t3code/contents/fork-ci/actions/git-clean/git_clean.py?ref=$sha")"   # the blob of that commit
sudo install -D -o root -g root -m 0644 git_clean.py /usr/local/lib/fork-ci/git_clean.py
sudo useradd --system --no-create-home --shell /usr/sbin/nologin fork-ci-record
sudo install -d -o fork-ci-record -g fork-ci-record -m 0755 /var/lib/fork-ci        # the record: readable, not writable
sudo install -d -o fork-ci-record -g fork-ci-record -m 0700 /etc/fork-ci-record     # config and token: not readable
# config.json: {"runner_id": <this runner's id, a number>, "token_file": "/etc/fork-ci-record/token",
#               "repos": {"<owner>/<repo>": ["refs/heads/<default branch>"]},
#               "dispatch_workflows": [".github/workflows/<one without ref/sha inputs>.yml"]}
#   ("api" too on GitHub Enterprise). The runner id: gh api repos/<owner>/<repo>/actions/runners (or orgs/<org>/...)
# token: a fine-grained token with Actions read on those repositories, owned by fork-ci-record, mode 0600
sudo tee /usr/local/lib/fork-ci/record.sh >/dev/null <<'SH'
#!/bin/sh
exec /usr/bin/python3 -I /usr/local/lib/fork-ci/git_clean.py record "$1" --file /var/lib/fork-ci/last-job.json \
  --config /etc/fork-ci-record/config.json
SH
sudo tee /usr/local/lib/fork-ci/job-started.sh >/dev/null <<'SH'
#!/bin/sh
exec /usr/bin/python3 -I /usr/local/lib/fork-ci/git_clean.py heal --record /var/lib/fork-ci/last-job.json --path . \
  --then /usr/bin/sudo -n -u fork-ci-record /usr/local/lib/fork-ci/record.sh started
SH
sudo tee /usr/local/lib/fork-ci/job-completed.sh >/dev/null <<'SH'
#!/bin/sh
exec /usr/bin/sudo -n -u fork-ci-record /usr/local/lib/fork-ci/record.sh completed
SH
sudo chmod 0755 /usr/local/lib/fork-ci/*.sh
# sudo keeps only these variables (record checks their values with GitHub, see above)
echo 'Defaults!/usr/local/lib/fork-ci/record.sh env_keep += "GITHUB_REPOSITORY GITHUB_WORKSPACE GITHUB_RUN_ID GITHUB_RUN_ATTEMPT GITHUB_JOB"
runner ALL=(fork-ci-record) NOPASSWD: /usr/local/lib/fork-ci/record.sh started, /usr/local/lib/fork-ci/record.sh completed' |
  sudo tee /etc/sudoers.d/fork-ci-record && sudo chmod 0440 /etc/sudoers.d/fork-ci-record
printf 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/lib/fork-ci/job-started.sh\nACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s\n' \
  /usr/local/lib/fork-ci/job-completed.sh >> <runner folder>/.env   # then restart the runner
```

The runner gives both hooks the job's `GITHUB_*` and `RUNNER_*` variables. Jobs of these runners then need no
`git-clean` step (that one always empties the workspace). The fork-ci actions that read a checkout still run `check`
themselves. A refusal or a failed delete exits 2, which fails the job before its checkout. Move the pin the way you
move a `uses:` pin (read [RELEASE-NOTES.md](../../RELEASE-NOTES.md) first).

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
- **keep-objects, runs again:** with no completed checkout in between, the `.git` is wiped whole (its objects may
  hold the broken one that stopped the checkout: see [Broken objects](#broken-objects)); after one, its objects stay
  with HEAD at the commit checked out. **Stops half-way:** the wiping file stays until the new `.git` is written, so
  the next run wipes everything. Without it (the folder above the workspace not writable), a `.git` cut off half-way
  lacks its `config` or `HEAD` (or, rebuilt before, the index or work tree of a completed checkout) and is wiped whole,
  or is kept again, once: the run after that keeps it only when a checkout has completed on it.
- **keep-objects, another repository** at a checkout path: its objects stay, and actions/checkout, seeing another
  url, empties the folder itself and fetches from nothing.
- **Old workspace** (from before git-clean, or any earlier job): emptied like any other; a `.git` in it never reaches
  a checkout.
- **Empty workspace:** passes; the actions' own check (`--require`) then refuses a missing `.git`.
- **GitHub-hosted runner:** nothing is removed; the check still runs.
- **heal, runs again:** after a trusted job the checkout is kept job after job (the same `.git`). After any other
  job the workspace is emptied, and the job after it is judged by its own record. **A hook that runs twice** for one
  job: the second `record started` sees that job's id recorded already, so the record is untrusted and the next job
  empties the workspace (only speed is lost). **Stops half-way:** a failed delete or a refusal fails the job before
  its checkout, and `--then` does not run, so that job is never recorded as trusted and the next job's hook empties
  the workspace. The wipe also writes `.<workspace>.git-clean-wiping` next to the workspace where it can and removes it
  last, and the next hook empties the workspace while it is there. Something a job planted under that name (a folder
  too) is removed, not a stop; a folder above the workspace that a job made read-only only means no marker. **Runner
  restart:** a record left at `started` (the runner stopped during the job) empties the workspace. If GitHub still
  shows that job in progress afterwards, its id is recorded already, so no later `record started` naming it is
  trusted. **Old state:** a workspace from before heal, from the action, or from a runner without the record has no
  trusted record and is emptied once. A record of another format, or one with no job id (git-clean before job ids),
  counts as none; the job ids recorded start from the next record. **Empty or new:** an empty workspace passes as it
  is. One the runner has not made yet passes when no symlink leads to where it will be, and is refused otherwise.

## Not covered

The runner user's own files outside the workspace (`~/.gitconfig`, the system git config) are not removed: the fork-ci
git calls ignore them, `actions/checkout` does not. A runner that takes pull requests from people who are not trusted
also needs a job home that does not outlive the job. The folders above the work folder (`_work`), such as the
runner's install folder, are trusted as they are: a symlink there is followed (the runner's own path may hold one),
so the runner user must not be able to rename them from a job. A bind mount made inside the workspace while the wipe
runs (root only) is entered (see Mounts above).
