# `server.reviewRules`

Default: `{"preset":"off"}`, which leaves the machine as upstream's. Decided in [#2955](https://github.com/scuttletoby/t3code/issues/2955).

Set up GitHub before turning reviews on. Signing in alone leaves them off. An older saved
review block without a preset still selects the recommended preset.

How this machine runs a review lens on a pull request: which provider driver, model and effort run
it, and the state question every review asks. The repository config sets the lenses, critical paths
and rounds for a review. Projects that require review before merge enforce these rules in CI.
This setting controls how the machine runs those lenses. While it is on, the T3 tool `lens_start` (below) reads it.
While it is off, T3 hides the tool from the tool list and `tool_search` and refuses calls to it.

`preset` is `off` (nothing is listed, changed or checked) or `recommended`, which fills in the
fork's defaults: Claude (`claudeAgent`) with `claude-opus-5-5` at `high` effort, the `approach` lens
on `claude-fable-5-2` at `high`, the state question "What happens when this runs again, stops
half-way, or meets existing, old or empty state?", small findings fixed in the pull request or
dropped (`minors: "same-round"`, the review kit's default), the config at `.github/pr-queue.json`
and reports of at most 60000 characters, with no second reviewer. A field written out wins over the
preset's (`lensRunners` per lens, `weightRunners` and `secondReviewers` per weight); a field written
out while `preset` is `off` does nothing. A fork update may change the preset's values; write the
fields out to keep them fixed. Efforts an agent may not use are the model policy's, not this
setting's.

Fields: `runner` and each `lensRunners`, `weightRunners` and `secondReviewers` entry are `{driver,
model, effort, effortOption?}` (a driver kind, not a provider instance; `effortOption` names the
reasoning option id sent to `delegate_task`, such as `thought_level`, defaulting to `effort`), and a lens name is not a built-in object
key such as `constructor`; `weightRunners` names only `critical`, `normal` or `light` (the weight
the repo's config gives a change: its heaviest path rule), as the review kit's `weight_runners`. A
lens runs on its own `lensRunners` entry, else (the approach lens) the `approach` entry, else its
change's `weightRunners` entry, else `runner`; the preset sets no weight runner, so without the
field every lens keeps `runner`. To give every lens of a critical change its own runner, write
`weightRunners: {"critical": {…}}`. `secondReviewers` (also by weight) adds a second reviewer, for example from another model
family: with `secondReviewers: {"critical": {"driver": "codex", …}}`, `lens_start` also starts the
lens `second-review` (the config's prompt of that name, else a built-in one) on that runner, with
the other lenses of a critical change, and alone when they already read the head. The gate does not
require it, but once it has posted, the gate reads it as any other lens: it must read each new head,
and in enforce its open blocker or major holds the head, so `lens_start` starts it again on a new
head even after its weight's entry is gone (then on the lens's usual runner). The model policy
checks its runner as any lens's. T3 requires it where the gate does not: while a change's weight
names a second reviewer, `lens_arm` arms the head only once `second-review` posted a report of that
head with no blocker and no major, so a second reviewer still running, crashed or refused (no
runner) holds it, and T3's own override (`why`) does not stand in for it; only a person's override
of the head newer than its newest comment decides without it. When its provider cannot run it
(`delegate_task` refuses it as `provider_unavailable`, for example signed out, or as
`usage_pacing_hold`, out of usage), the second reviewer waits: `lens_start` starts the other lenses,
lists it under `waiting` (with why), never starts it on another model or runner, and gives the line
to tell the owner (`owner`). The line is in every answer with a wait, as an answer can be lost; a
repeat for the same pull request head, runner and reason asks the caller not to tell the owner
twice (held in memory, newest 500, so a wait counts as new again after a restart). The after-CI
wake always carries the line, as only its delivered run reaches the thread. The head stays held; call `lens_start` again once that provider is signed in
or has usage. An after-CI start says the same in its wake. A weight without an entry starts no
second reviewer. An unknown weight or a bad entry is refused on save and reads as off in the file,
never as `runner`; `stateQuestion` is 20 to 600 characters; `minors` is `same-round` (the review
kit's default and rule, written once in `MINORS` in `fork-kit/review/lib/review_kit.py`), `issue` or
`free`; `configPath` is relative to the repository, without `..`; `reportMaxChars` is a whole number
from 1000 to 65000. The repository the lens tools act on is not a review rule: a project without a
GitHub remote names it in its own `projectOverride.reviewRulesRepo`, and there is no server-wide one.

Only the person can change it; agents cannot. A save must name `preset` (it replaces the stored
value whole) and is refused for a bad field or an unknown key. A hand-edited value that is not
valid (an unknown preset or key from a newer build, a bad runner) reads as off, never half on, with
a warning in the server log; it is kept as written, and saves of other settings write it back
unchanged until the person saves this setting.

In the app: Settings, Fork, Review rules shows whether the rules are on and the values a lens
would run with (each marked as the preset's or set by hand), with "Use recommended review rules"
and "Turn off" buttons; it asks first before a button drops hand-set fields or an unreadable value.

```json
{
  "reviewRules": { "preset": "recommended" }
}
```

**`lens_start {pr, head?, afterCi?}`** (T3 tool, in the `orchestration` group of MCP profiles)
starts the review lenses a pull request's head still needs. It reads the config at the base
(`configPath`), the optional `.github/review-kit.json` at the base (when present, validated against
the shared `review-kit.vectors.json` rules; a malformed file refuses rather than using wrong
runners), the changed paths and the lens comments, plans with the shared review rules
(`apps/server/src/fork/reviewRules/lensStart.ts`) and starts one read-only child per lens through
`delegate_task` (role `review`), so the agent slot gate, usage pacing and the model policy apply.
When `.github/review-kit.json` configures an ordered list of runners in `weight_runners` for the
change's weight, lenses are assigned across that list in rule order before skipping already-read
lenses (so partial re-runs never shift a lens's slot); if a runner with a `fallback` is refused for
`usage_pacing_hold` (out of usage) or `provider_unavailable` (signed out or broken login),
`lens_start` immediately starts that lens on its `fallback` runner under the same request id and
records a note naming the fallback (policy refusals like `model_unavailable` never fall back).
The file's `lens_runners` entry beats this setting's `lensRunners`, and its explicit
`weight_runners.<weight>` beats `weightRunners` and `runner` for lenses this setting gives no lens
runner; the file's top-level `runner` is never used, so this setting's `runner` stays the default. A
file runner below the effort this setting gives a lens is used and said in a `lens_start` note
(fork-kit/review/REVIEW.md has the full order).
The server writes each prompt: the read-only frame, the lens prompt file from the base, the state
question word for word with "answer it in a line starting `state:`", the `blocker:` / `major:` /
`minor:` lines and, from round 2, "check each earlier finding first, then the changes since". The
id of a child is `lens/<repo>#<pr>/<head>/<lens>`; a repeat returns the running child, a lens whose
newest comment read this head starts nothing, and a child that ended without a read starts again as
the next attempt (at most 3 per head). The children started are kept in
`<stateDir>/lens-children.json` (an unreadable file reads as none). It refuses: review rules off, a
round above the config's `rounds.max`, a runner the model policy refuses, a checkout of the pull
request's branch with uncommitted or unpushed commits, a head that moved, and anything it cannot
read (it starts nothing rather than too few). In `enforce` mode the config's path rules name the
lenses; T3 does not read a gate caller's `required-lenses` input, so outside `enforce` it refuses.

With `afterCi: true` the call returns at once: it registers a wait (`server.waitFor` must be on) on
the config's `required_checks` other than its `head_check`, at that head. When they pass, the wake
is sent to the thread and the server then starts the lenses in the run that wake starts (a
delegated child needs its parent's run); a new head (`moved`) or the deadline starts nothing
and the wake says why. Red checks start nothing either, unless every red is a known flake
(`.github/fork-known-flakes.json` at the base: the test is listed, its issue is open and the pull
request does not change it): the lenses then start, and a second message names the tests read past.
That message also comes when lenses run already, when the start was refused, or when the red could
not be judged (a failed GitHub read, a refused list). Each check counts by its newest run at the
head. Merging still needs green. A config whose only required check is its `head_check` has no CI to
wait for, so the lenses start at once. A problem starting them comes as a second message. The action
is part of the stored wait, so a restart before its delivery was written runs it again; the start is
idempotent. It runs at most 90 s per delivery (the delivery is tried again after that), so a slow
GitHub or thread does not stall other waits. Like the gate, lens_start skips a review or inline
comment that is not submitted yet, and dates an inline comment by when it was published.

**`lens_report {pr, body}`** (T3 tool, in the same group, hidden and refused while review rules are
off) is how a lens child posts its report. Only a thread lens_start started as a child (its newest
record in `lens-children.json`) may call it, and only for a pull request that child reads. T3
writes the first line, `lens: <lens> · reviewer: <model> · read at: <head>`, from that record and
the model the child runs on, so a child never types a lens name or a sha. T3 posts the report as a
new comment only while the pull request is open and still at that head, and only if the gate would
read it as one valid read with a findings section; otherwise it refuses and says why. The report
may not hold its own `lens:` or `read at` line, and it must fit `reportMaxChars` with T3's line.
The same shared vectors (`written` in `review.vectors.json`) test this writer and the gate. A repeat
finds the earlier comment and posts nothing new, including after a post whose answer was lost (the
tool then says `failed`: call it again). One report posts at a time, so two calls at once post
once. Nothing is stored.

After a report, the round's next step (a fix to the writer, or a word to the orchestrator) is kept
in `<stateDir>/review-round-sends.json` until it went (newest 500, and every one still to send). A
send waiting for a slot tries it every 5 s and reads the head from GitHub once a minute. Run one
server per state folder: this file and `lens-children.json` are each written by one process, so two
servers on one folder would lose each other's records (each write is atomic, so a file is never
torn, and the message ids keep a receiver from hearing one message twice).

When the step is to arm (every lens read the head, nothing open, CI green or not named), T3 runs
`lens_arm` for that head itself, as the orchestrator, under the tool's own rules: the orchestrator's
thread must be in full access and default mode, and not started through a link below full access.
When it arms, the orchestrator is told nothing (the record says `armed`). Otherwise the orchestrator
gets one message with why (lens_arm's answer, or which rule kept T3 from running it) and decides.
A restart during the arm leaves the step to send, and the orchestrator is then told to call
`lens_arm` itself.

**`lens_arm {pr, head?, why?}`** (T3 tool, in the same group, hidden and refused while review rules
are off) turns on auto-merge for a pull request only if the gate would pass its head. It reads what
lens_start reads (the pull request, its draft flag, the config at the base, the changed paths) and
the login gh posts as (`gh api user`), and plans with `lensArm.ts`: every required lens reads the
head, and no round, finding, approach lens or `nit-only` hold is open. With `why`, for a nit-only
fix no lens read yet, T3 first posts the override `<override.prefix> <head>: <why>` as an issue
comment, reads the posts back and plans again; T3's own override covers reads but never clears a
finding. Only that second plan arms: `gh pr merge <pr> --auto --<merge_method> --match-head-commit
<head>`. A later push leaves auto-merge on (GitHub keeps it after a push by anyone with write
access), so lens_arm refuses (`gate`) unless the base's rules require the config's `head_check` in a
way that binds T3's login (an admin): a ruleset whose `current_user_can_bypass` is `never`, or
classic protection that includes administrators. That required check holds a later head until its
lenses read it. lens_arm asks for no full CI run itself: every push runs the full run (#1858), and the
auto-merge is held until GitHub's required checks pass. Once the ruleset requires `fork-full-result`
(only a full run posts it), a head whose newest run is a cheap-tier run from before that is held
too; with `fork-ci-result` alone, such an old cheap-tier green would do. Whenever a plan
refuses a head (also a later call's, after a restart), or T3 cannot
confirm the override it just posted (the read back fails or does not list it yet), T3 hides its own
override for that head (Outdated) and says so; a hide that fails answers `failed` with a "hide it"
step, and the next call that refuses the head tries again. A repeat finds T3's override and posts
none again. Each post is kept in `<stateDir>/lens-arm-overrides.json` (newest 500), so a repeat
before GitHub lists the post, or after a person edited its first words, posts nothing (`notCounted`,
hidden), and an override a person deleted is respected (`withdrawn`). A record file that cannot be
read refuses (`record`) until a person moves it aside. An override the gate
does not count (T3's login lacks `override.author_association`, or a lens posted after it) is
refused as `notCounted`. T3 never posts as a login in `override_authors` or `bot_logins`
(`poster`): its override would count as a person's decision or not at all. The fork's own
`override_authors` is empty until agents post under their own GitHub App identity (issue
#916). Only a top-level thread in full access and default mode may call it, not a delegated, sub-agent or workflow thread nor a
linked environment's work. In shadow mode lens_arm refuses, since T3 does not read the gate
caller's `required-lenses` input. It posts one at a time with lens_report.

Once armed, lens_arm re-runs the config's `head_check` where it is red on that head: a run that
read the posts before T3's override or the last lens stays red until it runs again, and a comment
does not run a head check that is a job of the project's own CI. It reads every run of that check
on the head (`GET commits/<head>/check-runs`). When one of them is a red Actions job, it reads the
head's workflow runs in one list (`GET actions/runs?head_sha=<head>`), and the latest jobs
(`jobs?filter=latest`) of only each workflow's newest run that has a red run of the check and has
ended (one still going is not read: GitHub re-runs none of its jobs until it ends). Only the newest
workflow run of each workflow counts, and in it the jobs of its latest attempt, each by its own job
id: a head that two workflows check gets both re-run, but an older run of one workflow is never
re-run (it would judge an old base and config again), even when it is red and the newer one passed,
or when the newer one has no job yet (queued, or waiting in a concurrency group). A newer run that
ended with no run of the check (cancelled while queued, a startup failure) never judges the head,
so it does not count and the older red run is re-run. The list is one page of 100: a head with
more than 100 workflow runs (every workflow's count) re-runs nothing, with a note that says so. A run
still reading the posts is waited for (10 s apart) and re-run if it ends red; one still running
after that is named in the answer ("call lens_arm again"). Each red one that is a GitHub Actions
job is re-run (`POST actions/jobs/<id>/rerun`), only after the pull request's head is read again
(`GET pulls/<n>`, once, before the first POST) and is still the armed one, and the head's workflow
runs are listed again right before each POST: a red run whose workflow got a newer run meanwhile is
named and left (a re-run would judge the old base, and with `cancel-in-progress` would cancel the
newer run); a newer run that is listed only then counts even when it has ended, since T3 has not
read its check runs (the next call does). A red run whose workflow run is on another attempt than in
the first list (a re-run by hand, or another call) is left too: its latest jobs were read for the
old attempt. A workflow run whose latest jobs hold none of the check runs T3 read (a new attempt
started and ended after the check runs were read) is left the same way, not its older red job. The
note for a newer run says whether it still runs ("once it ends"), started and ended while T3 planned
("call lens_arm again now"), or had ended with no run of the check and runs again now. GitHub re-runs
no job while its workflow run still runs other jobs: such a run is named with "call lens_arm again
after workflow run <id> ends". A red run another App made (the gate App) is named and left: the
gate judges the head again on a comment, review or dispatch. A run queued again by an earlier call
is not re-run twice, and nothing here changes the armed answer: a read or re-run that fails is a
note in it, next to the runs re-run before it. When the latest jobs of one workflow run cannot be
read, only that workflow run's red runs are left, with a note naming it. Only the arm itself holds
the lock it shares with lens_report; the re-run step after it holds none. The step starts no wait
or gh call once the call is 35 s old, the first read included, and each of its gh calls is one call
with a 15 s timeout, so the step ends within 50 s of the call's start; an arm that itself takes
longer (a slow GitHub, or a wait behind lens_report) leaves the step nothing to start, and the call
answers then. Either way the answer has a "call lens_arm again" note for what it left. Not yet:
waiting for the other checks (GitHub's auto-merge waits for them).
