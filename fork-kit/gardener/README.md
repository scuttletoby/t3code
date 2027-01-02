# gardener: a daily report of what has drifted, one issue per project

Agent-run projects drift in small ways nobody is watching: instruction files grow past their budget, a state table
goes stale, merged worktrees and branches pile up, a workflow gets switched off, an installed kit no longer matches
its release. `gardener` runs a list of checks for each project once a day and writes what they find to one report
issue per project, updated in place. It reports; it changes nothing, unless a check's config says `"fix": true`
(and then only what that check documents as its fix).

Linux, plain Python 3 standard library. A systemd user timer runs it every hour; each project runs once a day, in
its own window. The kit also ships [fork-align](#fork-align-every-repository-and-machine-on-the-latest-release),
which keeps every project repository and this machine's kits on the fork's latest release, every 15 minutes.

## What one run does

For each project in the config (or the one `--project` names):

1. **Done today?** The project's state file holds a done marker (the project's day, in its time zone; see
   [Window](#window)). If it is today, nothing happens: no check, no API call, unless the day's report issue is
   still to be written (then that alone is tried again). `--force` runs it again.
2. **Window** (only with `--timer`, which the timer passes): see [Window](#window).
3. **Checks**, one after another, each until it finishes (no clock cuts off a check that works; one that does
   nothing at all for 300 s is hung). A check that fails in any way becomes exactly one finding and the next check
   still runs (see [Checks](#checks)).
4. **Judgment** (optional): with a `model` configured, the findings go to a model (a local one, by design) for a
   draft opinion; see [Judgment](#judgment).
5. **Report**: the full report is saved as `report.md` and the issue's part as `issue.md` in the state folder.
   Then the done marker. Then the report issue is written (see [Report issue](#report-issue)); if that fails, only
   the issue is tried again on later ticks, at most 3 times a day; the checks and the model do not run again.

`gardener run --dry-run` runs the checks and prints both reports (the issue's part and the local one) instead. It writes nothing (no issue, no state, no
done marker), ignores the done marker and the window, and runs checks set to fix with fix off. `gardener check`
reads the config and lists each project and its checks; it runs nothing.

Exit codes: 0 fine (also: skipped, already done), 1 a project's run or report issue failed, 2 the config is
refused.

### Window

Without `quietHours` the project's day is its local date, and the timer runs it once a day, after the `schedule`
time if one is set (else at the first tick of the day). With `quietHours` (which may wrap past midnight) the day
starts when they start: with `22:00-06:00`, 01:00 on the 24th still belongs to the 23rd's window, so one window is
one run, and a tick missed at 23:00 runs at 01:00. The timer runs it only inside them, and a `schedule` inside them
holds it until that time (one outside them is not used).

## Config

The machine file's `"gardener"` section (`/etc/fork-kit/machine.json`, root-owned; [common](../common/README.md)).
A key it does not know, or a value it cannot use, refuses the whole section: a typo is never ignored. Project facts
(repositories, folders, project checks) live only here, never in the kit. An example with placeholder names:

```json
"gardener": {
  "stateDir": "~/.local/state/gardener",
  "gh": "gh",
  "projects": [{
    "name": "example",
    "repo": "OWNER/REPO",
    "reportRepo": "OWNER/REPO",
    "root": "/srv/example/repo",
    "schedule": "03:00",
    "quietHours": "02:00-07:00",
    "timeZone": "Europe/London",
    "model": { "endpoint": "http://127.0.0.1:8080/v1", "model": "example-local-model" },
    "checks": [
      { "name": "context-budget", "options": { "files": { "AGENTS.md": 6000 } } },
      { "name": "worktrees", "fix": true },
      { "name": "review-tiers", "options": { "tiersFile": "ops/review-tiers.json" } },
      { "path": "/srv/example/bin/doc-check", "id": "docs" }
    ]
  }]
}
```

| Key                       | Default                    | Meaning                                                                                                                                                                                                   |
| ------------------------- | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `stateDir`                | `~/.local/state/gardener`  | state folder of the user that runs it; one subfolder per project                                                                                                                                          |
| `gh`                      | `gh`                       | the `gh` command (a name on PATH or an absolute path), with that user's login                                                                                                                             |
| `unitsCheck`              | `true`                     | the `units` check runs in the first project when no project lists it: the daily backstop of failed systemd units ([unit-watch](../unit-watch/README.md) tells within minutes); `false`: only where listed |
| `projects[].name`         | required                   | lower case letters, digits, `.`, `_`, `-`; names the state folder and the marker                                                                                                                          |
| `repo`                    | none                       | `OWNER/REPO` the checks look at (workflows-off's default)                                                                                                                                                 |
| `reportRepo`              | none                       | `OWNER/REPO` of the report issue; none: `report.md` in the state folder only                                                                                                                              |
| `reportLabels`            | `[]`                       | the report issue's labels: set when it is opened, a missing one added back on each update                                                                                                                 |
| `root`                    | none                       | the project's folder: each check runs in it; relative check options are inside it                                                                                                                         |
| `pull`                    | `false`                    | Follow the remote default branch in `root` before the checks (below)                                                                                                                                      |
| `schedule`                | none                       | `HH:MM`: the timer runs the project after this local time; none: any time                                                                                                                                 |
| `quietHours`              | none                       | `HH:MM-HH:MM` (may wrap past midnight): the timer runs it only inside them                                                                                                                                |
| `timeZone`                | the machine's              | for the day and the window                                                                                                                                                                                |
| `thread`                  | none                       | the project's gardener thread id in T3; nothing reads it since T3's fleet activity view went (fork #2167), and a file that sets it still loads                                                            |
| `repair`                  | `{}`                       | `{overdueDays 14, holdHours 6}`: see [Repair record](#repair-record)                                                                                                                                      |
| `brief`                   | `{}`                       | `{rules, files}`: see [Brief](#brief)                                                                                                                                                                     |
| `t3` (beside `stateDir`)  | none                       | `{serverUrl, tokenFile "file:PATH"}`: how the wakes of [Repair record](#repair-record) reach T3; none: the brief lists them                                                                               |
| `model`                   | none                       | `{endpoint, model, timeoutSeconds 120, maxFiles 5, maxFileBytes 20000}`                                                                                                                                   |
| `checksFile`              | none                       | a path in `repo` holding the project's whole check list, read from GitHub at its default branch on each run, in place of `checks` (giving both is refused; below)                                         |
| `checks[].name`           |                            | a general check of this kit (below)                                                                                                                                                                       |
| `checks[].path`           |                            | a project's own check: an absolute path or `~/...` (exactly one of the two)                                                                                                                               |
| `checks[].id`             | the name, or the file name | names the check in the report; unique per project                                                                                                                                                         |
| `checks[].options`        | `{}`                       | given to the check as it is                                                                                                                                                                               |
| `checks[].fix`            | `false`                    | the check may make its documented fix                                                                                                                                                                     |
| `checks[].publicText`     | `false`                    | a project's own check: its text and fix (masked) go to the issue; see [Report issue](#report-issue)                                                                                                       |
| `checks[].timeoutSeconds` | none                       | 1 to 3600: a hard cap, only for a check that needs one (say why in its entry). Without it a check runs until it finishes, and is stopped only when hung (below)                                           |

A check is **hung** when it and every process it started do nothing at all for 300 s: no output, no CPU time, no
bytes read or written, no process started or ended. Then it is stopped with its children, as one failed-check
finding. No clock stops a check that works.

`checksFile` holds a JSON object with `checks` (a gardener project entry kept in the repository works as it is),
checked like the machine file's list. It is read on every run, so the list that runs is the one the project merged
and no copy on a machine goes stale. A file the gardener cannot read, or refuses, is one
`gardener.checks-file-unreadable` error: none of its checks run that day, and no old list runs in their place.

Paths starting with `~/` are in the home of the user that runs the gardener.

`unitsCheck` is new in the release of [#1733](https://github.com/scuttletoby/t3code/pull/1733), and the gardener
refuses a key it does not know (the whole section). Upgrade the gardener before the machine file sets it, and take
the key out before rolling the gardener back to an older release. Leaving the key out gives the same default.

`pull` is for a dedicated clone. The service writes files private to its user. Before the checks, the gardener
fetches the upstream and verifies that the local branch and its upstream both match the remote's current default.
It fast-forwards without merging, rebasing or stashing. As with a plain Git fast-forward, an untracked file in
the way stops the update unless it is ignored.

After a rewrite, the gardener uses `git reset --keep` only if a branch or `fork-follow/pre-*` tag still advertised
by that remote contains the old HEAD. Any such tag can prove this, even after several rewrites. A local tag left
after a remote deletion cannot. The gardener checks for tracked edits before and after fetching. A detached HEAD,
wrong branch, missing upstream, empty clone, local-only commit or Git error gives one `gardener.root-not-pulled`
warning. The reason stays in the local report. Checks still run on the checkout as it stands. A dry run never pulls.

A run interrupted after fetch can try again from the same checkout. Git locks are never removed automatically.
Resolve a leftover lock or any partial checkout before retrying. Once HEAD matches the upstream, no checkout is needed.

## Checks

A check is any executable. It gets one JSON object on stdin:

```json
{
  "version": 1,
  "project": { "name": "example", "repo": "OWNER/REPO", "root": "/srv/example/repo" },
  "check": "docs",
  "options": {},
  "fix": false,
  "today": "2026-11-23",
  "gh": "gh",
  "cacheDir": "/srv/example/state/example/cache/docs",
  "dryRun": false,
  "timeoutSeconds": 120
}
```

`cacheDir` is this check's own folder in the project's private state folder, kept between runs (the check makes it
when it needs it); in a dry run (`dryRun` true) a check writes nothing there. `timeoutSeconds` is the check's own
`checks[].timeoutSeconds` when its entry sets one, after which the runner stops it (a check with a deadline of its own
keeps under it), else null: the check runs until it finishes. All three came later in version 1: read them with
`.get()`.

It runs in the project root, in a process group of its own. It prints one finding per line on stdout and nothing
else (notes go to stderr), and exits 0:

```json
{ "id": "docs.stale", "severity": "warn", "where": "docs/setup.md", "text": "...", "fix": "..." }
```

`id`, `severity` (`error`, `warn` or `info`) and `text` are required; `where` (a path relative to the root, or
`OWNER/REPO: path`, `#N` for a pull request or issue of the project's repository, ...), `fix` (what a person does about it) and `key`
(its stable name, see [Repair record](#repair-record)) are optional. Nothing else. An `id` is a letter or
digit, then up to 99 letters, digits, `.`, `_` or `-`. Python checks can use `gardener.contract.read_context()`
and `emit()`.

A check that cannot start, exits non-zero, runs past its timeout, prints a line that is not a finding or more than
256 KiB becomes **one** finding `gardener.check-failed` (severity error) naming why; nothing else it printed is
used. Its output is read as it comes: past 256 KiB, or past its timeout, the check and everything it started is
stopped, so a check that prints without end costs no memory. Only the last 4 KiB of its stderr are kept, for the
local report. An error inside the gardener itself on one check is one such finding too, and the next check runs.
More than 200 findings are cut to 200 and one `gardener.more-findings`.

### General checks

All report only, and none needs root. Options as in each script's header.

- **align**: the last result of [fork-align](#fork-align-every-repository-and-machine-on-the-latest-release)
  (`state`, default `~/.local/state/fork-align/latest.json`): repositories behind the latest release, holds with no
  end (an error) or expired, bump pull requests closed without merging (an error), kits behind and failed kit
  upgrades (an error), the T3 build behind, skill copies that differ, and a result older than `staleMinutes` (90).
- **cleaner-daily**: the last whole run of the [cleaner](../cleaner/README.md) (`fork-cleaner daily`), from its status
  file (`statusFile`, default `~/.local/state/fork-cleaner/daily/last.json`). A run that ended 1 (something failed or
  could not be read: the paths are named) or 2 (it refused to run, for example while an old timer is on) is
  `cleaner-daily.failed`, an error; a broken one is `cleaner-daily.unreadable`. The hourly timer runs whole only on a
  low disk (finished checkouts go on their events, [checkout-cleanup](../checkout-cleanup/README.md)), so an old
  status, or none, is no finding (`maxAgeHours` and `installed` are read and ignored). This is how a failed run
  reaches the orchestrator on a machine whose machine.json has no alert channel. Never fixes.
- **context-budget**: instruction files (`files`: `{path: bytes}`), memory indexes (`memoryIndexes`: size,
  `indexMaxChars` 6000, lines over `indexMaxLine` 160, entries whose file is missing, files the index does not
  list) and skills (`skillDirs`: each `*/SKILL.md` against `skillMaxBytes` 8000; a missing or broken one is a
  warning). Near a budget (`warnRatio` 0.85)
  is a note.
- **facts**: `facts --check --no-records` of the [agent-guards](../agent-guards/README.md) kit, in the project
  root: the machine's state tables and this project's, never `--all` (other projects' rows may be private). The
  issue names rows only of a table inside the repository; the machine's tables are only counted. Not installed:
  one note.
- **worktrees**: git worktrees and local branches (`repos`, default the root) that are merged into the base
  (`base`, default `origin/HEAD`, else `origin/main`, else `main`) or whose pull request GitHub reports merged
  (squash merges included; a gone upstream alone is reported as `upstream-gone` without a delete hint), and unmerged
  worktrees whose last commit is older than `staleDays` (14). `ignore`: branch patterns. No fetch: "merged" is as of
  the last fetch (plus GitHub merged PR check when `origin` is on GitHub). A worktree with no work of its own yet (or
  tracking the base itself) is not "merged"; a non-worktree local branch with no upstream whose tip is an ancestor of
  the default remote branch is "merged". Fix hints quote every name, keep a leading `~/` expandable, and delete with
  `git branch -D` behind `git merge-base --is-ancestor` on the ref the merge was checked against (`git branch -d`
  checks HEAD instead, and refuses from a checkout on another branch), or alone only after GitHub confirms a merged PR
  covering the branch's tip. They never suggest removing a dirty worktree (`worktrees.dirty`, warn, its files listed)
  or a worktree/branch used by a live T3 thread or process. A thread is live while it is not settled, or a run, request
  or wait of it is open, or a child of it is live: a settled thread with nothing open holds nothing back. With `fix`
  (and not `--dry-run`), it runs `git worktree prune` (records of worktrees whose folder is gone) and safely removes
  an unlocked merged worktree (without `--force`,
  keeping the local branch) only when GitHub confirms a merged PR covering the branch tip, the worktree is clean with
  no git operation in progress, it holds no ignored file other than build output such as `node_modules` (the removal
  deletes ignored files, so an ignored `.env` keeps it), no live process uses it, and no live T3 thread is bound to
  it; everything else stays report only. Each ref and tip is its own repair record, so a branch merged after the last
  cleanup is new, never
  "regressed"; a merged worktree in use is `worktrees.merged-in-use`, so its warning once the use ends is new too. When
  GitHub does not answer, `worktrees.partial` (warn) says so and the run closes no record.
- **tool-turns**: whether this machine's Claude Code sessions batch their tool calls. One row (`tool-turns.week`,
  info) for each of the last two complete ISO weeks and the running one: tool turns, calls per tool turn, and the runs
  of single-read turns (2 or more turns in a row that each made one read-only call). When the turns in such runs, per
  100 tool turns, did not drop from one complete week to the next, `tool-turns.nudge` (warn) says to lower
  `batchNudge.afterTurns` to 2, unless it is that low already. It counts with the code and settings of the
  [agent-guards](../agent-guards/README.md) kit's `batch-nudge` hook (`agentGuardsKit`; not installed: one note, too
  old: the check fails), so like the hook it leaves out sub-agents. `transcripts`: folders of transcripts, default
  `["~/.claude/projects"]`; name each account's. It reads all transcripts changed in those weeks every run: give it
  time in its `timeoutSeconds`. Each machine's gardener reports its own sessions. Never fixes.
- **units**: systemd units whose last run failed (`units.failed`, error: its result, exit status and since when), so
  a timer's daily job that fails every day is in the daily report instead of only in its journal. `units` names the
  services to check (the service a timer starts, not the timer; one the manager does not know is `units.missing`,
  warn; a name without its suffix is a service and an alias is its unit, as systemctl reads them); without it, every
  failed unit of `scopes` (`["user"]`, also `"system"`), leaving out the transient units `systemd-run` names
  `run-u<N>` (`run-u<digits>.<suffix>` only: a failed one stays failed until `reset-failed`; `transient: true` counts
  them). Other `systemd-run` names such as `run-r<hex>`, and `run-u9backup.service`, are still counted. `ignore`: unit
  name patterns. `timeoutSeconds` (60): how long all the systemctl calls of one run may take together (one deadline,
  up to four calls); keep it under the check's own `checks[].timeoutSeconds` where its entry sets one, so its
  one-line message shows instead of the runner's generic one. A oneshot job stays failed until its next run, and the
  next good run clears the finding. A service manager that cannot answer, or hangs, fails the check, never "nothing
  failed". Fix hints quote unit names. Findings have no `where`, so the issue only counts them; the local report
  names each unit and how to read its log. Never fixes (no start, stop or reset).
- **waiting-list** (report only, even with `fix`): add `{"name":"waiting-list"}` to the project's checks. Reads
  open issues with `label` (default `status:needs-owner-decision`). Set `decisionPrefix` to match the project's
  owner-question rule when renamed. Reports reversible technical choices for the orchestrator. Marks “Check again”
  for later decisions or closures on linked same-repository `#N` issues and default-branch changes to backticked
  file paths. Uses the latest question or recommendation from a trusted commenter, otherwise the issue. More than
  16 references triggers manual review. These are hints. Only the [issue event action](../../fork-ci/actions/owner-questions/README.md)
  changes labels.
  To include local machine steps and link cards, set both `stateDir` (the server's state directory) and
  `projectId` (its local T3 project ID) in the check's `options` on that machine. Reads open steps and waiting
  link cards on active threads. After seven days, reports those whose ID no run message in that thread named in
  the past seven days. The local report identifies the thread and card. Public reports only count them. A missing
  step file means no steps. An unreadable database or unknown step format fails the check.
  With `stateDir` set, the “Check again” marks of the project's `repo` are also saved in
  `<stateDir>/question-checks/`, where that server's “Waiting on you” page reads them. A dry run saves nothing. A
  failed GitHub read keeps the last run's marks.
- **label-hygiene**: open issues of `repos` (default the project's `repo`) that still carry `status:needs-labels`
  (the [label check](../labels/README.md#status) flagged a missing required group and nobody fixed it:
  `label-hygiene.needs-labels`, warn) or no label at all (the issue-labels workflow did not run for them:
  `label-hygiene.unlabelled`, warn), one finding of each per repository with the issue numbers (no titles). One bulk
  read of the open issues per repository. Never fixes: which labels fit needs judgement.
- **workflows-off**: GitHub Actions workflows of `repos` (default the project's `repo`) that are switched off, by
  hand or for inactivity; `ignore` lists workflow files meant to be off. One API call per repository. Never fixes:
  a workflow someone switched off is never switched on by a tool.
  With `keepOnStatus` (the path of [schedule-kick](../schedule-kick/README.md#keep-on-turn-workflows-back-on)'s
  `keep-on-status.json`, absolute or `~/...`; no API call for it) the report is the one place that shows each
  keep-on entry of these repositories:
  - a status that is missing, unreadable or of another version (`workflows.keep-on-unreadable`, warn), or whose last
    pass is older than `keepOnMaxAgeMinutes` (1 to 10080, default 30: `workflows.keep-on-stale`, warn) or more
    than 5 minutes in the future (a wrong clock: `workflows.keep-on-future`, warn): keep-on has stopped, or may
    have, and a workflow switched off since then stays off;
  - a last pass that failed as a whole (it broke, or the config was refused): one warning that quotes its error
    (`workflows.keep-on-failed`), and the off workflows are reported as if keep-on were not configured;
  - an entry's errors (`workflows.keep-on-error`, warn), pauses for the API budget and its warnings (notes);
  - a repository with workflow files that keep-on has no entry for (`workflows.keep-on-none`, note);
  - an off workflow its entry's `off` list names is a note with the reason (`workflows.off-meant`), not a warning;
    one held since an `every` entry's first pass stays a warning that says keep-on holds it and why.

  Targets of other repositories in the same status file are left to the project that reads them. Findings name
  the status file by its base name only (the report may be a public issue).

- **ci-cost**: what GitHub Actions spent on the project's own repository's pull requests merged in the last `days`
  (7, from today's UTC date; `branch`: only those into one base branch). A pull request's cost is the job time of
  the runs on its head branch from its opening to its merge (runs of its head repository only): every job of every
  attempt, completed minus started, skipped jobs not counted. That is runner time, not billed minutes. Earlier
  attempts of a re-run run are re-run time; the last attempt of a cancelled run is cancelled time.
  `ci-cost.summary` (info) gives the pull requests, job minutes (total, median, most), runs, re-runs and cancelled
  runs with their minutes. Thresholds, all off by default: `maxMinutesPerPr` (`ci-cost.pr-over`, warn, `#N`),
  `maxRerunShare` and `maxCancelledShare` (a share of the window's runs, 0 to 1: `ci-cost.reruns`,
  `ci-cost.cancelled`, warn). GitHub REST: `gh api rate_limit` (free), the closed pull requests newest first until
  one was updated before the window, then per merged pull request its branch's runs and per run its jobs, at most
  `maxCalls` (600) calls a run, none below `minRemaining` (1000) left this hour; give the check about half a second
  a call in its `timeoutSeconds`. The cache (in `cacheDir`) keeps each finished run's job time and each pull request
  whose runs were all finished, so a day's run reads only what was merged since, plus the runs listing of each pull
  request merged in the last 2 days: a run re-run or updated after it was read is read again. A run still going is
  read again next time, and the report says so (`ci-cost.partial`, warn: its pull request's minutes are of the
  finished runs only). A run cut off by `maxCalls` or `minRemaining` reports what it read (`ci-cost.partial`) and the
  next run goes on. A GitHub error fails the check and writes nothing; an old, broken or other-repository cache (one
  holding a time that is not a valid time, too) is read as empty and rewritten, a newer one is not used and not
  overwritten. Never fixes.
- **queue-wait**: how long the project's own repository's pull requests waited in the merge queue: the ones merged
  in the last `days` (7, from today's UTC date; `branch`: only those into one base branch) and the open ones waiting
  now. A pull request waits while it carries the queue's `label` (default `fork:merge-ready`, the merge conveyor's);
  its wait is the time it carried it, added up over every time it was put on and taken off, until its merge (an open
  one: until now). One merged without the label went around the queue: counted, not timed. `queue-wait.summary`
  (info) gives the merged ones that waited (median, longest), the ones merged around the queue and the open ones
  waiting now (longest). With `maxMinutes` (off by default) a merged one that waited longer is a warning
  (`queue-wait.pr-over`, `#N`), and so is an open one that has (`queue-wait.waiting`, `#N`), each with the command
  that shows the conveyor's notices on it. GitHub: `gh api rate_limit` (free), then GraphQL searches of 100 pull
  requests a call, each with its label events (a week of the fork's 130 merges is 3 calls, about 12 s); none below
  `minRemaining` (200) GraphQL points left this hour (`queue-wait.partial`, warn). Nothing is kept between runs, so
  a run that stops half-way leaves nothing and the next one reads again. What GitHub does not give (over 1000
  search results, over 100 label events on one pull request) is left out and reported (`queue-wait.partial`). A
  GitHub error fails the check. Never fixes.
- **usage-pace**: each account's usage against its pace, from the `usage-pace.json` this machine's T3 server writes
  whole (atomically) in its state folder at each new usage read (`file`, default
  `$T3CODE_HOME/userdata/usage-pace.json`, else `~/.t3/userdata/usage-pace.json`): per account (a hashed id, as the
  server's `t3_environment_read` names it) and window the used %, the share of the window gone and the pacer's
  verdict. A window the server judges ahead by more than `aheadPoints` (20) points is a warning
  (`usage-pace.ahead`, one per account). An account with no read yet, or one whose usage cannot be read, is
  `usage-pace.no-data` (info), never on pace; one whose every window has reset since its last read is
  `usage-pace.stale` (info). `usage-pace.summary` (info) counts them. No file is `usage-pace.no-file` (info: no
  server here, one older than the file, or no read since it started); a torn, empty or other-version file is
  `usage-pace.unreadable` (warn) and nothing of it is read. It reads that one file: no request, nothing kept between
  runs. Never fixes.
- **efficiency-done**: efficiency work (issues with one of `labels`, required) closed in the last `days` (30) is done
  only when it is merged, runs on this machine and is enforced. Owner questions are excluded from the checks and
  counts, by the rule of the [owner-questions action](../../fork-ci/actions/owner-questions/README.md#the-rule)
  (its own code, copied into the install as `owner-questions/`; the project's `.t3code/issues.json` may rename it).
  That action takes its label off an answered or closed question, so every label the issue was ever given counts.
  A question that a merge closed became work, and is checked. Each one closed as completed needs: the event that
  closed it a merged pull request's or a commit's (else `efficiency-done.not-merged`, error); a line `Enforced by:
  <path>` in the issue, a comment or the closing pull request's description, naming a file on the project's
  origin/HEAD (else `efficiency-done.not-enforced`, error); and every kit the merge changed (`fork-kit/<kit>/`,
  `fork-kit/common/` counting as every kit) that is installed here on a release that has the merge (its `current`
  link in `<etc>/<kit>/installed.tsv`; `kitEtc` maps a folder to its etc name where they differ, e.g. `{"cleaner":
  "fork-cleaner"}`), else `efficiency-done.not-installed` (warn). A release commit does not descend from main: the
  check uses the source named by `Fork-CI-Source:`. After a rewrite it also accepts the original closing PR's
  exact merge or squash subject in that source's first-parent history. This distinguishes a replay from a mention,
  a revert or an unrelated upstream PR with the same number. Each machine's gardener checks its own installs,
  so list it on every machine. A change to no kit is counted in `efficiency-done.summary` (info), not checked here;
  one closed as not planned is `efficiency-done.not-planned` (info). What the clone cannot tell (a commit
  not in it, a release that names no source) is `efficiency-done.unknown` (warn). One GraphQL search; nothing kept between runs. Never fixes.
- **flakes**: tests that failed and then passed on a re-run of the same commit, in the project's own repository's
  GitHub Actions runs of the last `days` (2, today included, from today's UTC date; `workflows`: only these workflow
  files, e.g. `["fork-tests.yml"]`). A run whose last attempt passed after an earlier one failed was red on its commit
  by chance: each job that failed and then passed under the same name has its failure annotations read. One on a file
  names a failed test file, and its test when the annotation says it (a Vitest annotation's title; the fork test
  runner's "`<file>` failed (exit N): `Class.test_a`, ..."). `flakes.test` (warn, where: the test file) gives each such
  test with its runs, jobs and first failure line, and the `gh run view ... --log-failed` of the failed attempt; a
  test the known-flake list (`knownFlakes`, default `.github/fork-known-flakes.json`, whole files) or a live entry
  of the quarantine folder (`quarantine`, default `.github/fork-quarantine`, one test each) holds is info instead.
  A failed job with no test named (a setup step, a runner fault) is `flakes.job` by its failed step: a warning when
  seen in 2 runs or more, else info. `ignoreJobs` names jobs that fail only because others did (a result job).
  `flakes.summary` (info) counts what was found; `flakes.list-unreadable` (warn) names a list that cannot be read
  (it counts as empty). GitHub REST: `gh api rate_limit` (free), per day (and workflow) the passed runs, per run with
  more than one attempt its jobs, per flaky job its annotations; at most `maxCalls` (300), none below `minRemaining`
  (1000) left this hour; give the check about a second a call in its `timeoutSeconds`. No cache. GitHub lists at
  most 1000 runs per day and filter, and a call budget can run out: either is `flakes.partial` (warn), with what
  was read. A GitHub error fails the check. Never fixes: it writes no list entry and files no issue.
- **install-drift**: each fork kit's install record (`/etc/<kit>/installed.tsv`) against the files and links on
  the machine, as the user that runs it (paths it cannot read are one note, not drift). With `release` (a commit),
  kits on another release. The claude-settings kit has no installer: with `claudeSettings` (`{config, files,
  command}`, the same config and `--file`s the machine's `claude-settings apply` uses) it runs `claude-settings
  check`, and a settings file not in step is an error (`install-drift.claude-settings`, key names only, never
  values); a missing command or config is a warning. Per-user installers (nightly-audit, gh-cache, caretaker) keep
  no record: with `userCopies` (`{"~/.local/share/fork-kit/nightly-audit/bin/nightly-audit":
  "fork-kit/nightly-audit/bin/nightly-audit"}`) each copy is compared with its source on the project's origin/HEAD,
  and a copy that is not that file is a warning (`install-drift.user-copy`): list the kit in fork-align's `userKits`,
  or run its user installer again.
- **machine-tools**: the tools the machine needs and the ones it runs without a source. Each of `tools`
  (`{path, source}`, a path absolute or `~/...`) that is not there is an error (`machine-tools.missing`) that names
  where it comes from. A machine that is set up again or moved is told what it still lacks. Each entry of the
  `scan` folders (default `~/.local/bin`, `~/.config/systemd/user`, `/usr/local/bin`, `/usr/local/sbin`,
  `/usr/local/libexec`, `/etc/systemd/system`; `[]` scans none) needs a source:
  - a kit's install record (the 3- and 6-column rows install-drift reads, and pc-agents' `sha256<TAB>path` rows);
  - a user bin link to an installed command in `~/.local/share/fork-kit/NAME/{NAME,bin/NAME}`, or to the
    command declared by a package under `~/.local/lib/node_modules` in its `package.json` bin field;
  - a user service named for the kit (optionally with `fork-` prefix) that runs its installed Python job (`NAME
    run`), or `NAME-report` running `NAME report` (caretaker's reporter), and its same-name timer with no target
    override; a lone `;` word (a second command line) is no source. Removing the command leaves both units without that source;
  - a link to a file committed in a git checkout (one `git ls-files` per checkout);
  - a link into the distribution's own folders (`/usr`, `/lib`, but not `/usr/local`);
  - a `tools` entry;
  - a plain copy of a file committed at HEAD in one of the `sources` folders (folders in git checkouts, default
    none; matched by content, git's own object id, so a renamed copy counts and an edited one does not).

  Set `installList` in the check options to a path relative to the project root, absolute or under `~/`. By default
  it reads `installed.tsv` at the project root if present. An empty list adds no sources. Each whitespace-separated
  row names a host, installed path and source (for example `example /usr/local/bin/queue file:tools/job.py`).
  `installHost` defaults to the short hostname. For that host, `file:` and `link:` entries are compared with the
  named file at HEAD in the list's repository, even for renamed copies. A difference is `drift`. A `link:` target
  that starts with `/` or `~/` is a path on the machine, not in the repository (`link:/opt/kit/current/bin/tool`): the
  installed path must be a link with exactly that target. Another target or a plain file is `drift`, nothing there is
  `missing`, a target that is gone is `broken-link`; these rows are checked outside the `scan` folders too. Generated files
  and trees declare a source only. Comments, `ignore` and `none:` rows add no sources. An unreadable or malformed
  list or a missing explicitly configured list raises an `install-list` warning.

  A file named like a file committed at the top of a `sources` folder (its path there is the name) but with other
  content is `drift` (warn): a copy that drifted. A file of that name deeper in the folder is another file. A
  `sources` folder git cannot read is a `source-unreadable` note and gives no source.
  Anything else is one warning per entry:
  - `no-source`: put there by hand, with no review, tests or history;
  - `untracked`: in a checkout, but not committed;
  - `broken-link`;
  - `unknown-source`: in a checkout git cannot read (a worktree whose main checkout is gone, an empty `.git` folder,
    another user's checkout). It fails closed: such an entry is never taken as committed.

  `ignore`: entry names (globs) that need no source (default: snapd's generated `snap-*` and `snap.*` units, and
  `__pycache__`). Only the `.wants`, `.requires`, `.upholds` and `.d` folders of unit folders, a
  mask (a unit linked to `/dev/null`) and a unit linked to another unit in the same folder (not a subfolder) are not
  entries of their own. Every path option (`tools` paths, `scan`) is absolute or `~/...`, and `tools` must be a list:
  anything else exits 1. Each finding's `where` is a machine path, so the report issue only
  counts them; the local report names each one. The [machine move](../../docs/fork/machine-move.md) template starts
  from this list. Never fixes.

- **disk**: the free disk of the work filesystem, every run, so a filling disk is seen weeks before it is full.
  `disk.free` (note): free GB, total GB and the percentage used, as `df` shows them (free is what this user may still
  write). Under `warnFreeGB` (60, 0 off) it is a warning (`disk.low`); under the [heavy](../heavy/README.md) kit's
  floor, where `t3-capacity` refuses every piece of work, an error (`disk.under-floor`). `path` and `floorGb` default
  to the machine file's `heavy.disk.path` and `heavy.disk.floorGb` (else `~` and 25), read by the heavy kit's own
  code (`heavyKit`, default `/usr/local/libexec/heavy/current`; `gate_disk_settings`, the function `t3-capacity`
  calls): whatever makes the gate refuse the `heavy` section (an unknown key, `"disk": null`, a bad floor) fails the
  check too, as does a folder it cannot read. No heavy kit there: no gate, so no floor unless `floorGb` is given.
  `~` is the home folder of the user the gardener runs as, while `t3-capacity` reads it as its caller's: when the two
  differ, set `heavy.disk.path` to an absolute folder (or give `path`). The fix hint points at `fork-cleaner report`,
  which lists what uses the disk. `where` is the folder, a machine path, so the issue only counts them; the local
  report has the numbers. Never fixes.
- **checkouts**: local checkouts of the project's repositories (`checkouts`: paths, or `{path, remote` `origin`,
  `branch` (default `<remote>/HEAD`), `fix` `false}`; given in the machine file, never in the kit), so a checkout
  that briefs or tools point at does not quietly go weeks old. Each is fetched first (`git fetch --prune`, no prompt,
  `fetchTimeoutSeconds` 60; `fetch` false, or a dry run: the last fetch; a checkout's own `core.sshCommand` is
  used, else ssh in BatchMode; no hook, fsmonitor or submodule recursion runs, nor a credential helper but for the
  fetch; the caller's `GIT_DIR` and other repository `GIT_*` variables are dropped). All git commands of a run share
  `timeoutSeconds` (240, capped at the check's own `checks[].timeoutSeconds` less 6 s where its entry sets one, so
  the findings so far show); past it git gets TERM (it removes its lock files), then KILL; git runs in the check's
  process group, so the runner's stop ends it and what it started. Warnings: `checkouts.behind` (more than
  `maxBehindCommits`, 50, commits behind the remote default branch, or missing work older than `maxBehindDays`, 7),
  `dirty` (uncommitted or untracked files), `upstream-gone` (the current branch's upstream was deleted),
  `diverged` (the default branch has commits the remote lacks: local work, or a rebased remote), `in-progress` (a
  rebase, merge, cherry-pick, revert or bisect: nothing else is read), `fetch-failed` (network down, a login: judged
  on the last fetch, whose age it names), `stale-lock` (a ref's `.lock` or `index.lock` older than 10 minutes, which
  fails every git command that needs it), `no-default`, `missing`, `not-a-repo`, `unreadable`, `out-of-time` (the
  run's `timeoutSeconds` was spent first); one entry's trouble never stops the others. `git status` takes no index
  lock. Fix (the check's `"fix": true` and the entry's `fix`): `git merge --ff-only --no-overwrite-ignore` to the
  remote default branch, only for a clean checkout on its default branch (its upstream is it) with no commit of its
  own; never a reset, rebase, merge commit or stash, so a dirty tree, another branch, a detached head and a rebased
  remote are reported and left as they are, and an ignored local file (a `.env`) the remote starts tracking is never
  overwritten (`checkouts.fast-forwarded` note, `fix-failed` warning). A fast-forward that a filter driver
  (git-lfs, a decrypting filter) would write files for is left by hand (`behind` says so; git before 2.40 judges by
  the checkout's committed attributes, never a hand edit hidden by skip-worktree, and by any configured filter when
  the update adds, changes or deletes a `.gitattributes`; any other failure to read them is `unreadable`, not
  fast-forwarded; an ignored `.gitattributes` in the working tree, in the top folder or above a file the update
  writes, also counts every configured filter, since the checkout reads it where the new index has none, as does
  a committed one whose name differs only in case, `.GitAttributes`, which a case-insensitive disk opens instead).
  The attributes are never read from a configured `attr.tree`, and the merge goes to the very commit they were
  checked for. An entry names a checkout's top folder: a plain folder, or one inside another checkout, is
  `not-a-repo`, and git never reads the repository around it (a ceiling at the checkout's parent, every command).
  A fast-forward the run's time cuts half-way is `fix-stopped`, naming the checkout and its `index.lock`.
  A caller's `GIT_ALLOW_PROTOCOL` stays a limit, without `ext`. Running twice is safe: the second run fetches again
  and finds only what is left. `where` is the checkout folder, a machine path, so the issue only counts them.
- **reservations**: the memory reservations of the [heavy](../heavy/README.md) kit's `t3-capacity` gate
  (`~/.config/t3-capacity/reserve.d`, or `reserveDir`), read by the kit itself (`t3-capacity --reservations`, so
  the rules are the gate's own; `command`, default the kit's
  `/usr/local/libexec/heavy/current/bin/t3-capacity`, never a user's wrapper). A reservation keeps memory back from
  all other work, so one nobody remembers starves the machine: this is the daily reminder. Each active one is a
  note with its end (`reservations.active`); one that ends within `soonDays` (2) is a warning
  (`reservations.ending`), and so is one past its end (`reservations.expired`: it holds nothing, delete the line),
  a line it cannot read (`ignored`, `unreadable`), a folder that no longer exists (`folder-missing`) and a file
  written in the future (`file-time-future`). No heavy kit: one note. Each finding's `where` is the reservation
  file, a machine path, so the issue only counts them; the local report names each one. Never fixes.
- **review-tiers**: merged pull requests (last `days`, 7) of the project's own repository (`repo`; there is no
  option for another one) that had less review than their tier asks for. Without options it judges by the merge
  gate's own `review` block in the queue config (`queueConfig`, default `.github/pr-queue.json`, read from git at
  `base`); with `tiersFile` by the project's tiers: `rules` (globs to a tier), a `registry` file in the repository
  (rows of paths with a tier, for example a list of modules, read from git at `base`), `unmatched`, and per tier
  `requires` {`minLenses`, `lenses`: [{`name`, `match` (a regex on lens names), `count`}]}.
  **The tiers have one source, the project's repository.** `tiersFile` is a path in it, read from GitHub at its
  default branch on every run (one REST call: `repos/OWNER/REPO/contents/PATH`), so the tiers that judge are the
  ones the project merged, the same file its own CI and review rules read. The file is either that tiers object, or
  a gardener project entry kept in the repository (a `projects[]` entry like the machine file's) whose one
  `review-tiers` check has `options.tiers`. The machine file only says where the file is; no copy of the tiers
  lives there.
  `tiers` written in the machine file itself (the old way) are **ignored** when `tiersFile` is set, with one
  `gardener.config-drift` warning (`inline tiers ignored, project file wins`, and whether the copy differs);
  without `tiersFile` they still judge, so an old machine file keeps working, and the same warning says the
  copy may be older than the project's rules. A stale copy is never used without a word.
  A `tiersFile` that cannot be used (not on the default branch: missing or renamed; no access, which GitHub also
  answers 404; another HTTP error; offline; not JSON; no tiers in it, or two `review-tiers` entries with tiers;
  tiers the check refuses) is one `review-tiers.tiers-file-unreadable` error naming why, and nothing is judged
  that run: no search, no cache write, and never the inline copy in its place.
  Lens comments are read by the gate's own code (`fork-ci/actions/pr-queue`, copied into the install as `gate/`),
  so a comment counts exactly when the gate would take it as a lens, and only those posted by the queue config's
  lens authors; a valid override comment before the merge settles a pull request, and so does a comment of a
  counted author whose first line starts with one of `waivers` (a person decided, at any time; anyone the queue
  counts for lenses can waive, the pull request's own author too). `exemptLabels`, `exemptAuthors`. Inline review
  comments are not read; the files of a pull request with more than 100 are paged, once (the cache keeps them), so it
  is judged by all its paths as the gate is; only when that paging fails (an error, the budget, more files than
  GitHub lists) is it judged at the top tier (with the gate's `review` block: as critical), and its finding says why.
  `lensNames` `"topics"` (default `"required"`): a project whose lens names are
  topics, not duties, is judged by how many distinct reviews (a lens and its `reviewer:`) came before the merge, and
  no name is required: two reviewers of one lens are two reviews, one reviewer's second round is one.
  Findings: `review-tiers.skipped` (warn) no lens at all before the merge; `review-tiers.short` lenses before the
  merge, but not the ones its tier asks for (warn at the top tier or critical, else info); `review-tiers.late`
  (info) the lenses before and after the merge together are enough: reviewing a pull request after its merge
  clears the warning and leaves this note.
  **Nightly audit coverage**: when the repository has `.github/nightly-audit.json` at `base` (override with
  `nightlyAuditConfig`, or set `false` to disable) for the checked `branch`, pull requests covered by
  `fork-kit/nightly-audit` — already audited up to `markers.lastAudited` or reported in its ledger, queued/deferred/kept
  in an open night, or merged after its watermark while the audit is active — are settled with one
  `review-tiers.nightly-audit` note instead of daytime warnings. State is found by matching `repo` in
  `nightlyAuditState` (a `state.json` file or state directory; default: `stateDir` from
  `~/.config/nightly-audit/config.json`, else `~/.local/state/nightly-audit`). Never skips silently: missing or
  unreadable state emits `review-tiers.audit-state-missing` (warn) and falls back to pull-request lenses; an audit
  whose `lastNight` is older than `nightlyAuditMaxAgeDays` (default 2) emits `review-tiers.audit-stale` (warn) and
  stops counting pending pull requests; paths matched by `ignorePaths` are not counted as audited.
  **Shadow mode and newer queue keys**: when judging by the queue config's `review` block with `"mode": "shadow"`,
  pull requests not covered by lenses or the nightly audit produce one `review-tiers.shadow` note instead of
  `review-tiers.skipped` / `review-tiers.short` warnings. Unknown top-level keys in `queueConfig` added by a newer
  `fork-ci` release are ignored with one `review-tiers.queue-config-keys` note instead of failing the check (known keys
  and the `review` block are still validated strictly by the gate's parser).
  GitHub: `gh api rate_limit` (free) and one paged GraphQL search per run (`maxPages`, 8; give the check about 10
  seconds a page in its `timeoutSeconds`); below `minRemaining` (1000) points left this hour it does not search and
  judges from its cache. The cache (in `cacheDir`) keeps per pull request only what the verdict needs (paths, lens
  names, no comment text), so the next run searches only pull requests updated since the day before: a page or two.
  The tiers are not cached: each run judges the cached pull requests by the file as it is that day, so a tiers change
  the project merges clears (or raises) findings on the next run.
  A search cut off half-way (`maxPages`, the budget) is a `review-tiers.partial` warning; the cache keeps where it
  stopped, and the next runs go on from there (older pull requests first) until every pull request in the window was
  read, then search from the new day. A GitHub error fails the check and writes nothing; a page GitHub cannot answer
  is asked again once with fewer pull requests. An old, broken or other-repository cache, or one written by other
  gate code (a kit upgrade), is read as empty, a broken resume point is dropped, and a newer cache is never
  overwritten. Its findings name the pull request (`#N`). Never fixes: a review is done by people.
  The project files (queue config, tiers registry) are read at `base` after a fetch of the root's `origin` and
  `git remote set-head origin --auto`, each run (`fetch`, default true; `fetchTimeoutSeconds`, 60, one deadline
  for both: add it to the check's `timeoutSeconds`; at it git gets TERM, then KILL, and a lock file left is named in
  the finding). The root must be a full clone (no `--depth`, `--single-branch` or `--filter`): a single-branch clone
  never fetches a new default branch, and a partial one fetches file contents later, outside that deadline.
  A failed fetch (network, login, a root that is missing or not a git repository) is one
  `review-tiers.fetch-failed` error and nothing is judged: never verdicts by stale rules. A root without an `origin`
  is read as it is; a dry run does not fetch. With verdicts, `review-tiers.rules` (info) names the commit they were
  judged at and whether it was fetched this run.

## Report issue

One issue per project in `reportRepo`, titled `Gardener report: NAME`. The report repository may be public, so the
issue is built from an allow-list and the full report stays on the machine (`report.md` in the state folder; the
issue says so):

- Per finding: its severity, check, id, and its `where` only when that is a path inside the project's repository
  (relative), `OWNER/REPO: path`, or a pull request or issue of the project's repository (`#N`, written
  `OWNER/REPO#N` when the report goes to another repository); its text and fix with what still looks like a local
  name (a path, also a Windows drive or `\\server` path, URL, IPv4 or IPv6 address, e-mail or `user@host`, a home
  folder encoded in a folder name) or a well-known token shape (`ghp_`, `github_pat_`, `sk-`, `xoxb-`, `AKIA`, a
  private key block) masked. The project root and home folder are replaced only as whole folders (`/srv/app` is not
  part of `/srv/app2`).
- The text and fix of a project's own check (`path`) are shown only with `"publicText": true`; otherwise the
  issue shows its id, count and `where`, and the text stays in the local report. General checks are shown.
- A finding whose `where` is outside the repository, or that has none, is only counted per check
  (`<outside repo>`), without its id. The gardener's own findings are shown, with its fixed words.
- **Counts only**: when the report repository is another repository and not known to be private, and the project
  repository is private (or its visibility cannot be read, or the project has no `repo`), the issue shows only
  counts per severity and check, and no judgment.
- A failed check shows its id and why in fixed words (`exited with code 1`); what it printed on stderr goes to the
  local report only.
- Notes are the gardener's own words; the model's endpoint is never shown (`model reachable` or `unreachable`).
- The judgment (a model draft) is masked like the rest.

A check must still not print secrets. Check authors: with `publicText`, everything your check prints in `text`
and `fix` (host names, user names, paths not masked above) may be published in the issue.

**Only news is listed.** A finding is in the table when it is _new_, _regressed_ (it was fixed and is back, or is
more severe now) or _overdue_ (open `repair.overdueDays` after it was last listed); notes (info) when their words
change. The others are one line: how many per check, and how many have neither an owner nor an issue. `report.md` has
them all. Only what stood in a part that reached the issue counts as listed: other news stays news, also when its check
fails the next day.

The issue body holds a hidden marker line, `<!-- gardener-report:NAME -->`; everything from the marker down is
rewritten on each run (a table of findings by severity, notes, the judgment), and text a person writes above the
marker is kept.

- **Missing** (never made, deleted, moved): a search by the title, then by the marker, finds an open one, or a new
  one is opened.
- **Closed**: left closed; a new one is opened. Closing the issue is how a person says "start over".
- **Marker edited away by hand**: that issue is no longer the report and is left alone; a new one is opened.
- **Two open issues with the marker**: the oldest is used, always the same one.

The whole body (a person's text above the marker too) is kept under GitHub's size limit: findings that do not fit
are counted, a person's text is cut with a note when it is too long, and `report.md` has them all.

API calls per project per run: at most one issue read (the number the state remembers), up to two searches (by
title, then by marker; only when that read does not give the open report issue) and one write; checks make their
own (workflows-off: one per repository). When the report repository is not the project repository, up to two
reads of their visibility (`repos/OWNER/REPO`), also in a dry run; a failed read only means counts only. Any other
GitHub error, a rate limit too, fails that project's report with exit 1. The done marker is already written, so
the checks do not run again: the next ticks try the issue alone, at most 3 times a day; after that, the next day's
run. There are no retries inside a run.

## Repair record

`repairs.json` in the state folder (mode 600) holds one record per broken thing: its key, first and last day seen,
owner, issue, the machine's own detail, and who waits for the repair. Nothing in it but the issue number, the days and
what the report may show anyway reaches an issue.

**Key.** `test:<file>::<name>` for a test, whoever saw it fail; else `<check>:<finding id>:<where, without :LINE>`. The
text is in it (numbers aside) only for a finding that names no place, so a check that words its findings anew keeps its
records. Several findings of one id in one place
share a record (another one there is news); a check can give such findings a `key` of their own. One finding there
replaced by a different one, with the same count, is not news until it is overdue (`repair.overdueDays`): give such
findings a `key` when that matters.

**Fixed** means looked for and not there: a check that failed, stopped early (`*.partial`, `gardener.more-findings`) or
read a root that could not be pulled closes nothing. A test counts as fixed when the pull request that had its fix
merged (for the flakes check's `days` + 1, at least 3, it may still list a failure of before the fix), or after 14
days without a failure. A fixed record is kept 90 days, so what comes back is a regression and
keeps its owner and issue.

**Before another try on a red pull request**, a tool asks:

```sh
gardener repair ask --project example --pr 13 --head FULL_SHA --follower ci-result --thread T3_THREAD
```

It reads the failed checks' annotations, records them, and answers one JSON line. `held` (exit 3) only when **every**
failure of that head is one another open pull request already works on: the same test, the same words (numbers and
commit ids aside), the same base commit, another run. The first pull request seen with it fixes it; the others wait.
Anything else is `go` (exit 0), with `advice` where the record knows something ("fixed by #12: bring the base branch
in"). These are always `go`: a failed check that names no test (a lint), an annotation without the test's own message
(the fork test runner's, for Python files, says only which test failed), an unknown base, GitHub not answering.
`--follower` names a check that only repeats the others' result.

**A hold ends** when its pull request merges or closes, after `repair.holdHours`, or by hand (`gardener repair release
KEY`). Each waiting pull request that gave a `--thread` is then told once what to do, through T3's message route (the
`t3` section); one T3 did not take is tried again for 3 days. `ask` and every timer tick look for this, for a
limited time (an `ask` answers first, then sends wakes until 20 seconds after it began); the rest goes out at the next
look. The slot filler asks by itself ([its README](../slot-filler/README.md), Red PRs).

**Nobody is held twice.** When a hold ends without a fix, the pull requests that waited are free: until the test is fixed
they are not held for it again, on any base, so each waits `repair.holdHours` at most. The first of them to ask is the
next one to fix it, and only a pull request that did not wait yet can wait for it. After a release by hand nobody is held
for that test on that base.

`gardener repair list|set|fixed|release` show and correct the record (`gardener --help`).

## Brief

`gardener brief --project example` prints what a new session has to know, in at most 15,000 bytes: what is held and by
whom, what happens next, what is open (key facts, owner, issue, days), then where the rest is. It reads the state folder
and the files named here only: no network, nothing written, safe to run twice, so it fits T3's handoff `command`
([handoff](../../docs/fork/handoff.md)), which needs a full path: `/usr/local/bin/gardener brief --project example`.
It names local paths: never post it.

```json
"brief": {
  "rules": ["/srv/example/repo/AGENTS.md", "https://example.invalid/rules"],
  "files": [{ "path": "/srv/example/state.md", "title": "Current state", "maxAgeHours": 24, "include": 4000 }]
}
```

`rules` are the full rules, always linked. `files` are the project's own state files: their age and place are always
shown, and their first `include` bytes when there is room (the start of the file: keep what matters most at the top,
or a file that grows at the bottom shows its oldest lines). When the record or the last run is missing, broken or old,
a file is older than `maxAgeHours`, or a rules file is gone, the brief starts with **Not certain** and sends the reader to
the full rules. Lists that do not fit are cut with how many are left out; of the open findings the most severe, then the
newest are kept. A file that is longer than what is shown ends with `[cut here: ...]`.

## Judgment

Optional. With `model` set, the findings as the issue shows them (nothing from
outside the repository) and a few of the files they name (`maxFiles`, each cut to `maxFileBytes`, only files git
tracks in the root: never an ignored or untracked file such as a local `.env`) go to the endpoint's OpenAI-style
`/chat/completions` in one request. The answer goes into the report under "Judgment (model draft)" with a line
that nobody checked it; it passes the same filter as check text (masked; left out when the issue shows counts
only). An endpoint that is not reachable, takes longer than `timeoutSeconds` in all (connecting and reading the
whole answer, so a server that trickles bytes is cut off too), or answers with an error, nonsense or not HTTP at
all, is a note (`model unreachable`) and the run goes on. The endpoint is never shown, and the model never sees
the whole repository.

There is **no fallback to a paid model**, on purpose: the projects this was made for allow only their chosen large
paid models for agent work, and a cheap paid model is the wrong trade, while a local model costs nothing. A project
that does want a paid model can point `endpoint` at an OpenAI-compatible gateway itself.

## State: runs again, stops half-way, old or empty state

`<stateDir>/<name>/`, mode 700: `state.json` (`doneDay`, the report `issue` number, `lastRun`, the finding count,
`reportPending`, `reportTries` and the `reportRepo` it last reported to), `report.md` (the last full report),
`issue.md` (the last issue part), `repairs.json` (the [repair record](#repair-record)) and the locks (`lock`,
`repairs.lock`). Each file is written to a temporary file and renamed into place.

- **Runs again** the same day: the done marker; nothing runs and no API call. A changed `reportRepo` runs the
  day again and writes to the new repository (the old issue number is dropped). `--force` runs it again and updates
  the same issue. Two runs at once: the second finds the lock held and skips the project.
- **Stopped half-way**: stopped before the done marker, the run starts again on the next tick. Stopped after it,
  the next tick sends the saved `issue.md` alone (`reportPending`). The issue number is saved once the issue is
  written, and the title and marker searches find it even if that save was lost, so a stop never makes a second
  issue.
- **Old, broken or missing state:** read as empty, with a note in the report; the issue is found again by a
  search. A state file of a **newer** version (a downgraded kit) is refused and kept: that project fails with
  exit 1 until the kit is upgraded again (`--dry-run` still runs).
- **The repair record:** the same day again lists the same news. A run stopped before the issue was written keeps it.
  Missing: every finding is new once. Broken (not JSON, not a record): the same, with a note, and the file is first
  copied to `repairs.json.broken` (then `.broken.1`, ...: an older copy is never replaced; no copy, no write); one
  record, hold or failure that cannot be read is left out alone, with the same note and copy. Of a newer version, or
  one the system cannot read (no permission, say left root-owned by a `sudo` run, or a disk error): refused and kept,
  the run fails for that project, `repair ask` answers `go` and the brief says **Not certain**.
  A stop between T3 taking a wake and the mark sends
  the same request id again, which T3 takes once within its 30-minute window.
- **Host off for days:** one run for today; days missed are not made up.
- **One project fails** (a broken state folder, a GitHub error, any error inside the gardener): the others still
  run; the exit code is 1.

## fork-align: every repository and machine on the latest release

`fork-align` (lib/gardener/align.py) keeps project repositories and this machine in line with the fork's latest CI
release, without being asked. No model calls; each run reads the release tags and each repository's head with
`git ls-remote`, and reads a repository's project index and skill folders through the GitHub API only when its head
or the release changed.

- `fork-align tick` (user timer `fork-align.timer`, every 15 minutes): for each repository in its config that pins
  an older `ci/vN` (`.t3code/project.json` `forkCi.tag`), with `"bump": true` and no active hold, it runs the latest
  release's own `fork-kit/adopt/project.py pin --open-pr --service --json` in a fresh shallow clone: the same pin
  pull request a project's scheduled workflow opens, from the machine's `gh` login, so a project needs no token
  secret of its own. Once per release; the next ticks only look at that pull request. One **closed without
  merging** is reported (`align.bump-closed`), never reopened: close it only with a hold. A failed bump is tried
  again after `retryMinutes`.
  The same tick then brings each kit in `userKits` to the latest release, as this user: it runs the release's own
  `fork-kit/<dir>/bin/<dir>-user-install`, from a tree of the exact protected `ci-release` tip in the private
  `stateDir` (the branch is read with the user's `gh` login, once per release). Those installers refuse root, and root
  never runs code from that tree. Each one tries the new copy with the kit's settings beside the installed one and
  switches only when that works, so a failed install keeps the old version running. A release that changes nothing in
  the kit's folder or `common/` (tests and docs aside) runs no installer: the kit only counts as on that release. It
  does run when the last install failed or stopped, when `args` or the Python changed, or when the installed copy is
  not as the last install left it. A failure is reported once: that
  tick exits 2, and the `align` check has one finding for the kit (`align.user-kit-failed`) until it is fixed. It is
  not tried again until there is a newer release or the entry's `args` change. An update leaves the kit's own timer on
  or off, as it was.
- Both `fork-align kits` (preview) and `fork-align kits --apply` require root. On a host without full sudo, leave
  configured upgrades to the root timer. Agents must not run either command or a kit installer with sudo.
- `fork-align kits --apply` (system timer `fork-align-kits.timer`, hourly, root) compares the latest tag with
  the `ci-release` tip. When a kit needs an upgrade, one GitHub branch read must confirm that exact commit is
  still the protected tip. If Git already shows the new tag at the tip but the protected branch API still
  shows an older release, the run logs both tags and exits successfully without changing kits or their
  upgrade record. The next hourly run checks again. Once confirmed, the run fetches the commit with git
  into the existing root-only `mirror.git` beside `kitsState` and extracts one archive into a private
  `releases/` folder. A failed read or broken archive stops the round before any install. The next run
  discards leftover files and tries again.
  Root asks GitHub for the branch itself, with a token of the [gh-apps](../gh-apps/README.md) kit's App for the
  repository where the machine has one: a login changes whose limit pays for the call, not the answer. Without one
  it asks anonymously, from the 60 calls an hour that every program behind the address shares. When those are used
  up, the run changes nothing, says until when, waits for that time without holding the lock and starts the round
  again from the beginning. Used up again right after the reset, or a reset more than an hour away, is an error, as
  is every other refusal.
  Each kit uses its own installer from that tree. GitHub Apps goes first because its token test can need
  GitHub before switching. Gardener goes last. The run records the old `current` before each upgrade and keeps
  it through interrupted installs and later checks. If installation or `selfCheck` fails, the run verifies the
  old version on disk, restores it locally and checks it again. A failed upgrade is reported and waits for a
  newer release. A first install has no previous copy.
  Without `--apply` it lists what it would do and writes nothing.
- `fork-align check` reads and reports only; `fork-align report` prints the last report.
- `fork-align settings` reads the settings, looks for `gh` and `git` and changes nothing.

Which machines follow releases:

| Machine                    | Kits follow releases                                                                                      |
| -------------------------- | --------------------------------------------------------------------------------------------------------- |
| Linux, WSL (with systemd)  | yes: the two timers, `kits` (root) and `userKits`                                                         |
| Mac                        | yes, `userKits` only: a launchd agent ([macOS](#macos-per-user-gardener-user-install))                    |
| Windows PC, Windows Server | no: every command refuses, says so and changes nothing. Update a kit there by running its installer again |

The installers that run on Windows (checkout-cleanup, the caretaker's reporter) end with a line that says their copy does
not follow releases, and so does every user installer on a Mac without fork-align.

**Holds.** A repository stays on an older pin only with a hold that ends: `forkCi.hold {"until": "YYYY-MM-DD",
"why": "..."}` in its project index, or the machine file's `holds` (`"what"`: `OWNER/NAME` or `kit:FOLDER`). A
hold with no end date counts as drift (`align.hold-no-end`, an error, and the repository is bumped anyway); an
expired one is reported.

**Results.** `<stateDir>/latest.json` (one record per repository, kit, the kit upgrade record, the T3 build) and
`report.md`, an "Alignment" markdown section a live report can include as it is. The general check `align` turns
`latest.json` into gardener findings (repositories behind, holds, failed bumps and kit upgrades, the T3 build
behind its latest release, skills of one name with different content in two repositories, and a result older than
`staleMinutes`). The T3 build is report only: T3 updates itself.

A kit in `kits` that is behind is no finding (`align.kit-behind`) while `fork-align-kits.timer` has not had its turn
since the release: the tick asks systemd for the timer's last and next run and writes `waitUntil` (that next run plus 30
minutes for the run and the tick after it) on the kit. It is a finding once the timer ran after the release was first
seen here or the kit upgrade record names the release, at once when the timer is off, failed or not there, and when
`waitUntil` has passed. The wait starts with the first release the kit upgrade record does not know and newer
releases do not start it again. Where systemd does not answer, the last due time it gave counts; without one the kit
is a finding.

Config: the machine file's `"fork-align"` section (placeholder names):

```json
"fork-align": {
  "source": "FORK_OWNER/FORK",
  "repos": [{ "repo": "OWNER/APP" }, { "repo": "OWNER/LIBRARY", "bump": false }],
  "skillDirs": [".claude/skills", ".agents/skills", "Skills", "skills"],
  "holds": [{ "what": "kit:example-kit", "until": "2027-01-31", "why": "waiting for a fix" }],
  "kits": [
    { "dir": "gardener", "args": ["--kit", "gardener", "--timer"], "selfCheck": ["gardener-install", "self-check"] },
    { "dir": "heavy", "bootstrap": "fork-kit/heavy/bootstrap.sh", "selfCheck": ["heavy-install", "self-check"] },
    { "dir": "gh-apps", "bootstrap": "fork-kit/gh-apps/bootstrap.sh", "args": ["--agent-user", "AGENT_USER"],
      "selfCheck": ["gh-apps-admin", "self-check"] }
  ],
  "userKits": [
    { "dir": "checkout-cleanup" },
    { "dir": "slot-filler" },
    { "dir": "nightly-audit", "args": ["--config", "~/.config/nightly-audit/config.json"] }
  ]
}
```

| Key            | Default                         | Meaning                                                                        |
| -------------- | ------------------------------- | ------------------------------------------------------------------------------ |
| `source`       | (required)                      | the fork: its `ci/vN` tags, `ci-release` branch and app releases               |
| `stateDir`     | `~/.local/state/fork-align`     | `cache.json`, `latest.json`, `report.md`, the lock                             |
| `gh`, `git`    | `gh`, `git`                     | the commands it runs                                                           |
| `repos`        | `[]`                            | `{"repo", "bump": true}`: repositories to keep on the latest release           |
| `skillDirs`    | the four above                  | folders whose `<name>/SKILL.md` count as skills                                |
| `holds`        | `[]`                            | `{"what", "until", "why"}`, all required                                       |
| `libexec`      | `/usr/local/libexec`            | kit folders (`<dir>/current` -> `versions/<sha>`); every one there is reported |
| `kits`         | `[]`                            | kits `kits --apply` upgrades (below)                                           |
| `kitsState`    | `/var/lib/fork-align/kits.json` | the kit upgrade record root writes and every user reads                        |
| `userKits`     | `[]`                            | kits `tick` installs for the user it runs as (below); empty: none              |
| `t3Home`       | `~/.t3`                         | the T3 home whose `runtime/service-state.json` names the build in use          |
| `retryMinutes` | `60`                            | wait after a failed bump                                                       |

A `kits` entry: `dir` (its folder under `libexec`), `bootstrap` (selects the installer layout, default
`fork-kit/common/bootstrap.sh`), `args` (never `--repo`, `--sha` or `--source`: fork-align sets them, before `args`)
and `selfCheck` (a command run after the install, and after a rollback is judged by it too: make it the kit's own
self-check). A kit installed by hand is reported behind until it has an entry; set it up with the options it was
installed with (the installers keep their settings, so `args` holds only what must be given every run).

A `userKits` entry: `dir` (a kit with a `bin/<dir>-user-install`: `checkout-cleanup`, `nightly-audit`, `gh-cache`,
`caretaker`, `log-archive`, `slot-filler`, on a Mac also `heavy` and `gardener`) and `args` (what its installer is given every time, a path absolute or `~/...`: the same
options it was installed with by hand). A kit that is listed and not there is installed. Take a kit off the list before you
uninstall it. A hold works as for the other kits (`"what": "kit:checkout-cleanup"`).

A kit that needs another kit of the same release says so in its `user-kit.json` (`{"needs": ["slot-filler"]}` in
nightly-audit). Whatever the order in `userKits`, it is installed after the kits it needs. While one of them is not
on that release (its install failed, it has a hold, or it is not in `userKits`), the kit keeps its installed copy and
is reported as `waiting` with the reason (exit 2 once per release, `align.user-kit-waits`). The first tick after the
reason is gone installs it. A release that changes nothing in the kit needs no such order.
The same file can name `reads` (folders of the release its installer copies from besides its own and `common/`: heavy's
capacity rule, so a release that changes only that rule is installed too) and `folder` (where below the home folder the
copy in use is, when that is not `~/.local/share/fork-kit/<dir>`).

Enable: as the user (with a `gh` login that can push branches and open pull requests in each repository)
`systemctl --user daemon-reload && systemctl --user enable --now fork-align.timer`, and as root
`systemctl daemon-reload && systemctl enable --now fork-align-kits.timer`. Add `{"name": "align"}` to a gardener
project's checks for the daily report.

State: every file is written whole (a temporary file, then a rename), so a stop half-way keeps the last whole
version; a missing, broken or other-version `cache.json` or kit record is read as empty (everything is read again;
a bump already open is found again by its branch; each user kit is installed once more). A user kit's install that
was stopped half-way leaves one whole copy, and the next tick does it again. One run at a time, per lock (`<stateDir>/lock` for `check` and
`tick`, `kits.lock` beside `kitsState` for `kits --apply`): the holder names itself in `<lock>.holder` (pid, command,
release, and by when its current step ends: each git, gh, installer or self-check call moves that on by its own
timeout). A second run that would do the same (same command, same release) prints `skipped, run in progress` and
exits 0; any other waits while the holder keeps within its time, then runs. It exits 1 only for a holder past its
time (stuck) or a lock held, twice in a row, with no live record (not a fork-align run). A holder that dies releases
the lock with it; its record is then ignored. A bump
stopped half-way is finished by project.py itself (it reuses its pushed branch). A kit upgrade stopped half-way is
the kit installer's own case (safe to run again); the next hourly run installs it again.

## Install

As root, from a commit on the fork's protected `ci-release` branch (the shared
[bootstrap](../common/bootstrap.sh) refuses anything else). Placeholders in CAPITALS.

```
curl -fsSL https://raw.githubusercontent.com/FORK_OWNER/FORK/RELEASE_SHA/fork-kit/common/bootstrap.sh -o /root/fork-kit-bootstrap.sh
sh /root/fork-kit-bootstrap.sh --kit gardener --repo FORK_OWNER/FORK --sha RELEASE_SHA --timer
```

Installing never enables the timer for anyone. Add the `"gardener"` section to the machine file, then as the user
that runs it (with a `gh` login that can write issues to each `reportRepo`):

```
gardener check
gardener run --dry-run
systemctl --user daemon-reload && systemctl --user enable --now gardener.timer
loginctl enable-linger "$USER"     # as root, if the user is not always logged in: user timers need it
```

Files: `/usr/local/libexec/gardener/versions/<sha>/` (code, checks, with `MANIFEST.sha256`), the link `current`,
`/usr/local/bin/gardener`, `/usr/local/sbin/gardener-install`, `/etc/gardener/config.json` (only whether the timer
units are installed) and `installed.tsv`, and with `--timer` the user units `gardener.service` and `gardener.timer`
in `/etc/systemd/user/` (hourly, `Nice=10`, idle I/O, `UMask=0077`). `gardener-install self-check` reports drift.
Upgrade: the bootstrap with the new sha. **Order**: install the kit that knows a new general check (for
example `checkouts`) first, then name it in the machine file. A kit that does not know a check name refuses the whole
`gardener` section (a typo is never ignored), so an older kit given the new name first stops every project, loudly
(`gardener check` and each run name the unknown check), and changes nothing; installing the new kit, or taking the
entry out, ends it. A new check's settings live in its entry's `options`, which the config passes on unread, so the
name is the only thing an older kit sees. Remove: first each user runs `systemctl --user disable --now
gardener.timer` (the uninstall says so before it removes the units), then `gardener-install uninstall` as root.
State folders and report issues stay.

## macOS, per user (`gardener-user-install`)

A Mac has no systemd, so root's installer above is not for it. The user who runs T3 there installs fork-align alone (not
the gardener's daily checks), without root. It keeps the kits in `userKits` on each release, itself included.

1. Write the machine file, `/Library/Application Support/fork-kit/machine.json`. Root must own the file and its folder (the
   only step with `sudo`: `sudo install -d -m 755 -o root -g wheel FOLDER`, then `sudo install -m 644 -o root -g wheel FILE
   FOLDER/machine.json`). `gardener` must be in the list, or fork-align itself would stay behind. List each other kit that
   is installed on that Mac, with the `args` it was installed with:

   ```json
   {
     "version": 1,
     "fork-align": {
       "source": "FORK_OWNER/FORK",
       "userKits": [
         { "dir": "heavy" },
         { "dir": "log-archive" },
         {
           "dir": "checkout-cleanup",
           "args": ["--config", "~/.config/fork-kit/checkout-cleanup.json"]
         },
         { "dir": "gardener" }
       ]
     }
   }
   ```

   `holds` work as on Linux: a kit with one (`"what": "kit:heavy"`, `until`, `why`) stays on its release until the date.

2. Install from a release commit's tree, with Python 3.12 or newer (`/usr/bin/python3` is older and is refused):

   ```
   sha=RELEASE_SHA; d=$(mktemp -d) && curl -fsSL "https://codeload.github.com/FORK_OWNER/FORK/tar.gz/$sha" | tar -xz -C "$d" && python3 -I -B "$d"/*/fork-kit/gardener/bin/gardener-user-install; rm -rf "${d:?}"
   ```

It copies fork-align to `~/.local/share/fork-kit/gardener/versions/<hash>/`, has the new copy read the settings with the
PATH the job gets, switches the link `current` and loads the launchd agent `fork-kit.fork-align`
(`~/Library/LaunchAgents/`), which runs `fork-align tick` now, at each login and every 15 minutes. The agent runs only
while the user is logged in. Anything it refuses leaves the Mac as it was: no machine file, settings that cannot work, an
old Python, a `gh` or `git` it cannot find, launchd saying no.

Look: `~/.local/state/fork-align/report.md` (each kit, its release, and why one was not installed) and
`~/Library/Logs/fork-align.log` (errors). No gardener runs on a Mac, so nothing sends these on.

State: run again, it changes nothing. Stopped at any step, one whole copy is in use and the next run or tick finishes the
rest. An update never stops the job it runs in: when a release changes the job's own file, launchd reads it at the next
login. A job somebody turned off (`launchctl bootout gui/$(id -u)/fork-kit.fork-align`) stays off. The copy before the one
in use stays for a way back: give the kit a hold, then `ln -sfn` the link `current` to the other folder in `versions/`.
Remove: `gardener-user-install --uninstall` (the kits stay, and follow nothing any more).

## Tests

`tests/*.test.py`, run with `python3 -I -B fork-kit/gardener/tests/NAME.test.py` from the repository root: a fake
GitHub (in the process, and a fake `gh` script), a local fake model over HTTP, a fixed clock, temporary git
repositories and a temporary folder. No root, no systemd, no network. `RedCheck` in each file breaks each rule in a
copy of the code and shows its test then fails.

## General vs project

General (this kit): the runner, the check contract, the report issue, the state, the general checks (review-tiers
too: how a tier is judged; the lens rules come from the merge gate), fork-align and the timers.
Project, in the project's own repository: its review tiers (the file `tiersFile` names, read from the default
branch each run) and the queue config's review rules: what the project's CI and reviews follow is what the
gardener judges by, with no copy on any machine to go stale.
Machine (the machine file only): which projects, their repositories and folders, their schedule, their budgets,
where each project's tiers file is (`tiersFile`) and its waiver words, its brief's rules and state files, the local checkouts `checkouts` watches and
which of them it may fast-forward, and their own checks, given by path. The kit never names a project or a
project's check.

**Moving a machine file's tiers into the project** (an install that still has `tiers` in its review-tiers options):
commit the tiers to the project's repository (or keep the project's gardener entry there, with the tiers in its
review-tiers check), merge it to the default branch, then in the machine file replace `"tiers": {...}` with
`"tiersFile": "PATH"`. Until the second step the report shows `gardener.config-drift`: with only the inline copy, it
still judges and says so; with both, the file judges and the copy is ignored. Done the other way round (the machine
file first), the runs in between are one `review-tiers.tiers-file-unreadable` error each and judge nothing; no
step ever judges by a copy without saying so.
