# ci-demand

Not a composite action: a read-only command that says how much CI a repository ran, per UTC day. Use it to record
a baseline before a CI change and to measure again after it.

```sh
python3 -I ci_demand.py --repo OWNER/REPO --days 7 --cache "$XDG_CACHE_HOME/ci-demand"
python3 -I ci_demand.py --config .github/fleet.json --since 2026-11-01 --until 2026-11-07 --cache DIR --json
```

`--run ID` (repeatable) in place of the days reads only those runs, for a `workflow_run` event: each run's own page,
asked for every time and saved once the run is completed (keyed by its attempt), and its jobs pages (cached as below).
`scorecard.py` counts a run saved this way on the day it was created, before that day's list can be saved.

It needs `gh`, logged in with read access to the repository's Actions. Outside a workflow, run it pinned like any
fork-ci file: `pinned.py --config <pin config> run ci-demand ci_demand.py <args>` ([pinned](../pinned/README.md)).

## What it prints

For each day (a run belongs to the UTC day it was created), then a `total` row:

| Number                   | How it is counted                                                                                            |
| ------------------------ | ------------------------------------------------------------------------------------------------------------ |
| CI hours                 | the sum of `completed_at - started_at` of every job of every attempt; a cancelled job counts the time it ran |
| runs per workflow        | runs by workflow file (`ci.yml`), not by run name                                                            |
| cancelled / failed share | of the day's completed runs (skipped runs included); failed = `failure`, `timed_out`, `startup_failure`      |
| queue wait               | job `created_at -> started_at`: n, p50, p90 (nearest rank), max, per runner label set (`self-hosted,build`)  |
| never reached a runner   | jobs with no runner: cancelled while queued (not in the wait numbers), or still queued now                   |
| runs without jobs        | runs whose jobs could not be verified or were not read before a stop                                         |
| jobs without queue time  | jobs read in a batch (`--jobs batch`): their hours count, their queue wait is not known                      |

A day of which no run's jobs could be read yet has `unknown` CI hours (`null` in `--json`), never 0.

Skipped jobs count nowhere; skipped runs count as runs but cost no request. `--json` prints the same numbers as one
object (`days.<day>`, `days.total`), plus `jobs` (`rest` or `batch`), `incomplete`, `run_list_complete`,
`cache_write_failed` and `cache_cleanup_failed` (see below).

Two choices to keep in mind when comparing before and after:

- **Re-runs count on the day the run was created.** A re-run days later adds its hours to that first day, and a
  re-run of a run created before `--since` is not counted at all.
- **Queue wait includes approval time.** A job that waits for an environment approval (a protection rule) counts that
  time as queue wait, not only the time it waits for a runner.

## Inputs

| Input                  | Meaning                                                                                                 |
| ---------------------- | ------------------------------------------------------------------------------------------------------- |
| `--repo OWNER/REPO`    | the repository; or                                                                                      |
| `--config FILE`        | a UTF-8 JSON file of the project with `{"ciDemand": {"repo": "OWNER/REPO"}}` (other keys are ignored)   |
| `--jobs MODE`          | `rest` or `batch`: how a run's jobs are read (default `ciDemand.jobs` of `--config`, else `rest`)       |
| `--days N`             | the N full UTC days before today; or `--since DAY --until DAY` (both included)                          |
| `--cache DIR`          | required: the caller's folder for saved pages (made 0700 where the OS has modes)                        |
| `--max-requests N`     | stop after N requests (default 2000)                                                                    |
| `--reserve N`          | stop once the rate limit has fewer than N left, so other tools keep working (default 20% of the limit)  |
| `--max-share PCT`      | send at most PCT% of the limit in one rate-limit window, as the token is shared (default 10; 100: none) |
| `--max-wait S`         | wait at most S seconds for a rate-limit window to reset; a longer wait stops the run (default 120)      |
| `--share-file FILE`    | one `--max-share` for all processes of a run naming FILE, each counting its answers in it (no Windows)  |
| `--max-skipped-runs N` | skip at most N runs whose jobs page fails with a server error in one call; one more aborts (default 10) |

