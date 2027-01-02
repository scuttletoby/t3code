# fork-ci release notes

Read this before you move a pin to a new `ci/vN` (see [Pinning](README.md#pinning)). Newest first. Every release
commit holds this file as main had it, so the entries in the new tag's copy that your pinned tag's copy lacks are what
the move brings:

```sh
git diff ci/vOLD ci/vNEW -- fork-ci/RELEASE-NOTES.md
```

An entry says what changed, and under **Upgrade** what to do before or after the move. An entry without one needs
nothing.

## After ci/v14

### ci-demand: a job cancelled while it waited for a runner is no CI time in `--jobs batch` (#3091)

GitHub gives such a job a start too, so batch mode counted its waiting as running. A run with a cancelled job that has
time between its start and its end is now read by REST, one request each, inside the same limits. Batch pages already
saved are refused by the same rule: until REST has read them, their runs are `runs without jobs` (exit 3) and a day with
nothing else read has `ci_hours` `null`. `export.py` also verifies a skipped release that GitHub no longer lists, and a
release published while the list is read no longer stops it.

**Upgrade**: a reader of `--json` must accept `ci_hours` `null`. With a ledger the old days are corrected by themselves,
up to three older days on each `demand --days` pass. Without one, run `ci_demand.py --since DAY --until DAY` for them.
Then make snapshots that are already `final` again with `scorecard.py --day DAY`.

### board-sync: two pull requests of one issue that close together no longer leave its card on `working` (#3091)

After a run sets a card to `working` it reads the open pull requests again and plans once more.

### issue-state: a pull request says how it behaves on each kind of machine (#3374)

With a new `machines` section beside `state` ([its keys](actions/issue-state/README.md#kinds-of-machines)), `check` wants
a `## Machines` section in the body of a pull request that changes more than documentation, tests and CI: per kind
`works:` and the proof, or `refuses:` and the sentence the person sees. Without that section nothing changes. Set `from`
above the newest open pull request.

### gradle-cache: two publishes at once, or a moved release, never lock two contents of one version (#2918, #2919)

`publish` lists the releases again after its uploads and refuses before it writes the lock when another publish has
uploaded other bytes for the same file. For a new version it now looks in every release a lock row names, not only the
lock's current one. A publish that stopped half-way with two artifacts of one filename can be run again.

**Upgrade**: a new version is refused while a release that lock rows name is gone. Restore the release or drop its rows
with `prune-lock`. You can drop a rule of your own that publishes to one release, each with its own lock file, run one at
a time.

### ci-demand: a job GitHub never finishes no longer keeps the scorecard incomplete (#3305)

A job with a conclusion and an end time is finished whatever its `status` says. A job without them 24 hours after its
run was completed is saved as `result_unknown`, not asked for again and counted in `jobs_result_unknown` (`ci_demand.py`
days, the snapshot's `ci`), with no time or result made up; it is no gap and no reason for exit 3. Younger runs are as
before. Gaps an older version left in the ledger clear on the next `demand --days` passes (up to three older open days
each), or at once with `--since DAY --until DAY`.

### test-select/trace: `wrapper` runs the whole trace behind one command (SkyRPG #2064)

With `wrapper: <command>` the trace command runs once at the end of that command: one place in a queue or one capped
slice for all tests, with strace inside it, so the files the wrapper reads are no test's input. The step fails when the
wrapper ends well without a clean trace. Without it nothing changes.

**Upgrade**: when you set it, take the queue's waiting time out of the step's `timeout-minutes`
([test-select README](actions/test-select/README.md#one-wrapper-around-the-whole-trace)).

### ci-demand: `export.py` verifies the modules of one repository apart (#2740)

New optional `ciDemand.export.module`: a pattern whose group (else match) in a release tag names the module, for a
repository that releases several (`mod-a/v1.2.3+iabc`). With it a release is its whole tag (`releaseTags` has no
group), a skipped release counts only inside its own module, in publish order, and the release tags on one commit are
one deploy: its `verified` row comes once each of its modules has passed, at the latest of them. One append-only
`--smoke` file of whole tags holds every module. Without it nothing changes.

**Upgrade**: when you turn `module` on, delete `releases/<project>/verified.jsonl` once so it is made again from the
smoke file: rows once written stay, and rows a shared list wrote across modules would stay too.

### ci-demand: `export.py` counts a launch only for its own repository (#2740)

A slot-filler launch record now makes an `accepted` row only when its `repo`, else the `OWNER/NAME` given after its
folder (`--launches DIR OWNER/NAME`), is the config's `repo`, so issue 12 of one repository is no longer change 12 of
another. A record with neither is not counted. `--json` adds `launches` (`counted`, `otherRepository`,
`noRepository`). Rows already written stay.

**Upgrade**: give each `--launches` folder its slot filler's config `repo` (`--launches DIR owner/name`); without it the
filler's items that name no `repo` stop counting. Check old `accepted.jsonl` rows against their launches once: a wrong
row stays until the file is deleted and made again.

### ci-demand: `--jobs batch` reads a busy repository inside its share; `export.py` writes delivered rows (#2625, #2740)

`ci_demand.py --jobs batch` (or `ciDemand.jobs: "batch"`) reads the jobs of 50 runs per GraphQL query instead of one
REST page per run, with the reserve and share counted against GraphQL's own limit (`<share-file>.graphql`). Hours,
results, runner minutes and `green` are the same; a batch-read job has no queue wait (`jobs_without_queue_time`).
An incomplete run (exit 3) now also says so on stderr. `export.py` writes `released` (git range), `verified` (t3-golive
journals, smoke results) and `accepted` (slot-filler launches) rows for `scorecard.py`, which now names a stage no
delivered change has (`stage_never_recorded`) and counts a batch page's check runs as jobs.

**Upgrade**: for a busy repository set `ciDemand.jobs` to `batch`. Run `export.py` (from a checkout at the new tag)
before `scorecard.py`, in place of an export that took changes from release notes, with `ciDemand.export` in the
project's config; then name in `ciDemand.scorecard.stages` only the milestones the project records. A caller that maps
exit 3 to 0 must report the stop.

### test-select: a module's own `run_module` is not runpy; a module loaded by a computed name is followed (SkyRPG #3150, #3148)

A bare `run_module(...)` or `import_module(...)` now counts as `runpy`'s or `importlib`'s only when the file imports
it from there (also under an alias or `*`), so a function of that name no longer makes its tests always run. A module
loaded from a path whose last part is computed (`spec_from_file_location(n, os.path.join(TOOLS, f'{n}.py'))`, also
`SourceFileLoader` and `runpy.run_path`) now follows each `.py` file directly in that folder where the folder already
counted as an input, so what that module runs or reads picks the test. Plain reads and listings keep the folder rule.

### issue-state: `check --body-file` judges a body that is not on GitHub yet (#2484)

`check --body-file FILE|-` (with `--pr N` or `--head BRANCH`) gives the same answer as `check --pr N` for a body that
is not posted yet, in one GitHub query at most. The action's inputs are unchanged. agent-guards' `issues-named-guard`
runs it before `gh pr create|edit`.

### test-select: `--changed` reads `git diff -z` output too (#2493)

The `--changed` file may now hold the paths as `git diff -z` writes them (a NUL after each path) as well as one per
line: a NUL in the file says which. A list none of whose paths is a file of the repository (another format, another
repository's list, only deletions) now runs every test instead of picking from paths that match nothing.

### pr-queue and head gate: every armed head is judged again once when the default branch's config changes (#2183 follow-up)

The queue (classic and fast lane) now judges an armed pull request's `head_check` again once per head and config
when it ended under another config than the default branch's: green ones too (a head passed by a looser config, say
`shadow` before `enforce`, no longer merges on that judgement), and in gate App mode, where it dispatches the gate's
caller with the pull request's number. The fast lane never merges a head whose check is still the older config's.
The gate's check run names the config it judged under as its `external_id`. New optional config key
`head_check_dispatch` (pr-queue README, "Config changes").

**Upgrade**: gate App projects: move the gate's pin and the queue's pin to this release, then add
`head_check_dispatch` (the caller workflow's file name; its `workflow_dispatch` input must be `pr`); the queue's
token needs `actions: write`. Gate runs of an older release carry no record and are never judged again. In checkout
mode, keep the head check in a workflow of its own so a green one can be re-run before GitHub's auto-merge acts.

### test-select: the push's before-commit fetch sources the release's `git_retry` (#2251)

The step sources `.github/scripts/fork-git-retry.sh` from the action's own pinned SHA, as the checkout action does,
instead of holding a copy of it that could fall behind the helper.

### pr-queue and head-gate workflows: their sparse checkouts use the checkout action (#2191)

`fork-pr-queue.yml` and `fork-head-gate.yml` check out the toolkit (and pr-queue the caller's config) with
`fork-ci/actions/checkout` instead of actions/checkout, so a connection error in those fetches is tried again. The
caller's config is fetched with the job's token, which no file keeps.

**Upgrade**: the runner needs bash, git and GNU `timeout` (`gtimeout` on macOS), and the queue's `caller` and
`toolkit` folders must be empty before the checkout (the workflow removes them first).

### checkout: a try cut off half-way no longer leaves its index.lock to the next (#2191)

A checkout that `git_retry` cut off at its time limit could leave `.git/index.lock`, and the next try then failed on
it at once. Before a retried checkout, `git_retry` now removes that lock when no process has it open (`lsof`; without
`lsof`, when no `git` process of the user runs); one still held stays.

### ci-demand: the scorecard is made on each event, not once a day

`ci_demand.py --run ID` reads one CI run (a `workflow_run` event) and saves its own page once it is completed.
`scorecard.py` without `--day` now makes today's snapshot so far and every earlier day still open (made before its day
was over, CI pages missing, damaged, or no snapshot since), instead of yesterday only; `--day` accepts today. A snapshot
has `final`, and `--json` has `also_made` (the earlier days of the run) and `runs` (ci_demand.py).

**Upgrade**: replace a daily timer with a run per event (README, "Scorecard"): `--run` for a finished CI run, then
`--days 2`, then `scorecard.py` without `--day`, one run at a time under a lock it waits on.

### pr-queue: the fast lane, `fast`; event triggers; owner bypass for an unrelated red

With the new optional `fast` block (actions/pr-queue/README.md, "Fast lane") a run merges every ready pull request
whose required checks passed, at once, at the head they ran on: no branch update, no re-run, no train. A red required
check that evidence shows the change did not cause (`unrelated`: a check whose paths the pull request does not touch,
nor the `shared` ones (required with `paths`), or the same check from the same workflow red on the base) merges with the owner bypass
(`--admin`) after one follow-up issue per check and pull request (`issue_label`). The bypass first reads the base
branch's rules and refuses when they need anything the queue does not judge (another required check, a review,
signatures, classic protection that binds admins, a ruleset the token may not bypass and more), never takes a pull
request from another repository, counts only the pinned App's runs of a pinned check, waits while any run of a
required check still goes, and reads the pull request again right before the admin merge. Anything unsure waits.
`"ready": "open"` now always needs `authors`. The reusable
workflow now also runs on `workflow_run`, `check_suite`, `status` and `pull_request_target` (never `pull_request`),
and reads the config from the caller's default branch.

**Upgrade**: move the pin first (an older release refuses the `fast` key), adding `fast_lane.py` to a pinned file list.
For the bypass, the queue's token must be an admin's and the branch rules must let admins bypass them. Turn "Require branches to be up to date" off. Swap the
caller's `schedule` for the event triggers in the README's example.

### board-sync: a new action that keeps a Project (v2) board and the issues current on each event

An issue event adds or moves its card (Status and other single-select fields from its labels); a pull request event
adds its card and moves the issues it names; a merge closes the issues it fixes that are still open (with a comment
naming it) and adds a line to their "Current state"; a closed item leaves the board or goes to Done. No timer: it runs
on `issues` and on the `workflow_run` of a secret-free `pull_request` relay, and `backfill` catches a board up once.
Off unless `.t3code/issues.json` has a `board` section. Only pull requests from the repository's own branches by
authors with write access touch issues; an issue reopened after the merge stays open.

**Upgrade**: none for existing users. To use it, add the `board` section, the two workflows of its README, and a
`board-token` that can write the project (a user-owned project needs a classic personal token with `project` and
`repo`, kept as an environment secret limited to the default branch).

### pr-queue and head-check: `head_check` is optional

A queue config without `head_check` now parses (pr-queue, and the head check that reads the same config): without it
there is no head gate, and a push to an armed pull request that is already up to date merges unread.
`head_check_app` without `head_check` is refused.

**Upgrade**: move the pin before you drop `head_check` from the config (an older release refuses a config without
it).

### checkout: a new action, actions/checkout with a retried fetch and checkout (#2191)

A sparse or filtered actions/checkout is a partial clone, and git fetches the files its checkout writes once, with no
retry, so a moment's network trouble failed jobs. `checkout` takes actions/checkout's input names (`repository`, `ref`,
`token`, `path`, `fetch-depth`, `filter`, `sparse-checkout`, `sparse-checkout-cone-mode`) and runs the fetch and the
checkout through `git_retry`. It checks out only into an empty path and keeps no credentials
([README](actions/checkout/README.md)). The release now holds `.github/scripts/fork-git-retry.sh`, which the action
sources.

### head-check and pr-queue: the head check reads the default branch's config now; the queue re-runs one judged under an older config once

The head check (checkout mode) read the queue config from the merge commit's base, and a re-run reuses that merge
commit, so an armed pull request whose check failed before the default branch's config changed (a `review.mode`
switch away from `enforce`) stayed red under the old rules, and the queue passed it over. Now the check asks GitHub
for the default branch's tip (one GraphQL call, retried as its other reads; unreadable: refused, exit 2),
fetches it by sha if the checkout lacks it, and reads the config from it (missing or not parsing: refused, exit 2).
The path rules still diff the head against its merge base. The bare gate (`head_gate`) is unchanged: it already
passed the tip as `--base`. The job writes the config's blob sha as an annotation titled `pr_queue head-check config`
(git's null id when the tip has no config).

The queue re-runs that job, once per head and default-branch config, when the head check is an armed pull request's
only red required check, is a plain Actions job (no `head_check_app`), and its note names another blob than the
config the queue read. The key goes into `STATE.reruns` before the request, so no later run asks again; a check that
cannot be re-run (asked before, record unreadable, refused) is told on the pull request ("was judged under an older
config") with the way out. Green pull requests and other reds are not touched. The record is checked before the
Actions API is read, a finished job's note is kept in `STATE.notes` (read once; a job without one is kept so only
when a later run finds none either), and both files drop what no open pull
request names any more. "Once" is per state file. The reusable workflow `fork-pr-queue.yml` now refuses a run on any
ref but the default branch (a dispatch or push on another branch read that branch's config).

**Upgrade**: move the pin. A caller that starts the queue on another branch than the default one (a dispatch from
a feature branch) is refused now: start it from the default branch. The check's token needs nothing new (it reads the repository already). The
re-run needs the queue's token to hold `actions: write`, as the re-run of an older failed run already did; a queue
that does not run (its updates switched off) re-runs nothing. Reds from a release before this one carry no note, so
the queue never re-runs them, and a re-run by hand runs the old release again (GitHub keeps the run's merge commit
and workflow file): after the move, give each a new merge commit (push, update the branch, or close and reopen the
pull request). The check fetches the tip when its checkout lacks it, with the checkout's credentials, as it already
fetches the read commit (README, Usage).

### test-select: a push picks from the pushed range

A `push` run no longer runs every test: it picks the tests the pushed range (the event's `before` .. HEAD) can reach,
as a pull request picks from its merge base. A push to a tag, a new branch (`before` all zeros), a missing `before` and a force push
(`before` not on HEAD's first-parent line, fetched first when the checkout lacks it) still run every test, and so does
every event other than `pull_request` and `push`. A push run that went red or was cancelled is not tested again by the
next push (nor one GitHub never ran: `[skip ci]`, a `paths` filter, a run cancelled by `concurrency`).

**Upgrade**: keep `fetch-depth: 0` on the checkout. A caller that relied on push runs for its full run runs every
test on a `schedule` (or another event) instead.

### test-select and test-select/trace: `include`, a config split into fragment files; duplicate entries refused (#2068)

The config may name JSON fragment files in the optional `include` (a list of repository globs, for example
`["tools/*/test-select.json"]`). Each tracked fragment adds its `tests`, `inputs` and `always_run` to the config's,
read in sorted path order, so a new tool adds its own file instead of a line in one shared list. A change to a file an
`include` glob matches runs every test, and the trace check counts such a read as covered, as it does the config.
A fragment that is not valid JSON, holds another key, is empty, or is tracked but missing on disk (a sparse checkout
without it) is a config error. With `include`, the config's own `tests` may be empty, as long as the fragments name
at least one.

The config is also stricter on its own: the same `tests` glob, `inputs` test glob or `always_run` glob written twice
is now a config error, where before the later entry quietly joined the earlier one. With `include`, so is one
test file matched by the `tests` of two files (the config and a fragment, or two fragments).

**Upgrade**: before the move, look for duplicate entries in your config (the new release refuses it, and the
selector then runs every test). To use `include`, move both the `test-select` and the `test-select/trace` pins first:
an older release refuses the unknown key. Check the fragments out wherever the selector runs (a sparse checkout must
name the `include` globs), and have your merge gate review the fragments as it reviews the config.

### pr-queue and head-check: `except_rules`, a rule leaves paths to rules further down; glob cap 16,384 (#1966)

A rule may name rules further down in the optional `except_rules`: a changed path one of their globs matches does not
belong to it and goes on down the list. A critical folder can so leave its tests and docs to the light tests-and-docs
rule (no lens) while agent instruction files in it, matched by a rule above tests-and-docs, keep theirs. The gate, the
review kit's plan and T3's lens tools judge it the same way (shared vectors). The order check ignores the key, so it
refuses everything it refused before. A name that is no rule further down, the catch-all rule, a rule with a
non-empty `except_rules` of its own, an entry that is no name, or a name written twice is a config error; `[]` is the
same as leaving the key out. A named rule takes every path its globs match from the rule naming it, so keep its globs
narrow.

The glob cap on a config a pull request writes rises from 2,048 to 16,384 characters in all. The order check compares
every pair of globs, so it now also stops after 1,000,000 search steps (counted, not timed: the same answer on every
machine) and refuses the config. The worst shapes under the caps take under a second on Linux, less than the worst
under the old cap.

**Upgrade**: nothing. To use `except_rules`, add it only once every reader of the queue config has it, or that reader
refuses the unknown key: the gate's pin (an older gate refuses every head), the T3 app (its lens tools) and the
installed fork-kit copy on each machine that plans and merges reviews. Add it in a pull request of its own, after the
pin move: the gate reads the key from the base only. Before a release without the key is pinned again, or an older app
or kit comes back, take the key out.

### pr-queue: a rebased head keeps auto-merge on; a stuck GitHub call no longer leaves it off

The queue and head-check now share one answer for "does this head still carry the review" (`pr_queue.carries`).
Before, the queue accepted only a head that merged the base in, so a head that head-check passed as the read change
rebased (a stacked parent that squash-merged) had auto-merge turned off at the next base move and left off. A `gh`
call that gives no answer within its time (exit 124) on a disarm, update or arm is now read back: the queue goes on
from what GitHub shows, keeps its plan when that is unknown, and never drops the plan or leaves auto-merge off because
a clock ran out.

**Upgrade**: re-arm by hand any pull request an older pin left off with "not the change read" although head-check
passed it.

### head-check: `time-limit` input

A new `time-limit` input (seconds, default `0`: none) bounds the fetch of a read commit and the rebased-change search,
so the check ends with a reason before the job's `timeout-minutes` kills it.

**Upgrade**: a caller whose job has a `timeout-minutes` cap passes `time-limit` (that cap less a margin, such as `540`
for 11 minutes).

### check-record: `write` and `plan` create the folder of `--out`

Before, an `--out` in a folder nothing had made yet (such as `$RUNNER_TEMP/check-record/record.json`) failed the step
with `FileNotFoundError`. Both commands now create the folder first.

**Upgrade**: nothing. A caller that made the folder itself for an older pin may drop that step.

### check-record: no reuse after a fast-forward landing; `compare` keeps a record's part names on one line

`plan` no longer trusts a pull request record whose head reached the base branch by a fast-forward: that head is one of
the base's first parents, so where its commits began is unknown, and a changed record writer in an earlier push of the
pull request could otherwise pass. `compare` puts a record's part names on one log line, as `plan` already did. The
README now asks for the record writer's own job on every event, not only on a dispatch.

**Upgrade**: nothing. A caller that writes records outside a job of their own should move `write` into one.

### head-check and pr-queue: another lens's clean read no longer clears a finding (#888)

Only a later report of the same lens clears that lens's blocker or major (or a listed person's override, as before).
Since ci/v82 a clean read of the head by any lens cleared every older report of another change. Where an agent's
override stood in for the stale lens's read, the head passed though the lens that found the blocker never read the fix.
An override still vouches for a stale read with no finding, but not for an older report with no findings section. No
round count or rebased head is held by this. A report of an older commit with a finding that only an agent's override
covers is now judged STALE: the gate names that lens, and T3's `lens_start` starts it on the head (before, it counted the
override as that lens's read and started nothing, so the head waited for good). The TypeScript port (`lens_arm`,
`lens_start`) and `review.vectors.json` follow. Still open: a later report of the same lens clears its finding whatever
commit it names (#2028).

**Upgrade**: nothing to change in a config. An open pull request that passed only this way is held until the lens that
reported the finding reads the fixed head. Skip ci/v82 if you still pin an older release.

### pr-queue and head-check: `small_change`, no lens for a small change off the critical paths (#1966)

The optional `review.small_change` (`{"max_lines": N}`) makes a change of at most N changed lines (added plus deleted,
`git diff --numstat --no-renames` from the merge base, summed over every merge base) need no lens, when none of its paths counts
for a critical rule and none is a built-in protected path (the queue config, a lens prompt, a workflow). A moved
file counts in full. A binary file, a submodule, a fork CI pin file, an empty change or a count git could not give is
never small. The summary row says `small, lenses none (N changed lines ...; by path:
...)`, or `not small: <why>`. head_check, the review kit's `plan` and T3's lens tools (lens_start and lens_arm, which
count the compare API's lines) read it alike.

**Upgrade**: nothing. To use it, add the key only once every reader of the queue config has it, as for
`pin_only.replaces`: the gate's pin, the T3 app and the installed fork-kit copy. Add it in a pull request of its own,
after the pin move, with a critical rule (before or with the key) for every area that must keep its lenses however
small the change (owner decision #1966): the merge path (the gate, whatever sets the ready label, the project's own
lens and review-rule code), deploy and updates (release and install scripts, the updater, whatever moves a pin),
security (login and tokens, agent guards, dependency and install files such as `package.json`, lock files, `.npmrc`,
`.pnpmfile.cjs`, and the secret-scan config such as `.gitleaks.toml`) and data (database code and migrations). Until
those rules exist, leave the key out. Only the built-in protected paths are kept without one.

### resumable-batch: a new action that keeps the finished parts of a long batch

[resumable-batch](actions/resumable-batch/README.md) runs a list of checks part by part (a mutation run, a content
review) and stores each finished part under the versions it was made from. After a stop only the missing cases run, and
the report is the one an uninterrupted run writes. Stale, unknown and surviving cases are separate numbers. Nothing
uses it until a project adds a config and a step.

### check-record: a record of what a run tested, and a plan that reuses only the parts it proves (#1858)

A new action. `write` records, per part, a digest of its inputs, its result, its coverage, the tools and the sha256 of
its artifacts; `plan` checks a later run against such a record (the producer run, its workflow and record-writing
files on the base, the head, the inputs, tools, coverage, age and artifacts) and names the parts that may skip.
Anything unclear runs. `compare` finds failures a selected run missed against a full run of the same tree; `affected`
lists the parts a local change reaches, for a pre-push hook.

**Upgrade**: nothing. To use it, add the project's config and the two steps (README of the action). A workflow that
records a dispatch (a merge train) must run `write` from a pinned release commit, in a job that runs nothing from the
tested commit.

### head-check and pr-queue: no hold for the round count or a rebased head (owner 12-13)

`rounds.max` no longer fails a head: it only plans how many lens rounds start. A head passes when its latest reads
leave no blocker or major open; a later lens report that reads the head with no blocker and no major (a confirm read
too) clears older reports of earlier changes. A read now also covers a head that is the read change rebased onto the
base, also after a stacked parent squash-merged (exact `git merge-tree` trees); any hunk the read change does not hold
is still a new change. The TypeScript port (lens_arm) and `review.vectors.json` follow.

**Upgrade**: nothing.

### lens comments: a hard-wrapped `not safe to merge` holds the head (#888)

A comment without the lens marker that looks like a report already held the head when `not safe to merge` stood on one
line outside a fenced code block. It now holds it too when the words are hard-wrapped over the lines of one paragraph
("not safe" / "to merge"). A blank line, a heading, a table row, a thematic break, a fenced code block or a new list
item ends a paragraph. The paragraph reads as GitHub renders it: a trailing backslash (a hard line break), a `<br>`, or
a link or tag over a line end reads as the words it shows, and each line and paragraph is read both ways of reading
tags and links (a tag one way hides `not safe`, the other way shows it). A wrapped `safe to merge` makes a comment look
like a report too, so one whose only cue was wrapped is now read at all. An override that is no person's no longer
clears such a comment's findings: `judge_rounds` reads a loose comment without the marker as the scan read it to hold
the head. It can only hold a head that passed before, never pass one that was held.

### ci-demand: `scorecard.py`, time and cost per delivered change

A second command beside `ci_demand.py`, which is unchanged. It reads the pages `ci_demand.py` saved and exported rows
(events, releases, agent runs), and writes a private snapshot per day. It needs a `ciDemand.scorecard` section in the
project's config; without one nothing changes.

### pr-queue: the right way out for an older failed head check or commit status (#1709)

When GitHub kept an up-to-date pull request blocked on an older failed run of a required check, the queue's notice gave
the wrong way out for two kinds of check. Nothing that merges, holds or is re-run changes:

- A `head_check` that is a plain Actions job (no `head_check_app`) was told that the head gate refuses a re-run. The
  notice now says to re-run it by hand in Actions or push.
- A failed commit status with a newer green check run of the same name was told to re-run it in Actions, which has no
  run for a status. The notice now says to run the project's job that posts it again on the head, or push, and names the
  status's `https://` page. `notify_command` gets that page as its link only when it is a page of the repository on
  github.com, else the pull request, as for every notice.

### pr-queue and head-check: `pin_only.replaces`, the project's own rules a pin bump does not keep (#1776)

A rule of the project's own that matches a changed file keeps its lenses in a pin-only change, so a project with a rule
over `.github/**` still needed all of that rule's lenses for a pure pin bump. The optional `pin_only.replaces` (names
from `rules`) lists the rules that give way: a change proven pin-only then needs the `pin_only` lenses and those of the
matching rules that are not named. One lens can be enough, whatever `min_lenses.critical` says: that counts the lenses a
rule lists. Every other change, the weight and what counts as pin-only stay as they are. A name that is not in `rules`,
a name written twice and the catch-all rule (it gives way already) are config errors.

**Upgrade**: nothing. To use it, add `replaces` only once every reader of the queue config has it, or that reader
refuses the unknown key: the gate's pin (an older gate refuses every head), the T3 app (its lens tools) and the
installed fork-kit copy on each machine that runs the gardener or plans and merges reviews. Add it in a pull request of
its own, after the pin move: the gate reads the key from the base only. Before a release without the key is pinned
again, or an older app or kit comes back, take the key out.

### issue-state: a new action that keeps issues true (#1769)

[issue-state](actions/issue-state/README.md) has two commands. `check` reads a pull request body and names what is
missing: each issue it touches as `Fixes #N` or `Part of #N: done S1, S3`, or `No issue: why`. `merge` works merged
pull requests into those issues: it ticks the steps of an issue's state block, adds new ones and closes a finished
issue. Off without a `state` section in the project's `.t3code/issues.json`, so nothing changes for a project that does
not add it. root-cause reads issue links as before; issue-state uses its reader.

### pr-queue and head-check: `pin_only.links`, the review-kit links a pin PR moves (#1746)

A project whose tests hold its links to the review kit to the pin (lens prompts, its review skill, a comment naming
the tag) moves them in its pin pull request, and such a change was never pin-only. The optional `pin_only.links`
(globs) names those files: a changed line there may only move the pin's old tag and sha (or a prefix of the sha, same
length) to the new ones, and the pin itself must move in the same change; anything else is judged by path as before.
The pin files stay pin files whatever `links` matches, no file CI runs (any file under `.github/workflows/`, any
`action.yml` or `action.yaml`) is ever a link file, and the queue config never changes in a pin-only change. The
gate also reads a one-line flow mapping with quoted values in a workflow (`env: { X: "${{ a }}" }`), which it refused
before, so such a workflow's pin bump was never pin-only either. A rule of the project's own that matches a changed
file (such as a `.github/**` rule) still keeps its lenses. fork-kit's gardener check `review-tiers` still judges a
merged pull request by its paths alone: it has only the names, never the lines, so it cannot tell a pin PR from a
workflow change with the same names, and a merged pin-only PR is reported short of the protected paths' lenses. A
follow-up has it read the gate's own judgement instead; until then, settle such a report with a waiver comment (the
check's `waivers` option).

**Upgrade**: nothing. To use it, add `links` only once every reader of the queue config has it, or that reader
refuses the unknown key: the gate's pin (an older gate refuses every head), the T3 app (its lens tools) and the
installed fork-kit copy on each machine that runs the gardener (its `review-tiers` check parses the queue config with
the kit's own gate copy and fails for that project). Upgrade the installed kit before a project adds `links`.

### pr-queue and head-check: `pin_only`, a review class for a change that only moves the fork CI pin (#1714)

With the optional `review.pin_only` key (`{"lenses": [...]}`), a pull request whose every changed line moves the fork
CI pin (a job's or step's `uses: ...@<sha> # ci/vN`, the pin workflow's runtime checkout `ref:`,
`.github/fork-ci.json`, `.t3code/project.json`, and the `uses` of a `reusable` or `actions` entry in
`.github/checkout-state.json`, moved to the pin file's new sha (#1719); sha and tag only, one move up for all, of the
fork CI repository the base names) takes those lenses instead of the critical lenses its workflow files need; a rule of the project's own
that matches the files keeps its lenses. The gate reads both sides of each such file and where each line sits in the
workflow's YAML; anything it cannot prove is a pin swap, or a file the base changed since the branch point, is judged
by path as before, and the summary says why. The gate does not check that the sha is the tag's release commit: the
`pin_only` lens's prompt must ask for that. The review kit's `plan --base` judges it the same way. Without the key
nothing changes.

**Upgrade**: nothing. To use it, add the key only once the gate's pin is at a release that has it: an older gate
refuses the unknown key, and so every head (an older T3 app's lens tools refuse that config the same way).

### git-clean: `keep-objects`, a wipe that keeps the git object store (#428)

With `keep-objects: true` (or `FORK_CI_GIT_CLEAN_KEEP_OBJECTS=true` in a runner's environment), git-clean keeps each
checkout path's `.git/objects` (loose objects, pack/idx pairs) and removes everything else, in `.git` too (config,
hooks, info, refs, index, locks, worktrees, commit-graph, alternates). It writes a minimal config with origin's url,
a detached HEAD and `refs/git-clean/*` refs for the old tips, so actions/checkout reuses the objects and fetches only
what is new. A shallow, partial or half-deleted `.git` is wiped whole, and so is one on which no checkout has
completed since the last keep, one whose HEAD is still the commit git-clean left, and one whose HEAD trees git cannot
read (a broken object, say a loose object a crash left empty, fails one checkout, not every later one). So a job that
checks out the same commit again, detached, or that fetches with `--filter` or `--depth` after its checkout, costs
the next checkout one full fetch ("Job shapes that gain nothing" in the README). The kept objects are not hashed
again, and what one job fetched or wrote stays readable by the next: see "Accepted risk" in
[its README](actions/git-clean/README.md#keep-the-object-store). Opt-in: nothing changes for a caller that does not
set it.

### weakened-tests: a run for an older head leaves the comment alone (#1447)

Before it posts or edits the report comment, the step reads the pull request and checks that the run's `head` is still
its head. A run for an older head (a manual re-run of an old run, a run whose head a push replaced while it ran) writes
only its job summary and warns "comment left alone"; the newer head's run writes the comment. A pull request that cannot
be read, or an empty head on either side, leaves the comment alone too. Each of these warns (`::warning::`), naming
why, so a `head` input that is a short SHA or the merge commit, which never gets a comment, shows. The `head` input
must be the full SHA of the pull request's head (the default is).

### fleet-route: `upstream_sync` is refused together with `"private": true` (#1626)

The upstream-sync check reads the sync tags anonymously, which a private repository refuses, so such a config refused
every push run with "cannot be told". The config check now says so.

**Upgrade:** a private repository whose fleet config has an `upstream_sync` block drops it before the move (a private
repository has no anonymous sync check to make). Otherwise the route step and the dispatcher stop on the config error,
and the run's jobs take the caller's fallback label ([fleet-route README](actions/fleet-route/README.md), step 3):
if your step 3 names a self-hosted label (the README example used to), drop the block before moving the pin, or those
pushes, the upstream sync's code included, run self-hosted.

### pressure-note: a new action for a job's memory pressure numbers (#880)

`pressure-note` runs the release's `.github/scripts/fork-ci-pressure.py` (now in every release commit): `phase: start`
after the checkout, `phase: end` as the job's last step with `if: always()` and `job-status`. A job that did not
succeed leaves the numbers as the notice the one automatic re-run reads. It never fails the job: each failure is a
warning that starts `fork-ci-pressure:`, so the re-run then reads no note of that job. `time-limit` (default 40) must
be the re-run config's `probe_limit_seconds`. Nothing changes for a project that does not use it.

### root-cause: a new action for bug-fix pull request bodies (#864)

[root-cause](actions/root-cause/README.md) reads a pull request that carries a bug label or links a bug or flaky-test
issue of its repository, and names what its body lacks: a **Cause:** part that points at a real `file:line` (a file
the pull request changes or one at its head, and a line within it), and a **Regression test:** part that names a test
file the pull request adds or changes. `mode: report` (the default) only warns; `mode: require` fails the step. Its
caller example also runs on a linked issue's label change and re-runs the linking pull requests' checks (`issue`
input, `actions: write`; one failed re-run, such as a run older than 30 days, does not stop the others). New, so
nothing changes for a project that does not add it.

### git-clean: `heal`, a job-started hook mode that keeps a checkout only after a trusted job (#1460)

`git_clean.py heal` is for a long-lived runner's job-started hook (`ACTIONS_RUNNER_HOOK_JOB_STARTED`). It checks the
workspace as the action does. It keeps the reused checkout only when the host's record says the job that last ran on
the runner was a `push` or `schedule` run (or a dispatch of a listed workflow) of a trusted ref of the same
repository, which used this workspace and finished. `git_clean.py record`, run by the hooks as a separate user, writes
that record. It asks the GitHub API for those facts and for the id of the job on this runner, which it trusts once
only. The job-started hook records a job only when heal passed. Any other job, no record, or dirt (sparse or partial-clone state, a hook, `.git/modules`, a
wipe that stopped half-way) empties the workspace. So jobs after trusted runs do not fetch everything again. The
action (`prepare`) is unchanged, except that a wipe now writes `.<workspace>.git-clean-wiping` next to the workspace
until everything else is removed (where that folder cannot be written, the wipe goes on without it).

**Upgrade:** nothing for the action. To use the hook, set it up as
[git-clean's README](actions/git-clean/README.md#as-a-job-started-hook-heal) says, and drop the `git-clean` step from
the jobs of those runners.

### pr-queue: `priority_labels`, a merge priority by label (#862)

New optional config key `priority_labels`: an ordered list of label names. Among armed pull requests that are behind,
one carrying an earlier label is updated first; ties keep the old order (oldest first). An up-to-date pull request
(or one in merge state `UNKNOWN`) still holds the queue while its checks run whatever its labels, so a priority pull
request never costs another one a second CI run. Labels are read from the pull request list each run: a label added
or removed counts from the next run.
Without the key (or with `[]`) the order and the `gh pr list` call are exactly as before.

**Upgrade:** move the pin first, then add the key: a release before this one refuses the unknown key (exit 2, no pull
request touched). The config has no version number; nothing else changes.

### owner-questions: the owner-question template check (#868)

Each waiting question's body is checked against the owner-question template (`docs/fork/owner-questions.md`): the
job summary's table gets a Template column, the log a `template: owner/repo#N lacks ...` line per question that lacks
parts, and a new output `incomplete` lists them. It only reports; nothing fails and nothing is written to an issue.
Indented code blocks are not read (as fenced ones are not), and a paragraph after the options list does not count as
part of the last option.

**Upgrade:** nothing. A caller that reads the summary table sees a third column; `template: off` keeps the old
summary.

### frame-time: a p99 frame-time gate per scene (#863)

New action: [`frame-time`](actions/frame-time/README.md). It reads a benchmark step's frame times (one JSON file per
run, pooled per scene) for the base build and the change, measured on the same machine, and fails when a scene's p99
frame time is more than `max_slower_pct` percent and more than `min_slower_ms` slower than the base, is over its
`budget_ms`, or was not measured (missing, or fewer than `min_samples` frames). Files from two machines, in a bad
format or given twice, and a scene the baseline has no usable frames of (unless the config marks it `budget_only`),
judge nothing (exit 2).

### deploy: the general deploy flow, project adapters (#856)

New action: [`deploy`](actions/deploy/README.md). It runs build, migrate, install, smoke test and tag for one version
from a project's config of adapter commands. A failed migrate, install or smoke test always runs the project's
rollback; a failed build changes nothing; a failed tag keeps the version. Before a step that changes the live system
starts, a journal in `state-dir` marks its rollback pending, so a run that is killed or cancelled half-way is rolled
back by the next run (or a `mode: recover` step) before anything new starts, and a rollback that fails is tried again
first and blocks new deploys. No rollback and no step starts while a process of an earlier step may still run: a
step's processes are its session's (also work that GNU `timeout` or `set -m` moves to another process group) and
every process that carries its `DEPLOY_STEP_ID` (also a `setsid` helper), and a step is over only when none is left
(SIGTERM, then SIGKILL after 30 s, on a timeout or a signal). The journal records each step's session (leader start
time, boot, PID namespace) before its command starts, so the run after a SIGKILLed one (or `recover`) stops those
processes first; processes it cannot confirm as the step's are exit 73 with nothing run, and the README says the way
out. A journal that cannot be written still runs the rollback it asks for, then exits 74; only that rollback's
session leader holds the deploy lock, never its command or a service it starts. A failed redeploy of the live version goes back to the
good one before it. A flock keeps two deploys of one live system apart (exit 75). A config key or step this release
does not know, and a journal it cannot read, run nothing.

**Upgrade:** none (nothing used it before).

### git-clean: allows the `index.sparse` that checkout's own `sparse-checkout disable` writes (#1259)

`git_clean.py check` refused `index.sparse` in `.git/config.worktree`, which git 2.43 (Ubuntu 24.04) writes when
actions/checkout runs `git sparse-checkout disable` (every checkout without a `sparse-checkout` input). So every
action that runs the check failed its first step after such a checkout. `index.sparse` with a boolean value now
passes; any other value is still refused.

### review rounds: `approach_at: null` is no approach lens

`review.rounds.approach_at` may be `null`: no round requires the approach lens, and `approach_lens` may then be left
out. A missing `approach_at` is still refused, and a config with a number reads as before.

**Upgrade:** every older reader refuses `approach_at: null` and fails closed: a `ci/v36` and older gate fails every
head and its queue stops, a `fork-kit/review` checkout from before this release stops its plan (exit 2), and a T3
server built before this change refuses the config, so its `lens_start` starts no lens on that repo's pull requests.
Before a repo sets `null`: move every pin to this release, update its `fork-kit/review` checkout, and install a T3
build with this change. The fork sets it in this change (its gate runs at its own commit), so there only T3 waits:
`lens_start` stops on the fork's pull requests until a T3 build with this change is installed. T3 now also refuses
the `rounds` values the gate already refused (`approach_at` 0 or 21, `max` below it, an undeclared `approach_lens`);
a config the gate reads needs nothing.

### lanes: a general test-lane pool and claims rule (#890)

New: [`lanes/`](lanes/README.md). `pool.py run` runs one lane's command once its servers are claimed and the pool
admits it from measured free memory, less what lanes admitted a moment ago have not used yet; `claims.py` is the
rule (shared or alone, a waiting restart first on every server it needs, dead holders swept by pid, start time and
process group or by unit, garbage claim files swept, one lock); `contract.py` holds the contract tests a project runs
against its own adapter. The claims folder and the limits a pull request must not loosen come from the runner's
environment (`FORK_CI_LANES_*`), never from the project's config. A lane's cost is the larger of `lane_mb` and its
own measured peaks (kept by config file and lane id). A newer release's claim is swept when its holder is gone and
otherwise holds only the server it names (a lane that needs it waits). Servers are released only once none of the
lane's process group runs (on a signal, and when the command leaves a process running, that is stopped first).
Runner users that share one folder (`FORK_CI_LANES_DIR`, group-writable, not sticky) can use each other's lock and
claims; without it, a lane is refused while another user's lanes run.

**Upgrade:** none (nothing used it before).

### nightly-lock, mutation-report: two scheduled-run tools move in (#936)

New actions, ported from a project's own copies, with project facts as inputs or config.

- **nightly-lock** runs a heavy command under a machine-wide flock, so a long step (a mutation run) and a short one
  (a soak, `first: true`, which goes first) never run at once. The wait is bounded (`wait` or `until`); a give-up exits
  75 with the output `gave_up` naming the holder. The lock is held until everything the command started has ended. A
  lock folder that cannot be used is exit 71, not a traceback. The step `exec`s the tool, so a cancel's signal reaches
  it. A caller now always looks once and says why it waits, and its give-up line names what it saw at its last look.
  A `wait` or `until` that is not finite or is negative (`nan` never ran out) is exit 2, and a holder note that is
  not text no longer crashes a caller that waits.
- **mutation-report** writes the kill rates, the trend and the red issue. It now reads every issue with its title,
  open or closed: a closed rolling issue is reopened with its trend (it was replaced by a new one, and the trend
  started again), two open copies are merged into the oldest and the other closed. Only issues opened by the
  config's `author` (default `app/github-actions`) count: a stranger's issue with the same title is never merged,
  closed or written. Titles, labels and the author come from a config (defaults: no labels). A token that writes as
  another account than `author` fails the step, naming the login to set, and leaves no new issue open.

**Upgrade:** a project with its own copies passes its old lock `name` (and `dir`) and its old issue titles in the
config, so the action continues the same lock and issue; then it deletes its copies.

### owner-questions: a new action that lists and labels owner questions (#887)

[owner-questions](actions/owner-questions/README.md) lists a repository's open owner questions (the label
`status:needs-owner-decision`, or a title starting "Owner question" or "<Topic> Q<n>:", with no "Owner decision:"
answer from the repository's owner, a member or a collaborator newer than its last asking) and, with `mode: label`,
keeps the label on exactly the waiting ones. Its rule is T3's, checked against the same cases. New, so nothing changes for a project that does not add it.

### checkout-state: a lint for checkout state a self-hosted runner keeps (#932)

New action. It fails a workflow whose jobs on a self-hosted runner could leave checkout state in the shared work
folder (a sparse or partial clone, `clean: false`), and asks for a reviewed config entry for each action or reusable
workflow from another repository such a job uses. It fails closed (exit 2) on no PyYAML, no workflow file under its
root, and a config that cannot be read, is a broken link or has a key it does not know. The fleet-route README and
the fleet-watch example now say to drop their sparse checkout (or run git-clean first) on a self-hosted label.

**Upgrade:** a project with its own copy of this lint keeps its config file (same format), runs the action, and
deletes its copy.

### test-select: follow_calls, --check-config; the trace check keeps a cut-off run's results (#935)

A new config key, `follow_calls`, names large shared Python modules whose top-level functions count only for the tests
that can reach them (by name, from every file the test can run or read, folders it lists included; a name it cannot
work out, such as `getattr` or `operator.attrgetter` by a variable, counts the whole module).
`--check-config --runs GLOB...` checks that the config's tests are exactly what the full run runs, with the selector's
own matching and each tracked file once (also during a merge conflict): a project's own copy of that check can go. The trace check prints each test's
result as its trace ends, also writes it to a `report` file (the trace action's new `report` output), and on a cancel
or timeout kills every traced test at once and ends with a `cut off` line (exit 1). Its README example now says why a
skip read failed and uploads the report with `if: always()`.

**Upgrade:** none needed. To use the report, add the README's upload step after the trace step.

### pr-queue, head-check: merge as GitHub's update does; a cancelled re-run no longer hides an old base's red (#924, #1033)

The queue and head-check now merge with `merge.directoryRenames=false` (was `true`), which is how GitHub's update branch
merges (measured): a file added in a folder the other side renamed stays where it was added. So the queue re-arms a
pull request that adds a file in a folder its base renamed after the update, where it was left off with a comment, and
head-check (its same-change test calls the queue's `holds`) now accepts that updated head, where it refused it as not
the change read. Two renames of one folder are still left off. head-check's merged-config check merges the same way: a
base that adds the config in a folder the head renamed now keeps it at its path and is judged on it, where it was
refused as "deletes the config". With `update_when_base_was_red`, a red that only cancelled runs followed is judged by
the base its red run tested, not by the cancelled run's job, which may have no note: such a pull request is now updated
when its base was red and is green now, and the red notice (and `notify_command`'s link) points at that red run, not
the cancelled one.

### pr-queue: every unreadable plan is kept and told once; the cache never raises (#934)

An unreadable or untrusted plan no longer replaces an earlier `STATE.bad`: a later one is kept as
`STATE.bad-<time in ns>`. Every run names each such file in a `::warning::` (shown on the run's page), not only a log
line. With `notify_command` the queue runs that command once for each new one, with kind `bad-plan`, PR `0`, an empty
head and the repository's pull request list as the link; which ones were told is kept in `STATE.told-bad`, removed once
no such file is left, and a name it holds is never given to a new one, so each new one is told. No kept plan
overwrites a file. A `STATE.bad` an older release kept is told once. A cache folder the queue cannot make or list,
or a stale ref lock it cannot delete, is said and the run fetches nothing (as before), without a Python traceback.

**Upgrade:** a `notify_command` that reads `pr` as a pull request number must accept `0` for kind `bad-plan`, or
ignore that kind.

### pr-queue and head-check: only a comment with the lens marker is a lens report (#865)

A comment counts as a lens report only when it carries the lens marker: a line that starts with the lens field
(`lens:`, `lens=`, `lens —`, `lens –`), names a read (`read at` and a hex sha), or has a lens field with a hex sha after
it (Markdown stripped, in code blocks and quotes too). A lens report that is not exactly one valid read still blocks, as
before. A comment that only looks like one without the marker (a `## Lens A` heading, `safe to merge`, `covered:` and
`checks:` lines) and holds no open finding no longer blocks: the run log and the head check's summary name it as
`not a lens report` (a `WARN` row) with the reason. One without the marker that holds an open finding (a `blocker:` or
`major:` line that is not `none`, NOT SAFE on its first two lines or a `verdict:` line, or `not safe to merge` on any
line outside a fenced code block) still blocks, as before, whatever an older or newer read of that lens says: it is
most likely a real report with a broken header. Its reason, first in the head check's, says to post a NEW comment
whose first line is `lens: <name> · reviewer: <who> · read at: <sha>` (editing the marker in does not count) and to
delete the old one or edit it to start with `not a lens` and a colon; it also stops holding once edited so it holds
no open finding (the same people could delete it). The queue posts that reason with the header described in words,
so its comment never looks like a lens report. The head check's check run on the pull request shows the
`not a lens report` row as `warn` too. Comments with the marker read exactly as before. T3's copy (`apps/server/src/fork/reviewRules`) and the review
kit's `check` read the same rule from the shared vectors.

**Upgrade:** a lens report written without the marker now counts for nothing, so a lens that posts one has not
reported: list required lenses (`required-lenses`, or a `review` block in `enforce`) so a missing read still fails the
head check, and have lenses run the kit's `check` before posting. An old comment without the marker that holds an
open finding blocks as it did before this release; one that holds none stops blocking.

### pr-queue: what counts as a `state:` line is gate code (#797)

`review_judge.has_state_line` holds the rule for a lens report's `state:` line (an answer after the colon, outside code
blocks and quotes). The gate still parses `state_line` without enforcing it, so nothing a caller sees changes. The
review kit (fork-kit/review) now imports this rule and the gate's `head_check.changed_paths` instead of its own
copies, so run the kit from a checkout at the release the gate pins (kit README, "Which fork version").

### pr-queue and head-check: every rule hit gives its lenses (#82)

With a `review` block in `enforce`, the required lenses are now the lenses of every rule a changed path counted for,
whatever its weight, not only those of the rules of the heaviest weight hit. An app change plus one critical file needs
the app rule's lens and the critical lenses; before, the critical lenses alone passed it and no lens read the app code.
The weight is still the heaviest hit. T3's copy of the rules (`apps/server/src/fork/reviewRules`) plans the same lenses.
First in the release after `ci/v22`.

**Upgrade:** a config in `enforce` needs more lens reads on mixed changes after the move, and a built-in protected path
(the config, a lens prompt, a workflow) under a lighter rule also needs that rule's lenses. To keep the protected paths
at the critical lenses only, put them in a critical rule. In `shadow` only the summary row changes. `ci/v21` and `ci/v22`
accept the same config but judge mixed changes the old, looser way, so a caller of a config in `enforce` pins this release
or a later one (pr-queue README, "Turning it on: release, pin, then config", step 1).

### pr-queue and head-check: review findings, rounds and `override_authors` (#740)

With a `review` block, the gate also judges the review itself from the lens comments. With `findings: true`, a lens's
newest report needs a findings section (`blocker:` and `major:` lines, or `findings: none`), and a blocker or major in
it fails the head. A round is a lens read of a different own change (a queue update adds none): from
`rounds.approach_at` the approach lens is required, and past `rounds.max` a person decides. The new optional key
`review.override_authors` lists the logins whose override comment counts as a person's (empty or left out: none
does). In `shadow` the check summary only adds a row "findings and rounds (shadow): they would have said: ...". Without
a `review` block nothing changes. First in the release after `ci/v20`.

**Upgrade:** `ci/v20` and older refuse a config with `override_authors`: move every pin first, then add the key
(pr-queue README, "Turning it on: release, pin, then config"). A config already in `enforce` with `findings: true`:
after the move, a required lens whose newest report has no findings section fails the head, so have the lens prompts
write `blocker: none` and `major: none` first, or switch to `shadow` before the move. In both modes a head whose
rounds cannot be judged (an error while reading the lens comments) now fails instead of passing on the old rule.

### handoff-put and handoff-get: a file handed from one job to a later job of the same run (#247)

- New actions [`handoff-put`](actions/handoff-put/README.md) and [`handoff-get`](actions/handoff-get/README.md). put
  wraps a text file as `{format, name, sha, payload}` with the checkout's HEAD and uploads it as the artifact
  `<name>-<sha>` (pinned `actions/upload-artifact`, three days' retention by default, a re-run attempt overwrites
  it, a second producer of the same name in a first attempt is refused with `ok` `'false'`). get
  downloads it from the same run only (pinned `actions/download-artifact`) and writes the payload only when the `sha`
  inside is the checkout's HEAD. Neither fails its step for a missing, refused or forged hand-off: `ok` is `'false'`
  and the consumer falls back to its old `runs-on`, which keeps the fork guard (README, "How the consumer picks its
  runner"). A `path` whose folder is a symlink out of the workspace is refused.
- git-clean's test now also counts an action that runs another action folder's script (handoff-get runs
  handoff-put's `handoff.py`) as one that runs git.

### pr-queue: `notify_command` runs once for each notice on an armed pull request it passes over (#129)

- New optional config keys `notify_command` (an argv list) and `notify_timeout_seconds` (default 30). When set, the
  queue runs the command right after it posted a notice on an armed pull request it passes over (a conflict, a red,
  cancelled or missing required check), with repo, PR number, head, kind, reason and a link as arguments (README,
  "Notify"). The posted comment is the record: a later run, a restart or another runner does not run it again for
  the same head and reason.
- A command that is missing, fails or runs too long is a warning in the run log and never changes what the run does
  or its exit code. No token is passed in its environment, but it runs as the queue's user (README, "Notify").

**Upgrade:** move the pin first, then add `notify_command` to the config: a queue of an older release refuses the
unknown key and touches no pull request.

### git-clean: the wipe stays in the workspace while another process changes it (#428)

- Going back up by `..` must land in the folder the wipe came from (device and inode): a folder moved out of the
  workspace while the wipe is inside it is emptied, and the step stops red there instead of emptying where it landed.
- A read-only folder is made writable without following a symlink swapped in for it (`fchmodat` with
  `AT_SYMLINK_NOFOLLOW`; on glibc older than 2.32, which refuses that for every path, through an `O_PATH` fd as newer
  glibc does itself).
- The workspace is opened from the runner's work folder one name at a time, never through a symlink, so a folder
  swapped for a symlink after the path checks is refused instead of followed. A work folder (`_work`, above
  `RUNNER_WORKSPACE`) that is a symlink is refused.
- A mount point inside the workspace (from `/proc/self/mountinfo`, a bind mount too) refuses the step before anything
  is removed. A folder on another device met during the walk (a btrfs subvolume, a mount made meanwhile) is not
  entered: the step fails with its path.
- Each folder is listed once (a wide folder was re-listed after each child: 6,000 folders took 20 s).
- weakened-tests: the refusal note no longer says the earlier report was for another head (wrong on a re-run).

**Upgrade:** check each self-hosted runner that uses git-clean before you move the pin. Each of these was emptied
before and now fails the step on every job until it is fixed:

- a work folder (`_work`) that is a symlink (for example to a bigger disk): configure the runner with the real path
  (`./config.sh --work <real path>`) or mount the disk there instead;
- a mount point inside a workspace: unmount it;
- a btrfs subvolume inside a workspace: remove it once by hand (`btrfs subvolume delete <path>`).

### pr-queue: a person's auto-merge switch during an update stands (#518)

- The queue reads the pull request right before turning auto-merge off: one that is off by then (or closed) is left
  as it is. It does not rely on GitHub's answer for that: what GitHub answers for turning off an auto-merge that is
  already off is not documented.
- The queue writes its plan as `"unsure": true` before turning auto-merge off and drops that once GitHub answered
  with success. When the turning off answers with an error and the pull request reads back off, or a stopped run left
  an unsure plan, the queue cannot tell whether a person turned it off: it leaves it off, does not update it, and
  says so on the pull request. It never re-arms it, as it did before.
- Right before `gh pr update-branch` the queue reads the pull request again; one armed again (or closed) since the
  queue turned it off is not updated, and the plan stays for the next run, which drops it if GitHub still shows it
  armed or closed and re-arms it if GitHub only showed the queue's own turning off late.
- Not guaranteed (GitHub has no compare-and-set for auto-merge; README, "The queue"): a person's switch-off at the
  very moment of the queue's call, if GitHub answers that call with success; an arm between the last read and
  `gh pr update-branch`; and an arm and switch-off again while the run waits for the new head or before the next run
  finishes a plan.
- A disarm that GitHub applied but gh reported as failed (an HTTP 502) now ends with the pull request off and a
  comment, instead of re-armed by the next run: arm it again with the ready command.

**Upgrade:** nothing. A plan an older queue left has no `unsure` and is finished as before.

### laws: a contract and a small runner for law tests (#464)

- New [`laws/`](laws/README.md): the contract for law tests (a fixed seed in CI, the seed and shortest failing steps
  printed, capped tries, no sleeps, a failure kept as a fixed test before its fix merges) and `laws.py`, its runner
  (Python standard library only, test-side). Projects link to the contract at their pinned tag.
- pr-queue gets its first law test, `pr_queue_laws.test.py`. No action changed.

### pr-queue: the merge check reads a checked copy, never the cache; FSCK_KNOWN out of the cache (#465)

- `git fsck` on the cache ends before the merge check starts (in an update it runs in the background, minutes
  before), and whoever can write the cache could change an object in between. The merge check now runs in a
  repository of its own (`CACHE.merge`, mode `0700`, made new and deleted in every check): each object it reads is
  taken out of the cache through one `git cat-file --batch`, hashed by the queue, and written there only when the
  hash is its name. Copied are the commits the head, the change read and the base reach, and per `merge-tree` the
  trees and blobs that differ between the two sides and their merge bases. Measured on this fork (270,000 objects,
  11,500 commits): about 2 seconds for the commits, 0.1 seconds for a merge of 300 changed files.
- An object that is missing or not what its name says is handled as a failed `git fsck` is: one download from
  scratch and the merge check once more in the same run; a second failure merges nothing in (the run keeps `STATE`
  and the PR comment says so), and a download that fails the same way as the last one is not repeated. One run
  downloads the cache from scratch at most once, whether `git fsck`, a fetch or the merge check asked for it.
- The merge check's object reader has a time limit: a `git cat-file` that owes one answer for 120 seconds is stopped,
  nothing is merged in and `STATE` stays. The queue's other git calls have no limit but the job's.
- If git says anything on stderr or stops in the copy, the whole trees of the merged commits are copied and the merge
  runs once more. A merge git calls clean while it reports an error is not taken as clean (git 2.43 merges a root
  tree it cannot read as an empty one, with exit 0). More than 8 merge bases: not merged, the head is not the change
  read.
- What the last download from scratch failed on is kept in `STATE.fsck-known` (next to the plan, mode `0600`, read
  only as a regular file of the queue's user that no one else can write), no longer in the cache as
  `queue-fsck-known`.
- A `/` or `/.` at the end of `--state-file`, `--cache` or `--lock-file` is dropped, so the copy, `CACHE.new` and
  `CACHE.old-*` are made beside the cache, never inside it; a path that is `/` or ends in `..` is refused (exit 2).

**Upgrade:** nothing to do. A `queue-fsck-known` inside a kept cache is ignored (never read, not deleted): a cache
whose history fails `git fsck` from GitHub itself is downloaded from scratch once more, then the new record stops
the next download. The copy is made beside the cache (`CACHE.merge`), where the queue already sets a broken cache
aside. Only for a queue called with `--cache CACHE/`: a `.new` or `.old-*` an earlier version left inside the cache
is no longer swept: delete it by hand (nothing reads it).

### pr-queue and head-check: the cache's objects are checked before each merge check (#457)

- Before its merge check the queue runs `git fsck` on its cache. git checks an object's hash on only some reads,
  never of a tree or blob `merge-tree` reads: a tree or blob an earlier job stored under one side's name made a real
  conflict merge clean. In an update the check runs in the background, while GitHub updates the branch. A cache
  `git fsck` finds broken, or one a fetch fails on for a reason that is not the network or the login, is downloaded
  from scratch once and checked again; one still broken is not merged in (the run keeps `STATE`, and the PR comment
  says the cache fails `git fsck`). Old formats `git fetch` takes (time zone `+99999`, a tree out of order, an odd
  `.gitmodules`) are ignored; a hash mismatch, a missing object or a corrupt pack never is. A cache that fails the same
  way as right after its download from scratch is not downloaded again: a person must look. A fetch's `git gc` runs
  in the foreground. `git fsck` reads every object on one core: about 28 seconds for 270,000 objects, at most once
  per run.
- The queue's cache and the gate's repository are made with `GIT_DEFAULT_HASH=sha1` and
  `GIT_DEFAULT_REF_FORMAT=files` (every git call gets both), and `HEAD` is written by the queue whatever branch git's
  `init` names (git 3.0 plans `main`). A git that still makes another format (an `[extensions]` section) is refused
  with the extension named: no cache, nothing fetched or merged; in the gate the head's check run fails.
- git calls that reach no remote (the queue's, the gate's `merge-tree`, and `head_check.py` in bare mode) drop
  `GIT_TRACE*` and `GIT_CURL_VERBOSE`, as the fetches from GitHub do; `HTTPS://` counts as https in any case. The
  head check's checkout mode keeps them, as before (a partial clone may fetch from `origin`).
- A plain `http://` remote, a `transport::address` remote and one that starts with `-` are refused: GitHub redirects
  http to https, where git hands the token over, a remote helper runs any program, and git reads `-...` as an
  option. `head_check.py --bare --remote ''` is refused (exit 2) instead of becoming `origin`.
- The gate checks git (2.43 or newer) and its remote before it makes its repository: either problem fails the head's
  check run ("not judged: ..."), with nothing made or fetched.

**Upgrade:** nothing to do. A kept cache is checked on its next merge check (it was made by the same code, so it
passes); a broken one is downloaded from scratch once.

### pr-queue and head-check: no attributes from HEAD; local git calls run no job program (#450)

- Every git call of the queue, the gate and the head check reads attributes from the empty tree
  (`GIT_ATTR_SOURCE=4b825dc642cb6eb9a060e54bf8d69288fbee4904`). In a bare repository git 2.43 to 2.45 read
  `HEAD:.gitattributes`, and git 2.43+ reads `attr.tree`: a cache whose `HEAD` an earlier job pointed at a commit
  holding `* merge=union` made the queue's same-change rule union-merge a conflict.
- The queue's cache must have the `HEAD` the queue writes (`ref: refs/heads/master`, a branch it never makes);
  a cache with another `HEAD`, a symlink, none, or that branch made is rebuilt.
- Only the queue's two fetches keep the job's `GIT_EXEC_PATH` (from GitHub) or `pr_queue.GIT_RUN` (another remote);
  its merge-tree, cat-file and rev-parse calls in the cache run none of them.
- `head_check.py --remote` without `--bare` is refused (exit 2): checkout mode fetches from the checkout's origin.
- git runs with `LC_ALL=C`, so its messages are matched in one language.
- A fetch from GitHub (https) drops `GIT_TRACE*` and `GIT_CURL_VERBOSE`: the trace would write the login header, and
  the gate puts git's error into its public summary.
- A fetch that failed for want of a login says so and names the token (`PR_QUEUE_READ_TOKEN` for the queue, `GH_TOKEN`
  for the gate).

**Upgrade:** the queue, the gate and the head check need git 2.43 or newer (`GIT_ATTR_SOURCE` came in 2.41, and
`merge-tree` with it crashed before 2.43); an older git never merges or judges anything. The queue refuses to start
(exit 2; it reads its config with git first and decides nothing on it), the head check refuses (exit 2), and the gate
fails the head's check run before it makes its repository (#457). A kept queue cache is rebuilt once if its `HEAD` is
not the queue's; nothing else to do.

### pr-queue and head-check: GIT_ATTR_SOURCE and the job's git programs (#442)

- Every git call of the queue and the head check also drops `GIT_ATTR_SOURCE` and `GIT_EXTERNAL_DIFF`. With
  `GIT_ATTR_SOURCE` naming a tree that holds `* merge=union`, the gate's `git merge-tree` and the queue's same-change
  rule union-merged a conflict instead of refusing it.
- The queue's and the gate's git calls drop the job's `GIT_EXEC_PATH`, `GIT_SSH`, `GIT_SSH_COMMAND`,
  `GIT_PROXY_COMMAND`, `GIT_ASKPASS`, `SSH_ASKPASS` and `GIT_ALLOW_PROTOCOL` (`pr_queue.GIT_RUN`) where none can be
  needed: a call that reaches no remote drops all of them, a fetch from GitHub (https) keeps `GIT_EXEC_PATH` only.
  A fetch from another remote (the gate's `--remote`, the head check's origin in checkout mode) keeps them.
- The head check decodes git's output as UTF-8 whatever the job's locale, so a base config that is not UTF-8 is
  "not UTF-8 text" under any locale.
- The queue's config read names the sparse-checkout pattern only when the blob is missing from a partial clone; any
  other `cat-file` failure says git's own error.

**Upgrade:** a job that needs `GIT_ASKPASS` or `GIT_SSH_COMMAND` for the queue's or the gate's fetch from GitHub no
longer gets it: the queue and the gate log in with the run's token (`gh`), as documented.

### pr-queue and head-check: follow-ups of the git config read (#435)

- The queue's config read fetches nothing and is timed. In a partial clone (actions/checkout's sparse checkout) a
  config whose blob the sparse-checkout pattern did not check out was fetched from origin with the token the checkout
  stored, with no timeout. It is now a refusal (exit 2) that names the cause; each git call of the read has 60
  seconds.
- Every git call of the queue and the head check drops the job's `GIT_*` variables that point git at another
  repository, object store, index, config or pathspec rule (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_OBJECT_DIRECTORY`,
  `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_INDEX_FILE`, `GIT_NAMESPACE`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`
  with its `GIT_CONFIG_KEY_*`/`GIT_CONFIG_VALUE_*`, and the like: `pr_queue.GIT_DROP`).
- A base config that is not UTF-8 is a refusal in the head check (exit 2, "not UTF-8 text", as the queue says), not
  a crash (exit 1).
- The case-twin rule also refuses a file, symlink or submodule entry that differs only in case from one of the
  config's folders (`.GitHub` next to `.github/`), and it counts Unicode NFC and NFD forms of a name as one.

**Upgrade:** a caller whose checkout leaves the config's blob out must check the config out. The reusable workflow's
sparse pattern is the config's path, which matches itself unless the name holds `[ ] * ?`, a leading `!` or `#`, a
trailing space or a backslash: rename such a config. A base that already holds a twin of a config folder is not a
lock: pull requests that leave or delete it pass.

### pr-queue: reads its config with git, never from the checkout's file (#424)

The queue now reads its config as the commit checked out at `config` holds it (HEAD): the blob, with `git ls-tree` and
`git cat-file`, never the file on disk. A checkout writes that file through `.gitattributes` (a
`working-tree-encoding=UTF-16` made it UTF-16 and stopped the queue with a `UnicodeDecodeError`; `ident` rewrote it),
and a pull request could add such an attribute without changing the config's own entry, so the head check passed it.
No checkout filter or attribute changes what the queue reads now. A config that is not UTF-8 is a refusal that says so
(exit 2), never a crash.

The head check (and the gate) also refuses a pull request that adds a name differing from the config's path only in
case (`.github/PR-QUEUE.json`, `.GitHub/pr-queue.json`): a checkout on a case-insensitive file system keeps one of the
two, and which one is up to git. A base that already holds one is not a lock: pull requests that leave or delete it
pass.

**Upgrade:** the action's `config` must be a path inside a git checkout whose HEAD commit holds the config as a regular
file (the reusable workflow's checkout does). The queue refuses to start (exit 2) when the path is not in a git
checkout, when the checked-out commit has no config (an edit or a file that is not committed is not read), or when the
config there is a symlink, a submodule entry or a folder.

### head-check: the config a pull request would merge must parse (#388)

The head check (and the gate) now reads the queue config as the merge would leave it: GitHub's merge commit in
checkout mode, `git merge-tree` of the base and the head in bare mode. A pull request is refused (exit 2, with the
reason) when that config:

- does not parse (`config.parse`: not JSON, empty, an unknown or bad field, a key written twice, a bad `review` block
  in any mode), or is in `enforce` with a rule order `enforce` refuses;
- is deleted, or is no longer a regular file (git mode 100644 or 100755): a folder, a symlink or a submodule entry
  is refused, even one whose object is the config's own (the queue reads only a regular file's config);
- is over the caps on a config a pull request writes: 32 KiB, 128 characters per glob in `review.rules[].paths`, and
  2,048 glob characters in all (16,384 since #1966, with a step budget for the order check);
- cannot be read or checked at all (any error is a refusal that names it, never a crash or a pass).

Merged, any of these would leave a base config that refuses every pull request after it, the fix too. A pull request
that leaves the config exactly as the base has it is not read again, so the caps never apply to a base config that is
already bigger. In bare mode, a head that does not merge cleanly into the base is refused too (GitHub cannot merge it
either), and so is a `git merge-tree` that takes over 300 seconds.

This narrows the race of two pull requests that each leave a good config but merge into a bad one; it does not close
it. The check judges a head on the base as of its run, and no trigger runs it again when new commits land on the base
(`edited` fires on a retarget or a title or body edit), so a pass from before the first merge still stands for the
second. Only the ruleset's "Require branches to be up to date before merging" closes it: the second pull request is
then behind, and the update that brings it up to date is a new head, judged on the merged config.

**Upgrade:**

- To delete the queue config, first take its checks out of the branch ruleset; a pull request that deletes it is
  refused.
- A config change that needs more than the caps has to be pushed by an owner.
- After an owner fixes a refused base config by hand, open pull requests no longer need to merge the base first: a
  new run judges them on what they would merge. In checkout mode that takes a new event (a push, a reopen, a title or
  body edit): a re-run of the old `pull_request` job checks out the old merge commit again, which holds the old base.
- A base whose config is a symlink or a submodule entry (only an owner's push can leave one now) refuses every pull
  request. A pull request that makes it a regular file again passes (judged as a new config) only when the link's text
  is itself a config that parses. A real symlink's text is a path and a submodule entry names a commit, so the check
  refuses the fix too ("not JSON"), and an owner has to push the fix by hand, as for any base config that does not
  parse.

### head-check gate: reviews and inline review comments run the gate again (#375, #392, #379)

A new example workflow, `review-trigger.example.yml` ("Head gate review trigger"), runs on reviews and inline review
comments and does nothing but finish. The gate caller runs on `workflow_run` of it and judges the head of the open pull
request whose head branch, head repository and head sha are the run's (the number comes from the API, never from the
run). Two open pull requests on one head (one branch into two bases) are judged once, in the job for the lowest number.
Before this, a review left the check showing the older answer until the next push or issue comment. First in `ci/v15`.
After `ci/v20` (#379, #651), a review run whose head fields are missing or not GitHub's form judges nothing with a
warning (before: a plain log line); a head branch git allows but the gate does not look up (an invisible or joining
character, or longer than 255) keeps the plain line, and "no open pull request has the head" says how many GitHub listed
on that branch.

**Upgrade:** nothing breaks if you only move the pin: a caller without the new trigger never runs on `workflow_run`.
To use it, in one pull request on the default branch, after the pin is at `ci/v15` or later: copy
`review-trigger.example.yml` to `.github/workflows/` unchanged, and add the caller's `workflow_run` trigger, its `if`
(with the event clause) and its `concurrency` from `gate-caller.example.yml`. The pin moves first or in that pull
request: a caller with `workflow_run` pinned to an older release (`ci/v14` or before) is refused on that event (its
guard job fails, nothing is posted). Then do the live check once ([head-check README](actions/head-check/README.md),
setup step 8): post a review on one open pull request and check that the gate ran for it. The GitHub fields the lookup
uses are tested only against fakes.

### pr-queue and head-check: stricter rule order in `review` (#378)

A rule of the same weight above another rule that lacks one of its lenses is now a rule-order problem, and only the
match-every globs of the catch-all rule are exempt (its explicit globs, such as `src/**` in `["src/**", "**"]`, are
compared like any other rule's). Shadow warns, `enforce` refuses.

**Upgrade:** a base config already in `enforce` with such an order is refused after the move, and so is every pull
request, the one that fixes it too. Before you move the pin, check the config with the new release (or switch it to
`shadow`); otherwise an owner has to push the fix by hand.
