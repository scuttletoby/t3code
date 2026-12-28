# schedule-kick: start scheduled workflows on time, from a host

GitHub starts `schedule` workflows on a best-effort basis, and on busy days that means hours late: a daily cron
created 8 hours after its time, a 5-minute cron that starts only every few hours. `schedule-kick` is a small
command that a systemd timer runs every 5 minutes. For each workflow listed in a config file it sends one
`workflow_dispatch` once the workflow's cron time (plus a few minutes' grace) has passed and no run of it exists for
that time yet. The workflow keeps its `schedule` trigger as a fallback (for when the host is off). GitHub's own
`schedule` run for a time the tool already started still comes, often hours later: a slot runs once only when the
workflow's first job is the [late check](#late-schedule-runs) below. Without it, a kicked slot can run twice.

Linux with systemd (user units). Plain Python 3 standard library; nothing to install but the kit.

## What one tick does

For each entry of the config:

1. **Slot:** the latest time the entry's cron names (UTC, like GitHub) that is at least the grace ago
   (`graceMinutes`, 5 by default): GitHub's own run, when it comes on time, is then found and nothing is sent.
2. **Done already?** If the state file says this slot was handled, nothing happens (no API call).
   An entry with a declared [hold](#holds) stops here too, with the result `held`.
3. **After an error** it waits 5 minutes before the next call for that entry, doubling up to an hour.
4. **One runs-list call:** a `schedule` or `workflow_dispatch` run of the workflow on the entry's `ref`, created at
   or after the slot (GitHub's, one by hand, an earlier dispatch), means the slot is done. A `pull_request` or
   `push` run, or one on another branch, does not count: anyone can make a pull request run, and it must not hold
   off the scheduled job. Otherwise **one** `workflow_dispatch` with the entry's ref and inputs.
5. **Record** the slot in the state file (written to a temporary file, then renamed into place).

The workflow needs a `workflow_dispatch:` trigger (with the inputs the entry sends). At most one runs-list call and
one dispatch per entry per tick: 50 entries at most, so even a full config stays far inside the API budget. With
`ghAs` count about twice that (`gh` first looks the workflow file up, and `gh-as` may fetch a token for each call),
out of the App installation's budget, which every user of that App shares.

## Config

`~/.config/schedule-kick/config.json` of the user whose timer runs it (`$XDG_CONFIG_HOME` if set; `--config` for
another file). Project facts (repositories, workflow files, crons) live only here, never in the kit. An example
with placeholder names:

```json
{
  "version": 1,
  "auth": { "ghAs": "/usr/local/bin/gh-as" },
  "entries": [
    { "repo": "OWNER/REPO", "workflow": "nightly.yml", "cron": "17 4 * * *", "ref": "main" },
    {
      "repo": "OWNER/OTHER",
      "workflow": "sweep.yml",
      "cron": "*/15 * * * *",
      "ref": "main",
      "inputs": { "mode": "quick" }
    }
  ],
  "heads": [
    {
      "repo": "OWNER/REPO",
      "workflow": "tests.yml",
      "graceMinutes": 10,
      "maxPerPass": 3,
      "quietMinutes": 30
    }
  ],
  "keepOn": [
    { "repo": "OWNER/REPO", "workflows": ["tests.yml", "follow.yml"], "maxBackoffSeconds": 60 },
    {
      "repo": "OWNER/OTHER",
      "every": true,
      "off": { "release.yml": "upstream's release; this fork never publishes" },
      "maxPerPass": 3
    }
  ]
}
```

`entries`, `heads` and `keepOn` are each optional, but a config needs at least one entry in one of them. `heads`
and `keepOn` are described in [Heads](#heads-every-trusted-head-gets-a-run) and [Keep-on](#keep-on-turn-workflows-back-on).

- `cron` is a copy of the workflow's own `schedule` line. Each field takes a number, `*`, `A-B`, `*/N`, `A-B/N`
  or a comma list of those. Anything else (names such as `MON`, `@daily`, `?`, `L`, six fields, `5/15`) is
  refused, so the tool never reads a line differently from GitHub. When both day fields are set, a day matches
  either (as in GitHub's cron).
- A workflow with several `schedule` lines: only the entry's line is kicked. Its runs list cannot tell the lines
  apart, so an on-time run of another line created after this line's slot counts as this slot's run. The late
  check (below) never ends a run of another line.
- One entry per repository and workflow file: the run list cannot tell two entries for the same workflow apart.
- `inputs` are strings (`"true"`, not `true`) without control characters.
- `graceMinutes` (0 to 60, default 5), for all entries at the top level or for one entry: how long after its slot
  an entry waits for GitHub's own run before it dispatches. Keep it above any gap between the host's clock and
  GitHub's (see Clock jumps). A cron whose slots can come less than `graceMinutes` + 5 minutes (the timer's tick)
  apart is refused: its dispatch would land after the next slot and count for it, so only every other slot would
  run. `*/5` needs `graceMinutes: 0` (safe with the late check: GitHub's on-time run then finds the dispatch and
  ends); a line with slots under 5 minutes apart cannot be kicked.
- `holds` (optional): names of [holds](#holds) that keep this entry from starting.
- `ref` should be the default branch: GitHub's `schedule` runs are on it, and only runs on `ref` count.
- `auth` is exactly one of:
  - `{"ghAs": "/usr/local/bin/gh-as"}`: the [gh-apps kit](../gh-apps/README.md)'s App login (`gh run list` and
    `gh workflow run`, both on its list). The App needs Actions read and write on each listed repository. The path
    must end in `gh-as` (never `gh` itself), and its real file must be root's, in folders only root can change, as
    the gh-apps kit installs it: a user's own copy (`~/.local/bin/gh-as`) is refused.
  - `{"tokenFile": "/path/to/file"}`: a fine-grained token with **Actions: read and write** on the listed
    repositories only, in a file of this user with mode 600 (anything else is refused).

  A person's own login is never used: `GH_TOKEN`, `GITHUB_TOKEN` and gh's stored login are not read.

- `authByOwner` (optional): another login for the repositories of one owner. A fine-grained token belongs to one
  resource owner (a user or an organisation), so a host that kicks repositories of two owners gives the second
  owner's token here; every `entries`, `heads` and `keepOn` repository of that owner uses it, the others `auth`:

  ```json
  {
    "version": 1,
    "auth": { "ghAs": "/usr/local/bin/gh-as" },
    "authByOwner": { "ORG": { "tokenFile": "/home/USER/.config/schedule-kick/org-token" } },
    "keepOn": [
      { "repo": "OWNER/REPO", "workflows": ["tests.yml"] },
      { "repo": "ORG/SITE", "workflows": ["deploy.yml"] }
    ]
  }
  ```

  Each value is one `auth` of the two kinds above, with the same checks (a token file of this user with mode 600;
  root's `gh-as`); owner names match without case, at most 20, and an owner given twice (in any case) refuses the
  config. `auth` stays required and is the login of every other owner, so a config without `authByOwner`, or with
  `{}`, works as before (but for a refused token, below). Two owners with the same token file share one login and
  its budget. The status file (`auth` of each entry; `auth` of each repository in
  `keep-on-status.json`) and `schedule-kick check` name the login each entry uses, by kind and where it comes from
  (`tokenFile (authByOwner ORG)`, `ghAs (auth)`), never a token. `check` also warns of an owner no repository uses.
  One owner's token failing (revoked, no access: HTTP 401 or 404) is that owner's entries' error: they wait as for
  any error and the other owners' entries still run. A rate limit or a low budget of any login pauses every entry,
  as with one login. That is right for fine-grained tokens, whose budget GitHub counts per user (two tokens of one
  user share it anyway); with two `gh-as` app logins, whose budgets are apart, one login running low holds the other
  owner's entries up to an hour. A refused token's answer (HTTP 401) carries no login's budget and pauses nothing,
  with one login too: before `authByOwner` a revoked token paused the tick after its first call; now each entry
  calls once, shows the error and waits on its own (5 minutes, doubling, at most an hour).

  Why one login per owner rather than an `auth` on each entry: the token's owner is what decides which token a
  repository needs, so the owner is the key. One line per owner covers its `entries`, `heads` and `keepOn` alike,
  and an entry can never name a token of another owner.

A config the tool does not fully understand (bad JSON, an unknown key, a bad cron, a token file others can read or
that is missing, `authByOwner`'s too, two entries for one workflow) is refused as a whole: nothing is sent, the
reason goes to the journal and to the status file, and the exit code is 2. `schedule-kick check` reads the config
and prints each entry's last slot and login, without the network.

## Holds

An entry whose target is away on purpose (a test server that is being moved) should wait, not fail every slot. Name a
hold in its `holds` (several entries may share one) and write `<state dir>/holds/<name>.json` while it lasts:

```json
{ "why": "the test server is being moved", "until": "2026-12-20T08:00:00Z" }
```

While the file is there the entry makes no API call, and its status is `held` with the name and the reason; that is no
error. Without `until` it holds until the file is removed. A file that cannot be read, or whose `until` is not a time
with a zone, holds too. Nothing is recorded for the slots that pass, so the first tick after the hold sends one run for
the latest slot (unless a run exists since), never one per missed slot. Holds are for `entries`; `heads` and `keepOn`
do not read them.

## State and status

`~/.local/state/schedule-kick/` (`$XDG_STATE_HOME` if set; `--state-dir` for another folder), mode 700:
`state.json` (the last slot handled per entry, errors and waits), `status.json` (the last tick: `ok` and one line
per entry; in a pause `ok: false` and `pausedUntil`) and `lock`. `schedule-kick status` prints the status and exits
1 unless the last tick was fine. Every
tick also logs one line per entry to the journal (`journalctl --user -u schedule-kick`); an error exits 1, so
`systemctl --user --failed` shows it.

## Runs again, stops half-way, old or empty state

- **Runs again** (same slot): the state file says the slot is handled; no API call, no second dispatch. Two ticks
  at once: the second finds the lock held and does nothing.
- **Stopped half-way** (dispatch sent, state not written): the next tick's runs-list call finds that run and
  records the slot; nothing is sent again. The state is written after each entry, so a stop keeps what is done.
- **Old, broken or missing state:** read as empty and reported; the run list still stops a second run, so the
  only cost is one runs-list call per entry. Entries no longer in the config are dropped from it.
- **Host off or asleep past slots:** only the latest slot counts, so a host back after a day sends at most one
  run per entry, never a burst.
- **Clock jumps:** back: the slot is an older one whose run exists, so nothing is sent; waits that now lie more
  than an hour ahead are dropped. Forward: one run for the new slot, as for a host that was off. A host clock a
  little ahead of GitHub's, with the state file lost: the grace puts the dispatch after the slot in GitHub's time
  too, so the run list still finds it (with `graceMinutes: 0` it may not, and the slot can run twice).
- **Refused start (422):** a 422 dispatch refusal about the request itself (bad inputs, missing `workflow_dispatch`,
  missing ref — not a workflow or repository switched off at the moment, and not 401/403/404/409, which keep the
  retry backoff so a transient login or access fault can still rescue the same slot) is logged with the repository,
  workflow and GitHub's message, recorded in `state.json` for that slot and request (`ref` and `inputs`), exits 1 on
  the pass that got it (`status.json` `ok: false`) and raises **one** `dispatch-refused` alert. Running again for the
  same slot and request makes no API call, exits 0 (so `unit-watch` does not fail the unit every 5 minutes) and sends
  no second alert, while still logging the refusal and keeping `status.json` `ok: false`; changing `ref` or `inputs`
  in the config tries again for the same slot, and the next cron slot gets its own chance. Stopping half-way after the
  refusal is saved keeps it (no second dispatch) and retries an unsent alert after an hour (`alertTriedAt`). An old or
  partial `refused` record without `request` and `error` is ignored rather than treated as `done`, so it cannot hide
  work.
- **GitHub errors:** one entry's error, or a fault in the tool, does not stop the others; it waits (5 minutes,
  doubling, at most an hour) before trying again. A tick that breaks outside one entry writes `ok: false` and the
  reason to the status file and exits 1. A rate limit (also GitHub's secondary limit: a 403 or 429 with
  `retry-after`, or its message), or fewer than 100 calls left on the token, pauses every entry until GitHub's
  reset or `retry-after` (at most an hour; 15 minutes if GitHub gives none, as `gh-as` never does). `gh-as` reports
  no count of calls left, so with `ghAs` only a rate-limit error pauses. No retries inside a tick. A rate-limit
  refusal is that pause, not an error: the budget is shared by every token of the user, and something else can use
  it up (this tool's own calls are few), so the entry reads `paused`, takes no wait of its own and the tick exits 0;
  the first tick after the reset calls again. A pause is never silent: `status.json` says `ok: false` with
  `pausedUntil`, and the owner gets one `api-budget` message through the alert channel, at most one an hour
  (`budgetTriedAt` in `state.json`; a tick in the pause sends it when none was tried within the hour). A heads pass
  that was refused makes no quiet check either.
- **Many other runs:** one runs-list call reads up to 100 runs of the ref since the slot. If more than 100 push runs
  come first, the slot's run is not seen and one dispatch is sent: the tool errs towards running, never towards
  being held off.

## Heads: every trusted head gets a run

GitHub drops the events of a workflow while it is switched off, so a pull request head can end up with no run at
all. Each tick, for each `heads` entry, makes **one** GraphQL call: the 100 most recently updated open pull requests,
each head commit with its GitHub Actions check suites. Only trusted heads count: heads of pull requests from a branch
of the same repository; a pull request from another fork is never dispatched. The default branch's tip is never
dispatched (#1858: a run of every merge is what a daily full run of the project saves). A head with any run of the entry's workflow
(any event, any state) needs nothing. A head without one is recorded the first time it is seen, and once it has been
seen for `graceMinutes` (0 to 60, default 10) it gets **one** `workflow_dispatch` on its branch with the inputs
`ref` (the head's commit) and `head` (`true`); at most `maxPerPass` (1 to 20, default 3) attempts a tick (refused
ones count too), the heads due longest first.

**Run cap** (#1858, #2438): before the first dispatch of a tick, `common/hosted_jobs.py` (shared with the slot
filler) counts the **GitHub-hosted jobs** the repository started in the last 10 minutes and the last hour, of every
workflow and every event (GitHub blocks a whole repository's Actions for its hosted compute, not one workflow's). Only a
job a GitHub-hosted runner took counts (its runner group is "GitHub Actions"): not a self-hosted one, not a skipped
one, not one cancelled before a runner took it; a re-run counts again. A tick dispatches only while fewer than
`maxHostedJobsPer10Minutes` (1 to 5000, default 80) started in the last 10 minutes and fewer than
`maxHostedJobsPerHour` (1 to 5000, default 320) in the last hour, its own dispatches included at `hostedJobsPerRun`
(1 to 500, default 10) jobs each. The other due heads are held for a later tick (nothing is recorded for them), so a
burst of heads without a run, as after Actions is turned back on, cannot start a burst of runs. Why these defaults
(GitHub blocked the fork at about 400 hosted jobs an hour): `common/hosted_jobs.py`. `maxRunsPer10Minutes` and
`maxRunsPerHour`, the run counts before #2438, are no longer read; a config that has them still loads.

The count reads the runs created in the last hour (pages of 30, small enough for a reply) and each run's jobs, except
a run its cache (`hosted-jobs-<owner>--<name>.json` in the state folder) holds as finished at the same attempt; a
count younger than 2 minutes is answered from the cache. An unfinished run is read again each count, also one
created before the hour.

A hold is never silent and never endless. The tick's line and `schedule-kick status` say how many heads are held, the
counts and how long the oldest has waited. When room opens, the head held longest goes first. A head held for
`maxHoldMinutes` (1 to 1440, default 30) is sent although the cap is reached, at most one a tick and only when the
cap left the tick no room at all, and the line says so. So on a repository that never drops under the cap this adds at
most 12 runs an hour per entry, and with several heads held each next one waits 5 minutes more. Two entries of one
repository share one count a tick. A count that fails is an error about the whole entry: it waits, as for any error,
and its heads are held as by a reached cap, so the longest-held one still goes after `maxHoldMinutes` (#2438: a count
that keeps failing never holds a head for good, and never opens the cap for the others).

Every head gets a **run**, not a **result**: a head with a run in any state counts as done, so a run cancelled by
hand, lost with its runner or stuck queued is never dispatched again here (the fleet's watch and sweep and
`fork-ci-rerun` deal with those), and a head run whose pull request also has no fork-checks run (both events dropped
in one switch-off) fails in `fork_ci_result` and is not dispatched again either.

The workflow needs a `workflow_dispatch` with a `ref` input and a boolean `head` input that makes the run test its
own commit (`github.sha`, where its checks land), not the commit `ref` names: if the branch moved between the
GraphQL call and the dispatch, the new head is the one that is tested and gets the result. Its result stands in for
the pull request's own run, so it must never be weaker: fork-tests.yml's head run tests the pull request's merge
commit, scans for secrets as that pull request's run and runs every job. A branch whose workflow file is older than
the `head` input (HTTP 422 "Unexpected inputs") or has no `workflow_dispatch` refuses the dispatch for good: that
commit is recorded as refused, alerted once and not sent again (its next push brings the new file). Any other 422
is about that one commit: that head alone waits (5 minutes, then 10) and after 3 refusals is recorded as refused and
alerted once, while the heads after it go on in the same tick. "Cannot trigger a 'workflow_dispatch' on a disabled
workflow" (switched off at that moment, #517), and every error that is not a 422, are about the whole entry: it
waits (5 minutes, doubling, at most an hour) and tries again. That wait goes on counting across ticks whose GraphQL
call works and ends only after a tick with no such error. Fewer than 100 REST calls left stops the dispatches of
the tick. With `ghAs` the App needs Actions write and read access to pull requests and contents.

**GitHub blocks Actions on the repository.** GitHub can refuse every dispatch of a repository with HTTP 422 "Actions
has been disabled for this repository" while its Actions setting still reads enabled (a block on GitHub's side; on
12-12 it lasted hours). That is about the repository, not the commit: the entry pauses (`blocked` in the state), the
head keeps its tries, **one** alert-channel message says so (marked told only once it went out; a failed send is tried
again on a recheck an hour later), and the entry tries again every 15 minutes (one GraphQL call and one dispatch; the
block does not add to the doubling wait of other errors). A tick in which a dispatch is answered otherwise and none
gets the block ends it; the heads go on and none is given up. A tick in which no head is without a run lets the mark
go too (a later block is alerted again). State from before this rule may hold heads refused (or waiting on a try)
because of the block's 422: they are let go on load and sent again.

**No run for a while.** A second net for any other stall: when a head has waited for a run for `quietMinutes`
(above `graceMinutes`, at most 1440; default 30, or twice the grace when that is 30 or more; 0 is off) and the
repository's newest run of any workflow is as old (or there is none), one ALERT line, an error exit and **one**
alert-channel message for that stretch (`quiet` keeps the newest run's time; a new run ends it). It costs one REST call
a tick, only while such a head waits; it also runs while the entry waits after errors, not while GitHub blocks it.

| Case                                                     | What happens                                                                                                                                               |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Runs again                                               | a head is recorded as sent before the call and never sent twice, also when its run is slow to show                                                         |
| Stops half-way                                           | sent, state not written: the run's check suite shows next tick, nothing is sent again                                                                      |
| Sent, but no run shows within 30 minutes                 | one ALERT line, an error exit and one alert-channel message (`lost`), not sent again                                                                       |
| No runs at all, empty or broken state                    | first tick records the heads; the check suites are what stop a second dispatch, not the state file                                                         |
| A head force-pushed mid-pass                             | a pull request whose head moved while GitHub answered waits a tick; marks of heads gone stay 7 days                                                        |
| More check suites on a commit than read (50), none a run | not sent (cannot tell), with a note                                                                                                                        |
| API error                                                | that entry waits (5 minutes, doubling, at most an hour); a rate limit, or a low REST or GraphQL budget (each counted apart), pauses                        |
| GitHub refuses for the rate limit                        | no error: the tick pauses, the entry reads `paused`, a refused head keeps its mark as it was and is sent after the reset                                   |
| A 422 about one commit                                   | that head waits on its own (5, then 10 minutes), refused after 3; the heads after it go on                                                                 |
| GitHub blocks Actions (422 "Actions has been disabled")  | the entry waits, one try every 15 minutes, one alert; no head uses a try; old state: no `blocked` mark is none, heads refused for the block are sent again |
| Heads wait, no new run for `quietMinutes`                | one alert a stretch (marked before it is sent: never twice); a new run ends it; old state has no `quiet` mark: read as none                                |
| Run cap reached (#1858)                                  | due heads held for a later tick, nothing recorded, the oldest first; after `maxHoldMinutes` one a tick goes anyway                                         |
| Counted, then stopped before a dispatch                  | nothing recorded, the next tick counts again; an empty run list is full room                                                                               |
| A failed count (a read of the runs or of one run's jobs) | no count, never a partial one: the entry waits like an API error and its heads are held as by a reached cap; after `maxHoldMinutes` one a tick goes anyway |
| Hosted-job cache missing, broken or ahead of the clock   | read again from GitHub (more calls, never a wrong count); a failed write only costs the cache                                                              |
| A config without the run cap's keys                      | the defaults: 80 hosted jobs in 10 minutes, 320 an hour, 10 a dispatch, held at most 30 minutes; the old run keys are ignored                              |

Budget: one GraphQL call a tick per entry (a few points of the 5,000 an hour); in a tick with a head due, the
hosted-job count (the hour's runs in pages of 30, plus one jobs read for each new or unfinished run; none when the
cache answers), plus at most `maxPerPass` dispatches.

## Keep-on: turn workflows back on

`schedule-kick keep-on` (its own timer, every 15 seconds) makes one workflow-list call per `keepOn` entry and turns
back on (`PUT .../enable`) each workflow the entry names that is `disabled_manually` or `disabled_inactivity`. Each
re-enable is one `ALERT` line in the journal (`journalctl --user -u schedule-kick-keep-on`), counts in
`keep-on.json` and is told to the owner (below). A named workflow that is missing, in another state (`disabled_fork`), or that cannot be turned on
(an API refusal; a rate-limit refusal is a pause, below) is an error line, exit 1, and a message through the machine's [alert
channel](../common/README.md#the-alert-channel) (event `workflow-off`), at most once an hour for each workflow. It
never switches a workflow off (the GitHub client has no call that could), and it never touches a workflow the entry
does not name. A config or token file that is refused (missing, readable by others) keeps nothing on: exit 2, and an
alert at most once an hour. The token needs Actions write. Budget: at most one list call per entry every 15 seconds plus one per
re-enable, and far fewer while nothing changes (below). `schedule-kick status --keep-on` prints the last pass. Runs again: an `active` workflow needs no call;
two passes at once: the second does nothing (its own lock). Stopped after a re-enable, before the state is written:
the next pass finds it on. A broken state file reads as empty.

**The API budget.** Every token of one GitHub user shares one budget of 5000 calls an hour, so something else can use
it up. Fewer than 100 calls left is a _low-budget pause_ until GitHub's reset: the owner hears of it once (event
`api-budget`, at most once an hour), the status shows it as a warning, and keep-on goes on as before, since an
unchanged answer is a free 304 and turning things back on is its job; a re-enable in the pause says the budget was
low. A rate-limit refusal (HTTP 403 or 429) is a _hard pause_: no call at all until GitHub's reset (or
`retry-after`). It is not an error: the targets read `paused`, no target alerts, the pass exits 0, and the owner hears
once through the same `api-budget` message (at most once an hour) that the budget is used up until the reset. The
first pass after it calls again; a target error left by an older version's refusal clears at its next good answer.
A low budget seen later never shortens a hard pause. A
token of its own budget (a GitHub App installation, or a machine account) would keep keep-on apart from the rest;
that is not built.

**It never goes quiet unseen.** A message that cannot be sent is kept in `keep-on.json` (`alertFailed`: when and
why) until one goes out, and the status file shows it as a warning of each repository, so the gardener's daily
report shows a keep-on nobody hears (`schedule-kick check` shows what is wrong with the channel). A problem is told
at most once an hour while it stays the same; another problem (its text up to the first colon differs) is told at
once. A pass that cannot write its state (a full disk) still makes its calls and turns things back on, exits 1 and
sends one message (event `keep-on-broken`) with what it did, at most once an hour: the hour is the time of the file
`keep-on.alerted`, which the first pass makes, since dating a file needs no free space. A pass that breaks (a bug)
sends the same kind of message.

**The owner hears of every re-enable**, by a message through the alert channel (event `workflow-off`, or `actions-off`
for the setting below), at most one an hour for each workflow. The ones within that hour are counted and told together
after it ("turned it back on 3 times since the last message"). `keep-on.json` marks the workflow `pending` before the
call, and the mark goes only once a message went out, so a failed send, or a pass that stops after the call, is told by
a later pass.

**Actions itself, for the whole repository.** With `"actionsSwitch": true` in an entry, keep-on also reads the
repository's Actions setting and turns it on when it is off, at the first pass too: the key is the owner's word that
Actions is meant to be on. Take the key out before switching Actions off on purpose. Turning it on sends back the
allowed actions (`allowed_actions`, `sha_pinning_required`) of the last answer that said on, since GitHub may set what
it is not sent to its default, then reads the setting again. The message says whether the allowed actions are as
before; another policy is also an error of that pass (switching Actions off and on must not widen which actions may
run), and one keep-on never saw (Actions off at its first pass) asks the owner to check them. It needs a `tokenFile` login whose token has **Administration: read and write** beside Actions. Whoever has
that token can change the repository's settings, so only root should be able to read it
([Keep-on as its own user](#keep-on-as-its-own-user)).

- **How often, and what it costs.** Such an entry makes both calls every pass, 15 seconds apart (`maxBackoffSeconds`
  defaults to 15 here, not 60). An unchanged answer is a 304 and free, so a quiet repository costs about 12 counted
  calls an hour: both answers are read in full every 10 minutes. A re-enable costs two more: the turning on and the
  read after it.
- **A token that may not.** Without Administration the read is refused (HTTP 403 or 404); with read only, turning it on
  is. Both are an error and an alert (at most once an hour), and the setting is asked for again after 5 minutes, since a
  refusal counts against the budget. The entry's workflows are kept on meanwhile.
- **An expired or revoked token** (HTTP 401) fails both calls of the entry: errors and alerts for each.
- **State.** Broken or missing state is a full read. The rest is as for a workflow: passing faults, a rate limit, a stop
  half-way.

**A passing fault is not an error at once.** GitHub not answering at all (a name that does not resolve for a few
seconds while the machine's updates restart systemd-resolved, a dropped connection) or answering 5xx is tried again
inside the call for up to 20 s (2, 4, 8 s apart; the same for every read and enable of the tick too, never for a
dispatch, which GitHub may have taken: the next tick reads the run list first). A list call that still fails is
printed on every pass, but the pass fails (exit 1, alert) only when `SHAKY_PASSES` (3) passes within 10 minutes had
one: `shakyAt` in `keep-on.json` keeps their times, and a missing or broken list is none. A good pass does not set
it back, so a list call that fails every other time is an error at its third fault too. A refusal (401, 403, 404)
and a failed enable fail the pass at once, as before. All the GitHub calls of one pass, retries and a gh-as that
hangs included, share one deadline of 60 s (`PASS_SECONDS`): a call after it is not made and counts as a passing
fault, so a pass always writes its state well inside the unit's `TimeoutStartSec` (2 min), before it sends an
alert. A tick (every 5 minutes) has no count of its own: [unit-watch](../unit-watch/README.md) holds a unit's first
failure until its next run.

**Cheap while nothing changes.** Each list call sends the ETag of the last answer (`If-None-Match`). GitHub answers
`304 Not Modified` when the list is the same, and a 304 does not count against the rate limit; keep-on then reuses the
rows of that last answer. When an entry's list came back unchanged (a 304, or with `ghAs`, whose `gh workflow list`
cannot send an ETag, the same rows) and nothing was turned on and nothing failed, the entry waits longer before its next
call: 30 seconds, then 60, doubling up to `maxBackoffSeconds` (an entry key, 0 to 3600, default 60, or 15 with
`actionsSwitch`; 15 or less is a call every pass). Meanwhile the status shows the last call's results for that entry. Any change in the list, a re-enable, an
error, a config change of the entry or of the login its repository uses, or `--accept` goes back to a call every
pass. The cost: a workflow switched off during a wait is seen up to about `maxBackoffSeconds` plus one timer period
(15 s) later, and GitHub drops its events until then; keep it short for workflows whose events matter. The 304 relies
on GitHub's ETag changing with any workflow's state (it is a hash of the answer, which has each `state`); in case it
ever did not, a list call goes without the ETag when the last full answer is 10 minutes old, and the one after a
re-enable does too, so a switch-off never stays hidden longer than that. The ETag, the rows and the wait are in
`keep-on.json` (`lists`, one record per repository); state from before this, or a record that is broken, is no
record: one full list call, as before.

**A block on GitHub's side.** GitHub can refuse every dispatch of a repository with HTTP 422 "Actions has been
disabled for this repository" while each workflow reads `active` and the repository's Actions setting reads enabled,
so the workflow list cannot show it. Every 15 minutes each entry's repository gets one probe: a `workflow_dispatch` of
one of its active workflows (one the entry keeps on) on the branch `schedule-kick-probe-no-such-branch`, which does not
exist, so no run starts. The probe is logged under `"route": "POST probe"` in the `fork-github` REST journal (apart
from real `"POST workflows"` dispatches), and GitHub's usual 422 (`No ref found for: ...`) logs one line with the
repository, workflow and answer text to keep-on's journal. Only GitHub's usual answer to that (422 "No ref found for: ...") means Actions takes
dispatches; GitHub answers the block before it looks for the branch (tested on a blocked repository). The block's 422
makes the status target `OWNER/REPO#actions` read "Actions off (blocked by GitHub)": an error on every pass (exit 1)
until a later probe gets "No ref found", and **one** alert-channel message (marked told only after a send works; a
failed send is tried again an hour later). Nothing on the machine can lift such a block: the message
points at the repository's Actions tab and the account's mail. The probe time and the block are in `keep-on.json`
(`probes`); state from before it has none and the next pass probes. Any other answer (another 4xx, a 5xx, no
network, a rate limit; a 404 may be a login that lost access) is a warning and keeps what the last probe found; a pass
whose list call fails or that is paused (a low API budget included) makes no probe and shows the last one's status.
So does a pass that finds the Actions setting of an `actionsSwitch` entry off, or turns it on: GitHub gives the same 422
for that, and it is not a block on GitHub's side. A probe GitHub takes (a branch of that name
exists and got a real run) is an error on every pass with **one** message to delete the branch, and that repository
is not probed again: every 15 minutes one read asks whether the branch is still there, and the probe starts again
once it is gone.

Each re-enable line also says what GitHub's state tells about who switched it off: `disabled_manually` is a person or
a token (the repository's API does not say which; the owner's security log does, `action:workflows.disable_workflow`),
`disabled_inactivity` is GitHub itself, after 60 days without activity in the repository.

**Every workflow of a repository.** An entry with `"every": true` and an `off` object, in place of `workflows`, keeps
every workflow of the repository on except the ones `off` names, each with the reason it is meant to be off (1 to 200
characters, at most 100 names). `off` is required: `{}` is the owner's word that none is meant to be off. `off` names
match the repository's file names without case (`ci.yml` covers `CI.yml`); a name that matches only without case, or
matches no workflow (renamed or deleted), is a warning. A workflow in `off` is left as it is (keep-on never switches
one off; one that is on reads `listed as off but active` in the status). A workflow GitHub lists as `deleted` is
skipped. The entry reads one page of the list (100 workflows): a full page is an error, since it cannot tell it saw
them all. The status names a list error as `OWNER/REPO (every workflow)`.

- **The first pass only reports.** The first pass of an `every` entry (no `OWNER/REPO *` record in `keep-on.json`
  yet) turns nothing on. It records the workflows it would turn on as `held`, shows each as `held` in the status, and
  sends one alert-channel message that lists them. Later passes turn on only workflows that go off after the first
  pass. A held workflow stays held until it is in `off` (then it is left off), it comes on by other means (then it is
  kept on from then on), or the owner runs `schedule-kick keep-on --accept OWNER/REPO`. That command clears the held
  list, so the next pass turns the held workflows on. `--accept` before any first pass does nothing and exits 1.
  A workflow a named entry kept on (it has a re-enable counter in `keep-on.json` from before the move to `every`) is
  not held: the first pass turns it on as usual.
  Before switching an entry to `every`, list each workflow that is off today on purpose (`gh workflow list --all -R
  OWNER/REPO`), including the ones whose file is gone but that GitHub still lists. Then read the held list of the
  first pass, put what is meant to be off in `off`, and `--accept` the rest.
- **At most `maxPerPass` a pass** (an `every` entry's key, 1 to 20, default 3). A pass that would turn on more turns
  on the first `maxPerPass` of them in name order: the entry is an error (exit 1), the rest show as `held`, and one
  alert says which came on, which could not be turned on and which wait. That alert goes out at most once an hour for
  the entry, also when more are switched off in between (each re-enable still has its own message). The rest wait 10
  minutes from the pass that found them, the time to put one in `off`; then they go on by themselves, `maxPerPass` a
  pass, so a real mass switch-off recovers without a person. A workflow that could not be turned on is an error and is
  tried again after the others, so it never keeps them off. A long held list after `--accept` goes the same way;
  `--accept` says so.
- **Alerts never hold up the enables.** A pass sends its alert-channel messages (errors, the held list,
  re-enables) only after every entry's enables are done and written. Each target tries a message at most once an
  hour, sent or not, so a machine without an alert channel logs one line an hour, not one a pass. A pass stops
  sending at its first failed send; the rest wait for the next pass. An alert command that hangs until systemd stops
  the pass has its try written first, so it too waits an hour.
- **Warnings.** A stale or case-only `off` name, and the held workflows, are in the status's `warnings` (`ok` stays
  true). `schedule-kick status --keep-on` prints them, and so does `schedule-kick check` (from the last pass's
  status file; check itself makes no call).
- **The daily report.** The [gardener](../gardener/README.md#checks)'s `workflows-off` check with `keepOnStatus`
  reads this status file once a day: a keeper that stopped (an old, future-dated or missing status), a pass that
  failed as a whole (with its error), each entry's errors, pauses
  and warnings, a repository with no entry, and the workflows off on purpose (with their reason) all go to the
  project's report issue.
- **State.** Runs again: the held list and the `pending` marks are in `keep-on.json`, so nothing is announced twice.
  Stops half-way: the `pending` mark was written before the enable, so the next pass tells the owner. A held
  list that was not written yet means the next pass is a first pass again and only reports. Old, broken or missing
  state: read as empty, so the next pass is a first pass. It turns nothing on and lists what is off, the safe side
  of a lost held list. A mass switch-off keeps when each workflow began to wait (`capWait`, written before the
  first enable), each last failed try (`failedAt`) and the hour of the cap alert (`capAlertedAt`) there too, so a rerun
  or a stop half-way goes on from there. State without a usable `capWait` starts the 10 minutes at the next pass.

### Keep-on as its own user

Run by a user's own timer, keep-on's token is in a file of that user, and so in reach of everything that runs as that
user, agents too. `--system-keep-on` (an install option) runs keep-on as the system user `schedule-kick` from a system
timer instead, with a config and token files only root can read. The unit starts as root in a sandbox, reads the config
and the tokens, becomes `schedule-kick` for good (`--run-as`), and only then makes a call, writes a file or sends an
alert. It is a guard against mistakes and against agents without root; whoever can become root can read the token.

1. Write the config (the same format as above, with `keepOn` only) and the token, as root. The token file is any path,
   named in the config; it must be root's with mode 600, and the config root's and not writable by others:

   ```
   install -d -m 755 /etc/schedule-kick
   install -m 644 /dev/stdin /etc/schedule-kick/keep-on.json <<'EOF'
   {
     "version": 1,
     "auth": { "tokenFile": "/etc/schedule-kick/keep-on.token" },
     "keepOn": [{ "repo": "OWNER/REPO", "every": true, "off": {}, "actionsSwitch": true }]
   }
   EOF
   ( umask 077; IFS= read -rsp 'token: ' t && printf '%s\n' "$t" > /etc/schedule-kick/keep-on.token )
   ```

2. Install with `--system-keep-on` (see [Install](#install)). It refuses without the config, makes the user, writes
   `schedule-kick-keep-on.service` and `.timer` to `/etc/systemd/system/` and starts the timer. A later run without the
   option keeps the choice; `--no-system-keep-on` stops the timer and removes both. The user and its state in
   `/var/lib/schedule-kick/` stay.
3. The alert command runs as `schedule-kick`: the file it reads its secret from must be readable by that user (owned by
   root, mode 640, with a group `schedule-kick` is in), and the sandbox lets it write only to `/tmp` and
   `/var/lib/schedule-kick`. This prints what that user cannot run or read, and sends nothing:

   ```
   schedule-kick check --config /etc/schedule-kick/keep-on.json --state-dir /var/lib/schedule-kick --run-as schedule-kick
   ```

4. Only then stop the user's own keep-on (`systemctl --user disable --now schedule-kick-keep-on.timer`, and take
   `keepOn` out of that user's config). Both at once do no harm: the second finds everything on.

The state starts empty, so the first pass of an `every` entry only reports what is off; `keep-on --accept OWNER/REPO`
takes the three options of the command above. Look: `journalctl -u schedule-kick-keep-on` and `schedule-kick status
--keep-on --state-dir /var/lib/schedule-kick`. Every user can read the status file (no secret is in it): give its path,
`/var/lib/schedule-kick/keep-on-status.json`, to the gardener's `keepOnStatus`. The gardener's hints name the user
timer; leave `--user` out of them. `uninstall` removes `/etc/schedule-kick/` whole, a token in it too: revoke the token
at GitHub.

## Late schedule runs

GitHub's `schedule` run for a slot the tool already started still comes, often hours late, and nothing on the host
can stop it. A `concurrency` group does not help: it only queues or cancels runs that overlap. So a workflow kicked
by this tool runs twice per slot **unless** its first job is `schedule-kick late-check`:

- on the first attempt of a `schedule` run of the kicked line (`SCHEDULE_KICK_CRON`, the entry's `cron`; the
  run's line is `github.event.schedule`) it takes that line and the run's own created time, which gives the slot
  the run belongs to. If a `workflow_dispatch` run of the same workflow on the same branch was created at or after
  that slot, the slot already ran: it writes `skip=true` to the job's outputs;
- on any other event, a re-run, a run of another `schedule` line, or with no such dispatch, `skip=false`;
- when it cannot tell (no token, no `SCHEDULE_KICK_CRON`, an API error, a cron line it does not read),
  `skip=false` with a warning: the run goes ahead, as it would without the check.

Paste this into the listed workflow (placeholders in CAPITALS: the fork and a release commit, as for Install; pin
`actions/checkout` the way the repository pins its actions, `KICKED_CRON` the entry's `cron`). Give each job that
needs no other job `needs: late` and the `if:` of `work` below. Give a job that needs other jobs, like `more`,
`!cancelled()` and `needs.JOB.result == 'success'` for each job it needs: without `!cancelled()` GitHub skips it
whenever `late` was skipped (every event but `schedule`), and without the results it would run after a job it
needs failed. A job's own condition goes inside, `&& (OWN) }}`.

```yaml
jobs:
  late:
    # GitHub's late schedule run for a slot schedule-kick already started ends here (fork-kit/schedule-kick)
    if: github.event_name == 'schedule'
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      actions: read
    outputs:
      skip: ${{ steps.check.outputs.skip }}
    steps:
      - uses: actions/checkout@CHECKOUT_SHA
        with:
          repository: FORK_OWNER/FORK
          ref: RELEASE_SHA
          path: schedule-kick
          sparse-checkout: fork-kit/schedule-kick
          persist-credentials: false
      - id: check
        run: python3 -I -B schedule-kick/fork-kit/schedule-kick/bin/schedule-kick late-check
        env:
          SCHEDULE_KICK_TOKEN: ${{ github.token }}
          SCHEDULE_KICK_CRON: "KICKED_CRON"

  work:
    needs: late
    if: ${{ !cancelled() && needs.late.outputs.skip != 'true' }}
    runs-on: ubuntu-latest
    steps:
      - run: echo "the workflow's own steps"

  more:
    needs: work
    if: ${{ !cancelled() && needs.work.result == 'success' }}
    runs-on: ubuntu-latest
    steps:
      - run: echo "a job after work"
```

`!cancelled()` lets `work` run when `late` is skipped (every event but `schedule`) or fails; `work` needs only
`late`, so no failure gate is lost. One window stays: a late run whose check runs while a tick is between its
runs-list call and its dispatch sees no dispatch yet, so that slot runs twice; nothing guards it (a `concurrency`
group only keeps the two runs from overlapping). If the workflow has a `concurrency` group, use
`cancel-in-progress: false`: with `true`, a late run that comes while the dispatched run is still going cancels
it, then finds that dispatch and skips itself, so the slot does no work. A re-run always runs.

## Install

As root, from a commit on the fork's protected `ci-release` branch (the shared
[bootstrap](../common/bootstrap.sh) refuses anything else). Placeholders in CAPITALS.

```
curl -fsSL https://raw.githubusercontent.com/FORK_OWNER/FORK/RELEASE_SHA/fork-kit/common/bootstrap.sh -o /root/fork-kit-bootstrap.sh
sh /root/fork-kit-bootstrap.sh --kit schedule-kick --repo FORK_OWNER/FORK --sha RELEASE_SHA --timer
```

Then, as the user that runs it (a user with no person's login is best; with `ghAs`, one of the gh-apps kit's
agent users):

```
mkdir -p ~/.config/schedule-kick && $EDITOR ~/.config/schedule-kick/config.json
schedule-kick check
systemctl --user daemon-reload && systemctl --user enable --now schedule-kick.timer
loginctl enable-linger "$USER"     # as root, if the user is not always logged in: user timers need it
```

`--system-keep-on` after `--timer`, or in its place, is [Keep-on as its own user](#keep-on-as-its-own-user).

Files: `/usr/local/libexec/schedule-kick/versions/<sha>/` (code, with `MANIFEST.sha256`), the link `current`,
`/usr/local/bin/schedule-kick`, `/usr/local/sbin/schedule-kick-install`, `/etc/schedule-kick/config.json` (only
whether the timers are on) and `installed.tsv`, and with `--timer` the user units `schedule-kick.service`,
`schedule-kick.timer`, `schedule-kick-keep-on.service` and `schedule-kick-keep-on.timer` in `/etc/systemd/user/`
(a user with `keepOn` also runs `systemctl --user enable --now schedule-kick-keep-on.timer`). `schedule-kick-install self-check` reports drift. Upgrade: the
bootstrap with the new sha. Remove: each user runs `systemctl --user disable --now schedule-kick.timer schedule-kick-keep-on.timer`, then
`schedule-kick-install uninstall` as root. Users' own config and state folders stay (delete them by hand).

The service runs with `UMask=0077` and no other sandboxing: `gh-as` gets the App token through `sudo`, which
`NoNewPrivileges=` blocks, and in a user unit `PrivateTmp=`, `ProtectSystem=` and the like turn on
`PrivateUsers=`, where `sudo` cannot become root either. A user with `tokenFile` auth (no `sudo`) can add them in
a drop-in: `systemctl --user edit schedule-kick.service`, then `NoNewPrivileges=yes`, `PrivateTmp=yes`,
`ProtectSystem=strict`, `StateDirectory=schedule-kick` and `StateDirectoryMode=0700` (systemd makes the state
folder if it is missing, so the drop-in works before the first tick). These need unprivileged user namespaces,
which some distributions restrict: check `systemctl --user status schedule-kick.service` after adding them.

## Tests

`tests/*.test.py` (`late.test.py` for the late check, `heads.test.py` and `keepon.test.py` for those parts), run with
`python3 -I -B fork-kit/schedule-kick/tests/NAME.test.py` from the repository root: a fake GitHub (in the process,
a local HTTP server and a fake `gh-as`), a fixed clock and a temporary folder. No root, no systemd, no network. `RedCheck` in each file breaks every rule in a copy of the code and shows its test
then fails.