## What it guarantees

- **Read-only.** Every request is `gh api -X GET --include <endpoint>`: no field, body or method that could write.
  The one exception is `--jobs batch`: GraphQL takes only POST, so it sends `gh api --include --input - graphql`
  with one fixed `query` of this file on stdin (never a mutation).
- **Rate limit.** One runs-list query per day (a day over the API's 1000-run cap is split in halves), then one jobs
  page per run that was not skipped, so a busy day costs one request per run (`--jobs batch`: one GraphQL query per
  50 runs, see below). It stops at `--max-requests`. The
  reserve and the share are read from each answer's own `X-RateLimit-*` headers (never from `GET /rate_limit`,
  which can be wrong): once fewer than `--reserve` are left, or once this run sent `--max-share` percent of the
  limit in the current window (`X-RateLimit-Reset` names it), it waits for that window's reset when it is at most
  `--max-wait` away and goes on, else it stops (`INCOMPLETE`; run it again and it goes on from its cache). A window
  already below the reserve at the run's first answer in it stops the run: other callers are using it. A 403/429
  waits `Retry-After`, the reset time (at most `--max-wait`) or 60 s for a secondary limit; a longer wait stops the
  run. The default reserve is 20% of the token's hourly limit: 1000 of a user's 5000, 200 of a workflow
  `GITHUB_TOKEN`'s 1000, so it also runs inside a workflow; the default share, 10%, is 500 of 5000 an hour. A
  nightly job that may take hours passes a long `--max-wait` (3600) so it spreads its reads over the windows.
  A run of several processes (several projects, the caller's own export) passes them one `--share-file`: each
  counts its answers there under a file lock, `{"v": 1, "window": <X-RateLimit-Reset>, "spent": N}`, so the share
  holds for the whole run. A file of an older window counts from 0 (a run stopped half-way or yesterday's run); a
  damaged one counts as the whole share (the run waits for the next window); one that cannot be written stops the
  run (`INCOMPLETE`). Each process can send one answer more than the share, as it learns the window from an answer.
  Another tool can count in the same file through `Api(..., share_file=FILE).get(endpoint, 'list')`.
  Server errors and network trouble are retried three times with back-off. If a single run's jobs page still returns
  HTTP 5xx after retries, that run is skipped (logged on stderr, counted in `runs_without_jobs`, marked `INCOMPLETE`,
  exit 3) so the remaining runs still finish; three consecutive live runs failing with 5xx (a cache hit does not reset
  the streak), one more failing run than `--max-skipped-runs` in one call (default 10) or every run failing aborts
  with exit 2.
- **Stops half-way, runs again.** A stop prints what it has, says `INCOMPLETE` (and whether the run list was
  finished) and exits 3. Run the same command again later: every page it saved is read from `--cache`, so no page is
  asked for twice. If the cache could not be written (a read-only folder, a full disk), the result says so (in the
  first line, and `cache_write_failed` in `--json`) and a stop does not say to run again: the pages that failed were not saved, so it
  would ask for them again. Fix the cache folder first.
- **Cache.** A jobs page is saved when the run is completed and all its jobs are final, keyed by run id and attempt (a
  re-run is a new attempt, so a new page). A job is final when its status is `completed`, or when it has a conclusion
  and an end time (GitHub can leave the status of a finished job at `in_progress` for good). GitHub never finishes
  some job records: a job that is still not final 24 hours after its run was completed is saved as `result_unknown`,
  with no time or result made up, and is not asked for again. `jobs_result_unknown` counts these jobs; they do not
  make the run incomplete. In the first 24 hours such a page is not saved and is read again. A runs-list page is saved
  when every run in it is completed and the day ended over an hour ago, and is reused for 12 hours (a later re-run changes it). One check decides both what is saved and what
  is read back: a page that would be refused when read is never written, but fetched and counted live on each run,
  like an unfinished page (GitHub has not been seen to send one; were its `total_count` ever ahead of its list, the
  empty last page would be one such page: a request more each run, the numbers still right). Writes are a `.part-` file then a rename, so a run
  killed mid-write leaves no half page under a name that is read. A file that is broken (bad JSON, nested too deep, a
  bad date, a body that is not an object, or a field missing or of the wrong type, such as `total_count` as text or a
  page without its runs or jobs; a list emptied while `total_count` is above 0; or a run or job in it that is not
  final or lacks a field the counting reads: a job without `created_at`, `labels`, `runner_name`, `status` or
  `conclusion`, a job without a `created_at` date, or a job that ran (reached a runner, not skipped) without both a
  `started_at` and a `completed_at` date), saved for another page or in another cache format (an older or newer
  version of this tool) is fetched again: never a crash, and never counted as no runs, no jobs, 0 seconds or no queue
  wait. Pages GitHub sends always have these fields, so a cache from an older release is read as before. A date must
  be in the form GitHub writes, such as `2026-11-01T12:00:00Z`. A write that fails (a full disk, a read-only folder)
  is reported once and the run goes on with the pages it can read (see above). `.part-` files older than an hour are
  removed; one that cannot be removed (a read-only folder, a directory of that name) is reported on its own line (and
  as `cache_cleanup_failed` in `--json`) and the run goes on.
- **Any OS.** It needs Python 3 and `gh`. Where the OS has user ids (Linux, macOS), a cache folder another user owns
  is refused and the folder is made 0700, also when it existed before; on Windows these checks are skipped. So on
  Linux or macOS the cache folder must allow private permissions: one on a filesystem where chmod has no effect (FAT
  or exFAT, WSL's `/mnt/c`, some network mounts) is refused (exit 2). Pick a folder on a normal disk, such as
  `$XDG_CACHE_HOME/ci-demand` or `~/.cache/ci-demand`. `gh` output and the config file are read as UTF-8 whatever the
  locale (a BOM is fine in the config file).
- Exit codes: 0 complete, 2 bad arguments (also a config file that is not JSON or not of the shape above) or an API
  error (404, no access, network down after retries, an outage of repeated 5xx or too many runs with 5xx, an
  answer with a field missing or of the wrong type), 3 incomplete (budget, inconsistent pages or isolated run 5xx).
  A bad file or answer is one line on stderr, not a traceback. An incomplete run also says so in one line on stderr
  (`ci-demand: OWNER/REPO INCOMPLETE (exit 3): <why>; N runs without jobs`), with `--json` too. A caller that goes on
  after exit 3 (the scorecard still runs on what was saved) must still report it, never turn it into a success.

## Busy repositories: `--jobs batch`

One jobs page per run is one request per run: a repository with thousands of CI runs a day cannot be read inside a
10% share of the hour. `--jobs batch` (or `"jobs": "batch"` in `ciDemand`) reads the jobs of 50 runs in one GraphQL
query (`WorkflowRun.checkSuite.checkRuns`), against GraphQL's own limit: 5,000 runs a day are about 100 queries of 1
point each, while REST answers only the day lists. GraphQL's points get the same `--reserve` and `--max-share`, read
from its answers' `X-RateLimit-*` headers (`X-RateLimit-Resource: graphql`) and counted in `<share-file>.graphql`.

What a check run has: id, status, result, start and end, so CI hours, results and the scorecard's runner minutes and
`green` are the same as with `rest`. What it lacks: the job's queue time (`created_at`) and runner (name and labels),
so a batch-read job has no queue wait and counts under `jobs without queue time`. A run whose jobs page `rest` saved is
read from that page (queue times stay). These runs still take one REST jobs page each: a re-run (a check run does not
say its attempt), a run without `node_id`, one GraphQL does not find, one with more than 100 jobs, and one with a
cancelled job that has time between its start and its end. GitHub gives a job that was cancelled while it waited for a
runner a start too, so only its REST job (the runner) says whether that time was running or waiting. Until that page is
read, the run is one of the `runs without jobs`. A batch page an older version saved with such a job is refused the same
way. These reads are inside the same limits as all others: a stop keeps what it read and the next run goes on.

A job without a runner that did not end as cancelled (a check another tool added to the run) still counts its time in a
batch, as a check run does not show the difference. `rest` and `enrich` give it no time.

A run's check runs are saved as one jobs page
(`.../runs/<id>/jobs?via=graphql#attempt=1`) once the run and every check run are completed.

## Scorecard: time and cost per delivered change

`scorecard.py` is a second command, over files that exist already. It makes no request. It writes a private snapshot
per UTC day of how long changes took from accepted to verified delivery, what they cost, and what could not be counted.
There is no timer: the caller runs it on each event that brings rows (a pull request closed or merged, a CI run
finished, new agent run records), after it has saved that item's rows and pages:

```sh
python3 -I ci_demand.py --config .github/fleet.json --run "$RUN_ID" --cache "$CACHE"   # a workflow_run event
python3 -I ci_demand.py --config .github/fleet.json --days 2 --cache "$CACHE"          # the lists of the days over
python3 -I scorecard.py --config .github/fleet.json --archive "$ARCHIVE" --cache "$CACHE" --state "$STATE" [--day DAY] [--json]
```

The `--days 2` run asks only for list pages not saved yet or older than 12 hours and jobs of runs not saved yet. Without `--day`, `scorecard.py` makes
today's snapshot so far and every earlier day that is still open: one whose snapshot was made before the day was over or
while CI pages of it were missing (`final: false`), one that is damaged, and each day after the newest snapshot (no
event came on it). A day once `final` is made again only with `--day DAY` (any day up to today). A day that is not over
has no run list yet: its CI runs are the ones saved with `--run`, and the missing list is no gap until the day is over.
The newest day is printed in full, the others in one line each (`also_made` in `--json`). `--state` must be a private folder outside every repository (one
inside a git checkout, or equal to, inside or around `--archive` or `--cache`, is refused): it is made 0700 and holds
`<project>/<rollout>/<day>.json` and `<project>/baseline.json`. `--archive` and `--cache` are only read. Exit codes: 0
complete, 2 bad arguments or an unusable folder, 3 written but with `gaps` (or the saved snapshot was kept, see below).

### What it reads

| Input                           | Rows                                                                                                                         |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `<archive>/events/**/*.jsonl`   | one JSON object per line: event rows, or a change's GitHub timeline                                                          |
| `<archive>/releases/**/*.jsonl` | event rows with a `release`                                                                                                  |
| `<archive>/agents/**/*.jsonl`   | the server's [run records](../../../docs/fork/run-records.md), or copied Claude Code transcripts; not both for the same work |
| `--cache`                       | the pages `ci_demand.py` saved: every job of every attempt (a batch page's check runs too)                                   |

An event row is `{"project", "event", "at"}` (a time with a zone) plus what it knows of `change` or `changes`,
`revision`, `run`, `release`, `id`, `area`, `risk` and `size`. Events:

- milestones: `accepted`, `started`, `pushed`, `green`, `ready`, `merged`, `released`, `verified` (installed or playable);
- state: `unready`, `held`, `unheld`, `closed`, `reopened`, `release_cancelled`;
- joins: `linked` (a `run`: a CI run id, or an agent's run, thread or session id), `batched` (a merge train's
  `revision` and its `changes`);
- counts: `wake`, `review`, `missed_failure`, `escaped_defect`, `reverted`, `rolled_back`, `lost_decision`.

A GitHub timeline needs no conversion. `labeled` with `readyLabel` is `ready`:

```sh
gh api --paginate "repos/OWNER/REPO/issues/N/timeline?per_page=100" |
  jq -c --argjson n N '{project: "widgets", change: $n, timeline: .}' >> "$ARCHIVE/events/timelines.jsonl"
```

### How it counts

- **Joins.** A row belongs to the changes it names, else to those of its run id, its release, or its revision. A row
  that joins to none is under `unmatched`: a total, and the row itself in the snapshot of its own day.
- **Shared work counts once.** A run for several changes is split evenly between them. A batch's first list of changes
  is its list; a later row may name a part of it, never more. So a release exported as one `released` row per change
  (with `change`) keeps only its first change: export a release as one row with all its `changes`.
- **Delivered means verified.** Merged or released is its own state, with its age. A cancelled release delivers nothing
  (by time: every `released` row with a later cancel of its id is dropped, so an id that is cancelled and then released
  again counts from the new `released` row). A `verified` row dated before `accepted` gives no elapsed time and a
  `time_order` gap.
- **Stages** run from the milestone before in time, so they add up to the whole. A stage after a missing milestone has no
  number. A project without some milestones names the ones it has in `stages`: a milestone no delivered change has is
  a `stage_never_recorded` gap. `started` is also an agent run linked
  to the change; `green` is also a successful `greenWorkflow` run, the last one before the merge.
- **Holds** are part of the elapsed time and are shown beside it (`held_s`).
- **Tokens** are per provider, raw and weighted (input 1, cache write 1.25, cache read 0.1, output 5). A run whose
  provider reported nothing is a gap, not 0. Tokens of native subagents come without a cache split and weigh as plain input.
  Quota is not read.
- **Null is not zero.** A source without rows gives null, and so do the runner minutes of a change (and the day's
  `ci.runner_minutes`) with a run whose newest attempt has not all its jobs saved, or whose saved jobs are of a newer
  attempt than its saved list page (re-run in between; `runs_without_jobs`); such a run is never `green`. So does a
  `wake`, `review` or quality event that was never seen, unless `recorded` says the project records it.
- **Result unknown.** A job GitHub never finished is no gap: `ci.jobs_result_unknown` counts these jobs, runner
  minutes hold the time of the other jobs only, and its run is never `green`, as its end is not known. If a later page
  has the job's end, only that one counts.
- **Before and after a rollout:** the last 7 active days before it, and the first 7 after it up to the next rollout.
  A day is active when a change or a quality event has a row on it; a day with the rollout in its middle is on neither
  side. Only changes with the same area, risk and size are compared, with the earlier ones weighted to the later mix.
  `improvement_pct` is `1 - after/before` of the median. `savings_shown` is true only with 7 days on both sides and no
  rise in p90, backlog or any quality count; `why_not` names what is missing.

### Runs again, stops half-way, old or empty state

- Each run reads every file again, never an event's copy, and writes a snapshot only when its bytes change. A run that
  stopped half-way, a dropped event or a late row of an open day is made good by the next run without `--day`; with no
  saved snapshot it makes today only. Two runs at once each write whole files (a rename), but the caller should run
  them one after another (a lock it waits on, never one that skips), so that the later one reads the newer files.
- The same files give the same bytes; an export made twice counts once.
- A snapshot holds only rows dated up to its day, so an old day can be made again when rows arrive late. A CI run that
  was not over by the end of that day has no result on it; one that was over and was re-run after it has lost its result
  on that day (`runs_rerun_later`). If there are now fewer rows than a saved snapshot of the day had (under any rollout
  folder), the saved one is kept (`coverage_lost`) and no baseline is frozen; fewer than the newest earlier day's
  snapshot is `coverage_lost` too, and freezes no baseline. There is one snapshot per day: after a rollout is added to
  the config, the day's older snapshot in another folder is removed.
- Writes are a `.part-` file then a rename. A damaged or older snapshot is made again.
- `baseline.json` (the window before the first rollout) is written once and never changed, and not while CI pages are
  missing (`runs_without_jobs`, `runs_not_listed`: `baseline_not_frozen`). Late rows that would change its days,
  backlog, quality counts or a change's kind or elapsed time are reported (`baseline_differs`); a later review of a
  delivered change is not. A damaged one stops the run: move it away to freeze a new one.
- Unread lines, missing sources, a silent provider, and CI runs `ci_demand.py` did not save are all `gaps`. When it
  stopped half-way, a run with only some of its jobs saved is `runs_without_jobs`, and a busy day (over 1000 runs, asked
  in halves) with a half not saved is `runs_not_listed`, counted from the whole day's total.

### Config

```json
{
  "ciDemand": {
    "repo": "OWNER/REPO",
    "scorecard": {
      "project": "widgets",
      "readyLabel": "ready",
      "greenWorkflow": "ci.yml",
      "agentProjects": ["Widgets"],
      "providers": ["codex"],
      "stages": ["accepted", "first_push", "green", "merged", "released", "verified"],
      "recorded": ["wake", "reverted"],
      "rollouts": [{ "revision": "wave-1", "at": "2026-11-10T00:00:00Z" }]
    }
  }
}
```

Only `project` is required. `agentProjects` (default: `project`) are the project ids or titles in run records, or the last
part of a transcript's folder. `providers` are the ones expected to run every week.

## Export: released, verified and accepted rows

`export.py` writes the scorecard rows no other tool writes. Without them nothing is delivered: delivered means
verified, and a stage needs every milestone before it.

```sh
python3 -I export.py --config .github/fleet.json --archive "$ARCHIVE" --git "$CHECKOUT" --cache "$CACHE" \
  --share-file "$SHARE" [--installs JOURNAL]... [--smoke FILE]... [--launches DIR [OWNER/NAME]]... [--json]
```

It imports `ci_demand.py` and `scorecard.py` from its own folder, so it runs from a checkout of the kit (a worktree at
the pinned `ci/vN`), not through `pinned.py`. `--git` is a checkout of the repository the caller keeps fetched with its
tags; it is only read. Its GitHub reads are the release list and the newest issue number, through `ci_demand.Api`
(GET, the same reserve, and the run's `--share-file`). Run it before `scorecard.py`, under the same lock.

| File under `--archive`              | Rows                                                                                                     |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `releases/<project>/released.jsonl` | one `released` per release, `changes` from its git range (never from the notes, which GitHub cuts)       |
| `releases/<project>/verified.jsonl` | one `verified` per release, from verified installs (`--installs`) or passed smoke tests (`--smoke`)      |
| `events/<project>/accepted.jsonl`   | one `accepted` per merged change, at the launch of its writer (`--launches`, a slot-filler's `started/`) |

- **Released.** A release is a published GitHub release whose tag matches `releaseTags`; its id is the pattern's
  group (the version an install names), else the tag. Its changes are the pull requests its tag's commits name (`...
  (#N)` at the end of a squash merge's subject, or `Merge pull request #N`) that no earlier release's tag reached, so
  a rebase that copies old commits does not release them again. Commits a `notFrom` tag reaches are another project's
  history (the upstream a fork follows); a number above the repository's newest issue or pull request is another
  repository's. Fetch tags just before export. The oldest available tag sets the lower bound for later ranges.
  It keeps any previously recorded row. A release removed from GitHub also keeps its recorded row, so later
  ranges cannot claim those changes. The exporter recalculates ranges it can still read, including moved tags.
  A published release missing from `--git` still reports a problem and keeps any recorded row. Without one,
  its changes count in the next release until the tag is fetched.
- **Verified.** `--installs` is a t3-golive `journal.jsonl` (one per machine): a `verify` step done, or a `settle`
  naming the build the owner verified. `--smoke` is JSONL of `{"release", "at", "status": "passed"}`. Per file, in time
  order, a switch up from the release before installs every release it skipped: they count at that switch, also a
  recorded release that GitHub no longer lists. A file's
  first record counts only its own release, as what ran before it is not known. The earliest time wins, and a row once
  written stays when the journal is moved aside or trimmed. The same record twice changes nothing.
- **Modules.** With `module`, one repository releases several modules (tags such as `mod-a/v1.2.3+iabc`), the
  pattern's group (else its match) in a tag names the module, and a release is its whole tag (`releaseTags` has no
  group, and a tag `module` does not match is no release). Records name the whole tag: one append-only `--smoke` file
  can hold every module. A skip counts only inside one module, in publish order (never by version number: one version
  can have several builds). The release tags on one commit are one deploy: the first of them published holds the
  `released` row (its changes), and its `verified` row comes once each module with a tag there has passed, through
  any of its tags there, itself or through a later pass of that module; it counts at the latest of those modules. A
  tag on a later commit is another deploy, even when it reaches the same changes. Without `module`, all releases are
  one line, as before.
- **Accepted.** From a launch record (`kind` writer, `issue`, `startedAt`) on, never made up for work without one. A
  merged change takes the earliest launch, before its merge, of a writer for itself or for an issue its commit names
  (in its subject's `(#N)` before its own number, or `Fixes #N`, `Closes #N`, `Resolves #N`, `Part of #N`) that no
  change merged before it took: one issue's slices take its launches one by one. An open change has no row yet.
  One slot filler serves several repositories, and issue 12 of one is not issue 12 of another, so a record counts
  only for the config's `repo` (case does not matter): its own `repo`, else the `OWNER/NAME` given after its folder
  (`--launches DIR OWNER/NAME`: the filler's config `repo`, as the filler writes `repo` only for an item that named
  one). A record with neither is not counted; `--json` gives the counts (`launches`: `counted`, `otherRepository`,
  `noRepository`).
- **Runs again, stops half-way, old or empty state.** Each file is written whole (a `.part-` file, then a rename) and
  only when its bytes change; the same inputs give the same bytes. A stop of the release list (the cap, the reserve)
  writes nothing (exit 3: run it again). `verified` and `accepted` keep every row they hold, the earliest per release
  or change; delete a file to make it again from its sources. A file's lines of other events, or that are not JSON, are
  dropped. No archive yet: the folders are made (0700). Finished scorecard days are made again with `--day`.
- Exit codes: 0 complete, 2 bad arguments (an `export` section of the wrong shape) or an API error, 3 written with
  `problems` (a missing tag, a record that is not JSON), or stopped before writing.

```json
{
  "ciDemand": {
    "export": {
      "releaseTags": "^v(.*\\.fork\\.[0-9]+)$",
      "notFrom": "^v[0-9.]+-nightly\\.[0-9.]+$"
    }
  }
}
```

`releaseTags` is required (a pattern with one group at most); `notFrom` and `module` (a pattern with one group at
most, for example `"^[^/]+"`) are optional.

## General vs project

General: the command, its counting rules and its cache. Project: only the repository (an argument, or `ciDemand.repo`
in the project's own config file), the `ciDemand.scorecard` facts, and where the caller keeps the cache, the exported
rows and the snapshots (private, off the repository), and the `export` patterns. The examples here, as in
[fleet-route](../fleet-route/README.md), call that file `.github/fleet.json`; the name is the project's choice.

## Keep CI history in the measurement ledger

Run the following from the checked, pinned action directory with the matching Gardener library.
Pin `history.py` alongside the readers. The ordinary single-file commands still work without Gardener.
Use one private ledger outside the checkout, the same cache and share file as the export, and the same
single-writer lock. Replace the existing demand and scorecard calls with these two commands.

```bash
reader=(python3 -IB history.py --lib "$GARDENER/lib" --ledger "$LEDGER")
# Once on migration. Repeat after restoring older cache files. No API reads.
"${reader[@]}" seed --config "$CONFIG" --cache "$CACHE"
# On each collection, after exporting the change timelines.
"${reader[@]}" demand --config "$CONFIG" --cache "$CACHE" --days 3 --share-file "$SHARE" --json
# Keep the existing export.py step here. Run the scorecard even after a budget stop.
"${reader[@]}" scorecard --config "$CONFIG" --archive "$ARCHIVE" --cache "$CACHE" --state "$SNAPSHOTS"
```

A completed run can share a page with a run waiting for days. The ordinary cache refuses that page.
The ledger keeps its membership and completed neighbours, leaves the day open and checks it again
after it ages out of the normal window. A short HTTP 200 page, duplicate IDs, inconsistent totals,
an unsplittable search cap or unsettled jobs on a run completed less than 24 hours ago leave a gap for that day or
run. After that the jobs are saved as `result_unknown` (see Cache above), which also clears a gap an older version left.
The reader reports the reason, continues with other items and exits 3. When pages disagree, it
refreshes cached pages once and reuses live answers. Request and rate limits still stop the read.
Each scorecard covers the whole history through that date. Count a missing interval once across
snapshots. The affected UTC dates are in `ci.intervals`. Older snapshots without `final` reopen if they
recorded missing pages.

- `demand --days` reads the requested lists and jobs first, then retries up to three older open days
  using the same API client, request cap, reserve and shared rate limits. Each pass resumes after the
  last attempted day and wraps around. Only the requested days enter its printed totals.
  Use `--since DAY --until DAY` to target a known interval. Forward late workflow events through
  `demand --run ID` with the same config, cache and share. An unobserved rerun outside the refreshed
  dates requires an event or an explicit reread.
- `ci_page` holds compressed field projections by repository and API key. Run and job IDs, attempt,
  SHA, workflow, timestamps, outcomes, labels and a runner-present flag survive cache removal.
  Step contents, job output and runner names are discarded. The ledger commits before cache replacement.
  The scorecard deduplicates jobs across attempts and prefers REST details over batch fields.
- `ci_delivery` joins runs to merged, released and verified changes using the exported events.
  `hour` stores day buckets at UTC midnight, including queue and execution histograms, retries, jobs
  cancelled or never started, unknown result, pool and queue counts. `api` buckets count demand requests
  and observed API costs by resource. A smaller bucket cannot replace a fuller one.
- `ci_day` records list and job coverage. `ci_transition` keeps changes including repair. `ci_gap`
  keeps a failed read visible over older receipts until a successful read clears it. `ci_cursor`
  stores the repair and enrichment positions for each repository. For a day
  confirmed lost at the source use `lost --config "$CONFIG" --day YYYY-MM-DD` on the same reader.
  This stops automatic retries and leaves the gap visible. An explicit successful repair closes it.
  Empty, corrupted and older unsupported inputs do not certify zero activity.
- A saved batch page with a cancelled job whose run time is not known (see "Busy repositories") opens its day: the
  bucket counts the job under `unknownRunTime`, without seconds, and replaces the one that counted its waiting. `demand`
  reads the run by REST when its day is in `--days` or comes up for repair, and the next scorecard closes the day.
  Scorecard snapshots that are `final` are not made again by this: use `scorecard.py --day DAY` for each.
- Batch-only jobs lack pool and queue data. To fill them separately run
  `"${reader[@]}" enrich --config "$CONFIG" --cache "$CACHE" --share-file "$SHARE" --max-requests 200`.
  This uses REST job pages only, resumes from saved pages and never repeats the list or GraphQL pass.
  Repeat after a budget stop and rebuild the scorecard. An inconsistent run remains open and the next
  pass starts after it. Coverage of IDs alone cannot prove these fields.
- Feed the existing dispatcher journal with
  `journalctl --user -t fork-github -o json | "${reader[@]}" fleet --host "$HOST"`.
  Overlapping exports deduplicate by a hash of the journal cursor. Counts include dispatcher and
  schedule-kick API responses, free 304s, successful heartbeat writes and stopped dispatcher passes.
  Older journals lack the heartbeat route and stopped-pass marker. Silence cannot prove zero errors.
