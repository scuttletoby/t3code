# head-check

A composite action that answers one question for a pull request: **is its head
the change the review read?** It is the required `head_check` of the merge
queue ([pr-queue](../pr-queue/README.md)), with the queue's own rules.

The queue re-arms auto-merge only for a head that holds exactly the change the
lenses read, but it only touches pull requests that are behind their base. A
plain push to an armed pull request that is already up to date would merge
unread. This check, required by the branch ruleset, fails that head.

## The rules

All of them are the queue's, imported from `../pr-queue`, never copied:

- **The review** (`lens.py`, `Review.reviewed_head` and `Review.lens_reads`):
  the one full 40-hex sha every lens's newest comment read, or a newer
  override comment's sha. Only comments and reviews by the config's
  `lens_author_associations` count, and bots never do. A lens comment edited
  after posting or hidden (minimized), a short sha, and a comment that only
  looks like a lens report read nothing. A review's edited and hidden flags
  come from the queue's own GraphQL query, never from `gh pr view` (which
  prints `includesCreatedEdit: false` for every review without asking GitHub).
  The same query reads the inline review comments (on a line of the diff),
  which `gh pr view` does not list and which count like any other comment. It
  runs for every pull request; if it fails after the retries, the check
  fails. The pr-queue README, section "Lens comments", has the full grammar.
- **One lens name, one read:** each lens name counts once, by its newest
  comment, whoever posted it. If two reviewers post under the same name, the
  newer one wins: the check can pass on a head only the second one read. Two
  independent reviews of one angle need two different names (`correctness`
  and `correctness-2`, say), each in `required-lenses`.
- **Bots:** a login in the config's `bot_logins`, a login ending in `[bot]`,
  or an author of type Bot. `gh` gives only the login, without `[bot]`
  (`coderabbitai`, not `coderabbitai[bot]`), so list every bot that comments
  in `bot_logins`. Bots usually have no lens author association either.
- **The same change** (`same_change`): the head is the commit read, or the
  base merged into it cleanly, byte for byte (`pr_queue.holds`: a queue
  update, up to three in a row), or the read change rebased
  (`pr_queue.rebased`, owner 12-13): the head lands on the base exactly the
  tree that the read's own commits land there, after the commits the base
  already holds (a stacked parent that squash-merged). Exact trees from `git
  merge-tree`, no patch-id. A push after the review, a conflict resolved
  another way or any hunk the read change does not hold is not the same
  change. The check asks `pr_queue.carries`, the queue's own answer, so the
  queue re-arms exactly the heads this check passes.
- **The config** is the queue's own JSON file (`config.py`). It is read from
  the default branch's tip at check time (its sha from GitHub's API, its text
  from git by that sha), never from the pull request's copy, so a pull request
  cannot change whose comments count for its own check. Not from the merge
  commit's base: a re-run of an old merge commit reads today's config, so a
  config change on the default branch (a `review.mode` switch) reaches every
  armed pull request at its next run. The path rules still diff the head
  against its merge base. In checkout mode the job writes the config's blob
  sha as a note (an annotation titled `pr_queue head-check config`, written
  before the config is parsed): the queue re-runs a head check that failed or
  passed under another config than the default branch's, once per head and
  config (pr-queue README, "Config changes").
- **Lenses by changed path** (`review_judge.py`, the pr-queue README, "Review
  rules"): when the default branch's config has a `review` block, the paths the head
  changes against its merge base (`git diff --name-status -M`, renames under
  both paths, no cap) are judged by its rules. In `enforce` the lenses of every
  rule hit (whatever its weight) are required on top of `required-lenses`; in
  `shadow` the summary only adds a row "the path rules would have said: ...".
  A change the
  rules cannot judge (no merge base, a failed diff) refuses, in either mode.
  Without the block, nothing of this runs.
- **Findings and rounds** (`review_judge.judge_rounds`, the pr-queue README,
  "Findings and rounds"): with a `review` block in `enforce`, a lens whose
  newest report has a blocker or major finding (a `blocker:` or `major:` line,
  a `### Blocking` or `### Major` heading with items, a table row ...) fails
  the head until a later round of that lens clears it or a person's override
  newer than the report covers it (`findings: true`); a report with no findings
  section (a blocker label and a major label, `none` allowed) fails too. A person is a login in `override_authors`; none
  listed (the default) means no override clears a finding (issue #78). Another
  lens's clean read of the head clears nothing either: the lens that reported
  the finding reads the fix itself (owner 12-04), and `lens_start` starts it
  there when an agent's override covers its older read. Known gap: today any
  later report of that lens clears its finding, whatever commit it names
  (issue #2028). A round is a read of a different own change (`own_change`: a
  head that only merges the base in is no new round); from round
  `rounds.approach_at` the approach lens is required; `rounds.max` only plans
  how many rounds start and never fails a head by itself (owner 12-13). A
  person's override for the head, newer than every lens comment, lets it
  through on its own. In `shadow` the summary only
  adds a row "they would have said: ...". Comments that cannot be judged fail
  the head, in either mode.

It passes when:

- every lens read the head, or a newer override vouches for it, and every
  required lens (`required-lenses`, and in `enforce` the path rules' and the
  approach lens) is among them, with no open blocker or major (`enforce`
  only);
- the pull request has no lens comments and no lens is required: there is
  nothing to compare (the queue then vouches only for the head it found);
- it is a draft and `pass-drafts` is `true`.

It fails (exit 1), never passes, when anything is unknown: GitHub cannot be
read after three tries, its answer is malformed, the checkout's merge commit
merges another head than the one GitHub reports (a newer push has its own
run), or the read commit is not in the checkout and cannot be fetched (GitHub
no longer has it, or the checkout kept no credentials: see Usage).

It refuses to start (exit 2, before it reads the pull request, every reason at
once; in checkout mode after it read the default branch's tip) on a default
branch tip GitHub does not give after three tries (the config that judges the
head is not known; nothing of the head is judged, so its author has nothing to
fix),
a config error (also a default branch tip without the config, or one that is
not in the checkout and cannot be fetched), a missing pull
request number (not a `pull_request` event), a lens name in `required-lenses`
that names no lens, a `review` block whose path rules cannot judge the head
(above), a git older than 2.43, a checkout that is not GitHub's
two-parent merge commit, a checkout that is shallow, or a checkout holding a
file that changes what git's objects or merges say (`info/grafts`, `shallow`,
alternates, `info/attributes`). A refusal is a red required check too. git
runs with no hooks, no fsmonitor, no replace refs and no attributes (they are
read from the empty tree): neither the pull request's `.gitattributes` nor a
bare repository's `HEAD` or `attr.tree` can turn a conflict into a clean merge.
`--remote` (where a missing read commit is fetched from) needs `--bare`, and
is refused when it is empty, plain `http://` (GitHub would redirect it to
https, and git would hand the token over), a `transport::address` remote
helper, or starts with `-` (git would read it as an option).

It reads only and posts nothing. The one write is a fetch, into the job's own
checkout, of a read commit the head dropped (a rebase or force-push; GitHub
keeps it, and the queue fetches it the same way). So a re-run on the same head
gives the same answer and adds nothing, and a run stopped half-way leaves
nothing behind.

## Usage

Run it in a job of its own, right after the checkout of the merge commit, and
make that job a required check (the config's `head_check`):

```yaml
on:
  pull_request:
    # edited: a retarget to another base branch runs it again (new commits on the base do not)
    types: [opened, synchronize, reopened, ready_for_review, edited]
permissions: {}
jobs:
  review-check:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: read
    steps:
      - uses: actions/checkout@<sha> # the default ref: on pull_request GitHub's merge commit
        with: { fetch-depth: 0 } # the base's history is needed
      - uses: scuttletoby/t3code/fork-ci/actions/head-check@<release sha of ci/vN> # ci/vN
        with:
          config: .github/pr-queue.json
          # required-lenses: | # optional: lenses that must read the head
          #   correctness
          #   security
          # pass-drafts: true # optional: with ready_for_review in the types above
```

The check reads the comments when it runs. After a lens or an override is
posted for the head, run it again (re-run the job, or let a tool the project
uses for its ready command do that); a new push runs it anyway. The `edited`
trigger runs it again when the pull request is retargeted to another base
branch: the answer depends on the base (its config, and which merged-in
commits are the base's). A title or body edit also runs it; it only reads, so
that costs one short job. Nothing runs it when new commits land on the base,
so a pass can be older than the base: two pull requests that each leave a good
config can still merge into one that does not parse. Turn on "Require branches
to be up to date before merging" in the ruleset (the queue needs it anyway):
the second pull request is then behind, and its update is a new head, judged
on the merged config. A re-run of an old job checks out the old merge commit
again; after the base changed, a new event (a push, a reopen, a title edit)
judges the head on the new base.

**Pin it by the release sha, always.** Use the full sha a `ci/vN` release
names (the release sha of ci/vN), never a branch, a tag alone or a local path
(`uses: ./fork-ci/actions/head-check`), not even inside the repository that
holds the action. With a local path a pull request runs its own copy of
`head_check.py` and `lens.py` and can weaken the rules without touching
`.github/`. (This repository runs no head check of its own; its reusable queue
workflow checks out the queue at its own workflow commit and never runs for a
pull request.)

**Drafts:** with `pass-drafts: true` a draft's check is green without a read.
When the draft is marked ready, that old green result still counts for a few
seconds, until the `ready_for_review` run starts. Arm auto-merge (or merge)
only after this check's `ready_for_review` run has finished on that head, or
keep `pass-drafts` false.

**Credentials:** a read commit the head dropped (a rebase or force-push) is
fetched from `origin` with the credentials actions/checkout stored. With
`persist-credentials: false` on a private repository that fetch fails, and so
does the check (it never passes on it).

No step before it may run the pull request's code: that code could change the
checkout the check reads.

**What it does not stop.** A pull request can change the workflow file itself
(a `pull_request` run uses the merge commit's workflows). So this check stops
an unread push, not an author who rewrites the check. On a repository owned
by a user account, anyone who can push a branch can rewrite this job, or add
another passing job with the required check's name. GitHub's "require
workflows to pass" ruleset rule would close that, but it is for organizations
on paid plans only, not for user-owned repositories. Until there is a better
way, a person reads every pull request that changes `.github/workflows/` or
this action's files. The gate below closes that: the same rules, run from the
default branch and posted by an App that only the default branch can use.

### Inputs

| Input             | Default                            | Meaning                                                                                             |
| ----------------- | ---------------------------------- | --------------------------------------------------------------------------------------------------- |
| `config`          | (required)                         | the queue's JSON config, a path in the repository, read from the default branch's tip at check time |
| `required-lenses` | (empty)                            | lens names, one per line, that must be among the reads; matched as lens keys (case, `r2`)           |
| `pass-drafts`     | `false`                            | `true` passes a draft without reading its review; add `ready_for_review` to the workflow's triggers |
| `path`            | `.`                                | where the merge commit is checked out, relative to the workspace (an absolute path is refused)      |
| `pr`              | `github.event.pull_request.number` | the pull request                                                                                    |
| `repo`            | `github.repository`                | owner/name                                                                                          |
| `token`           | `github.token`                     | reads the pull request's comments and reviews (`pull-requests: read`)                               |
| `time-limit`      | `0`                                | seconds the job gives the check (its `timeout-minutes` less a margin); `0` is no limit, see below   |

`time-limit` bounds the slow parts, the fetch of a read commit that is not
in the checkout and the search for a rebased change: past it the check fails
with a reason that says so (run it again), instead of the job being killed
with no reason. Without it a fetch may take up to 15 minutes. Set it when the
job has a `timeout-minutes` cap, for example `540` for an 11-minute job.

`required-lenses` takes one lens name per line; blanks around a name and
empty lines are skipped. Never separate names with commas: a lens name may
hold one (`data-integrity (DI-1, DI-2)` is one name). A required lens is
matched by its lens key: the whole name, case and blanks normalised, minus a
trailing round marker (`Correctness r2` is `correctness`, `correctness (DI-1)`
is not). When a required name matches no counted lens comment, the check
fails and its reason, in the log and the summary, lists the lens names it
found, so a typo shows. Which lenses a pull request needs is the
project's to decide; a workflow can compute the list in an earlier step (from
labels or changed paths, say) and pass it in.

### Outputs

| Output   | Value                                                  |
| -------- | ------------------------------------------------------ |
| `result` | `pass` or `fail`; empty when the step refused to start |

The log and the job summary list each lens with `ok` or `fail` and a short
reason (the sha it read, an override, edited, hidden, a short sha, required
but missing). A comment that looks like a lens report but carries no lens
marker (the pr-queue README, "Lens comments") is no lens report. If it holds no
open finding it gets a row `not a lens report (<where>)`, `WARN` (`warn` in the
summary: it passes, but is not green), with the reason, and never fails the
check on its own. If it holds an open finding (a `blocker:` or `major:` line
that is not `none`, NOT SAFE on its first two lines or a `verdict:` line, or
`not safe to merge` on any line outside a fenced code block, also when hard-wrapped over the lines of one
paragraph) it blocks, as a `fail` row, whether or not a
lens is required and whatever another read of that lens says. An override that
is no person's clears none of its findings. A required lens
such a comment was meant to be still fails as missing. In both cases the
failure reason starts with the fix: how many comments look like a lens report
without the marker, and to post a NEW comment whose first line is
`lens: <name> · reviewer: <who> · read at: <sha>` (editing the marker in does
not count), and, for one that holds an open finding, to delete the old one or
edit it to start with `not a lens` and a colon. It also stops holding once it is
edited so it holds no open finding. The rest of the reason names a
held comment only by where it is; its row says why. The hint to check the names
in `required-lenses` appears only when no such comment exists. The gate's check
run on the pull request (`head_gate.py`) shows the same `warn` row.

| Exit | Meaning                                                                          |
| ---- | -------------------------------------------------------------------------------- |
| 0    | Pass.                                                                            |
| 1    | Fail, also when GitHub or the checkout cannot say.                               |
| 2    | Refused to start (config, arguments, git or checkout); read nothing from GitHub. |

## The gate

The same check as a gate no pull request can rewrite: the reusable workflow
[`.github/workflows/fork-head-gate.yml`](../../../.github/workflows/fork-head-gate.yml)
(script `head_gate.py`). Use it instead of the action when the check must be
trusted, not only helpful ([issue 34](https://github.com/scuttletoby/t3code/issues/34)).

How it works:

- A caller on the default branch ([`gate-caller.example.yml`](gate-caller.example.yml))
  runs on `pull_request_target`, `issue_comment`, `workflow_dispatch` and
  `workflow_run` of the review trigger (see "Run again after a review").
  For a pull request into the default branch GitHub takes that file from the
  default branch, so a pull request that edits it changes nothing for its own
  run. The caller passes `secrets: inherit` (see "What it does not stop").
- The gate's code comes from the workflow's own pinned release commit, never
  from the caller's tree. Nothing of the pull request is checked out: the
  head and the base tip are read from the API and fetched by sha into a new
  bare repository, and `head_check.decide` (the same rule code as the action,
  in bare mode) judges them. The config is read from the base tip (the
  default branch's tip the gate read from the API). Before it
  makes that repository the gate checks its git (2.43 or newer) and its
  remote (https, a path or a remote name): either problem fails the head's
  check run ("not judged: ..."), with no repository made and nothing fetched.
  The repository is made as the queue makes its cache (SHA-1 objects and files
  refs, whatever git's defaults): a git that makes another format fails the
  head too, never judged in a repository its config misnames.
- **A check run belongs to a commit, not to a pull request.** The newest check
  run of the name on a head counts for every pull request with that head. So
  the gate judges a head, never one pull request alone:
  - Only open, ready pull requests into the default branch are judged. A head
    that only drafts, closed pull requests or pull requests into another
    branch have gets a failure when a run reaches it (there is no "pass
    drafts" in the gate; a close or a base change starts no such run, see
    "Old state"). Ready, reopen and a retarget to the default branch each
    start a run that judges the head again.
  - Every open, ready pull request into the default branch with the head is
    judged in the same run, and the head passes only when all of them pass:
    the strictest verdict wins.
  - Runs on one head wait for each other (concurrency per head and check
    name, so two gates in one repository never cancel each other's runs), and
    each reads every such pull request again when it starts. So the newest
    check run on a head always comes from the newest complete read.
- Every GitHub read tries again on a 5xx or a rate limit (3 tries, 3 and 10
  seconds apart). When the pull request read still fails, the head comes from
  the event (`pull_request_target`) or from git (`refs/pull/N/head`, not under
  the REST API's rate limit).
- The guard job (no Environment) checks that the App key can only be the
  Environment's: no repository or organisation secret of its name, the
  Environment exists, and its deployment branches are exactly one rule, the
  default branch. The gate job checks the Environment again right before the
  token is made. When a check fails, or GitHub does not answer, the gate posts
  only failures: a failure never passes, whoever could reach the key. When the
  Environment does not exist, or the guard job cannot see that it exists, the
  guard job fails and the gate job never starts (a job that named a missing
  Environment would make GitHub create it, open to every branch).
- The gate posts a failure instead of judging when:
  - the guard did not pass (above).
  - the run is a re-run (attempt 2 or later). A re-run runs the caller and
    gate release of its first attempt, and a re-run of the gate job alone
    skips the guard job. Dispatch the gate with the pull request number
    instead.
  - the caller is not the default branch's current one: the caller file
    changed since the event, or it no longer pins this gate release. A run
    can wait a long time for an earlier run on the same head. A repository
    that calls its own `fork-head-gate.yml` (a local gate) counts while the
    gate's own files (that workflow, `fork-ci/actions/head-check` and
    `fork-ci/actions/pr-queue`) are the same on the default branch tip; any
    other merge changes nothing it runs.
  - the required lenses name no lens. With none, a head with no lens comment
    would pass, so the input is required.
  - no open, ready pull request into the default branch has the head now.
  - GitHub did not answer a read it needs, after the tries.
- Only three steps touch the key. One makes a token of the gate App (checks
  write, this repository). **start** posts an in-progress check run on the
  head _before_ anything is judged; an in-progress check never passes. Then
  **finish** (it runs always, also after a failed or cancelled step) completes
  that check run with the verdict, or with a failure when there is none. The
  ruleset requires the check from that App alone, so a job of a pull
  request's own workflow with the same name does not count. finish also sets
  the check run's `external_id` to the blob sha of the config the verdict was
  judged under (the base tip's; forty `0`s for a tip without one; none when
  nothing was judged): the queue dispatches the gate's caller once per head and
  config when that is not the default branch's config any more, red or green
  (config `head_check_dispatch`; pr-queue README, "Config changes").
- A dispatch without a pull request number judges the head of every open
  pull request (the backfill, each head once, at most 256; more is refused).
  Heads no open, ready pull request into the default branch has get a failure.

Setup (the repository owner's steps; nothing here creates them):

1. Create a GitHub App with one permission, Checks: read and write, and no
   webhook. Make a private key.
2. Install it on the repository only.
3. Create an Environment (default name `head-gate`) whose deployment branches
   are one rule: the default branch. Add the variable `HEAD_GATE_APP_ID` and
   the secret `HEAD_GATE_APP_KEY`. Keep no repository or organisation secret of
   that name: the guard refuses one.
4. Copy the example caller to `.github/workflows/` on the default branch, fill
   in the check name, config path and required lenses (at least one, unless the
   config's `review` block is in `enforce`: then the path rules name them and
   the input may be empty), and pin the release. Copy
   [`review-trigger.example.yml`](review-trigger.example.yml) next to it,
   unchanged (the caller names it by its `name`). In a public repository,
   GitHub blocks `pull_request_target` (from 2026-12-02) unless a repository
   Actions policy allows that event for exactly the caller's file (Settings →
   Actions → Policies, rule "Restrict events", or
   `POST /repos/{owner}/{repo}/actions/policies`). A renamed caller is then
   blocked again, and a blocked run is only a failed run that nothing
   requires; this fork lists its allowed files in
   `.github/fork-actions-policies.json` and fails its required check when
   `fork-checks.yml` did not run and pass (`fork-checks-ran.py`, issues 401
   and 430).
5. Dispatch it once without a number (the backfill), so open pull requests get
   the check under its name.
6. Bind the required check to the App: in a ruleset, the required status
   check's `integration_id` is the App's id; in classic branch protection, its
   `app_id`. The gate warns (never fails) when the base branch does not bind it.
7. Set the queue config's `head_check_app` to the App's id
   ([pr-queue](../pr-queue/README.md)), so the queue counts only that App's
   check runs. Release the code first, then bump the pins, then add the key:
   an older queue refuses a key it does not know.
8. The live check, once, after the review trigger is in: post a review on one
   open pull request and check that the gate ran for it. The caller's run on
   `workflow_run` logs `review run: #N has the head …`, and the check run on
   that head is new. The GitHub fields the lookup uses (the review run's head
   branch, head repository and head sha, and the list filter
   `head=owner:branch`) are tested only against fakes. If the run warns "the
   review trigger's run does not name a head" (a pin at `ci/v20` or before logs
   it as a plain line), or logs "no open pull request has the head" for a
   review on an open pull request whose head did not move, they differ: reviews
   then never run the gate again. After `ci/v20` that line also says how many
   open pull requests GitHub listed on the branch: "no open pull request on
   that branch" means the `head=owner:branch` filter differs; a count means the
   head sha or head repository differs. Pick a pull request whose branch name
   is plain (letters, digits, `-`, `_`, `/`) and whose fork still exists: other
   names log that the gate does not look them up, and a deleted fork leaves no
   head repository. Report it on the fork and use the fallback (an issue
   comment or a dispatch, see "Run again after a review") until it is fixed.

After a change to the caller, a new pin, or a change to the queue config or
the lens rules on the default branch, dispatch the backfill again: it judges
every open pull request again. A run that started before a caller or pin
change posts a failure, and a config change judges nothing by itself, so a
pass judged under the old config stays until the next event on that pull
request. The same holds for the `review` block's path rules and for switching
its `mode` from `shadow` to `enforce`: each open pull request is judged by the
new rules at its next run, so dispatch the backfill right after the change.

**Run again after a review.** The rules count reviews and inline diff
comments (a lens may post as a review or on a line), so a review submitted,
edited or dismissed and an inline comment written, edited or deleted run the
gate again, through two workflows
([issue 88](https://github.com/scuttletoby/t3code/issues/88)):

- GitHub runs `pull_request_review` and `pull_request_review_comment` from
  the pull request's own merge commit, not from the default branch, so the
  caller cannot listen to them itself: the pull request's copy would run, and
  the Environment (default branch only) would refuse it. The review trigger
  ([`review-trigger.example.yml`](review-trigger.example.yml)) listens to them
  instead. It does nothing but finish: no token, no secrets, nothing checked
  out. Of a burst on one pull request only the newest run finishes (the older
  ones are cancelled).
- The caller runs on `workflow_run` of it (`completed`, and only a run that
  succeeded). `workflow_run` runs from the default branch, so the Environment
  allows it. The gate takes no number from that run: it reads the open pull
  requests whose head branch is the run's head branch in the run's head
  repository and keeps the one whose head is the run's head sha (all three
  are GitHub's fields of the run, never its outputs, artifacts or names). A
  match is judged like an issue comment on it. More than one (one branch into
  two bases, so every match has the same head): the gate judges a head, not a
  pull request, so it judges the head once, in the job for the lowest number.
  The log lists them all; the target step names the ones it judges (ready,
  into the default branch). None (closed or merged since, or the head moved on:
  the push ran the gate already): nothing is judged and the log says why.
- Review trigger runs on one head wait in one group per caller: one judges,
  the newest waits, the ones in between are dropped while they wait. A run is
  never cancelled half-way (that would post a failure on the head). In the
  caller, every other event has a group of its own, so a review run never
  drops it there. The gate job's own group (per head and check name) is
  shared by all events, so a later review run's gate job can replace a
  comment's or a push's gate job still waiting on the same head. That is
  harmless: the newer job reads the newest state of the same head.

Why a pull request gains nothing from this: it can change its own copy of
the trigger (that copy is the one that runs), or add any workflow of the same
name, but the caller only learns "look at this head again", which any issue
comment on the pull request can already say. A run from a fork carries the
fork as its head repository, so a fork that copies another pull request's
head sha finds only its own pull request, and the head is judged as a whole
anyway. A pull request that removes or breaks its own copy of the trigger
stops only its own review runs; whether another pull request can cancel them
is the next paragraph.

The trigger is a convenience, not a guard. Withdrawing a lens read (deleting
an inline lens comment, editing a review) runs the gate again only through
the pull request's own copy of the trigger, which the pull request controls.
Concurrency groups are shared across the repository, so another pull
request's workflow may be able to cancel those runs through the same group
name (not tested live). Until a push, an issue comment or a dispatch, the old
answer, which can be a pass, stays. To withdraw a lens read, post an issue
comment on the pull request or dispatch the gate: the review trigger may not
run.

Fallback: when the trigger does not run (a fork's run waiting for approval,
a review posted with a workflow's `GITHUB_TOKEN`, which starts no workflow,
a pull request with a merge conflict, on which GitHub runs no
`pull_request`, `pull_request_review` or `pull_request_review_comment`
workflow, or a project that has not copied it yet), post an
issue comment on the pull request or dispatch the gate with its number. A new
push, ready or draft, a base change and any issue comment start the gate
anyway. Copy the new caller
only together with a gate release that knows `workflow_run`: an older gate
refuses that event (its guard job fails, nothing is posted).

**Runs again, stops half-way, old state.** Every way a run can end leaves the
head "not passed" unless it judged the head and the head passed.

- _Runs again._ Each run judges what GitHub says now. A new run on a head
  first posts a new in-progress check run, then completes it. The newest check
  run of that name from the App is the one that counts.
- _Stops after start._ A run that stops after start (an API error, a crash, a
  timeout, a cancel) leaves its in-progress check run, or finish completes it
  as a failure. Either way an older pass on the head no longer counts, and
  the gate job is red. A runner that dies after start leaves the check in
  progress, so the queue waits on that head until the next event or a
  dispatch (it fails closed).
- _Stops before start._ The run posts nothing, and an older check run on the
  head stays the newest, in exactly these cases (each one leaves a red job or
  a run that never started):
  - start's write fails all its tries (GitHub refuses or is down). This is
    the accepted gap: the gate cannot post without its first write.
  - No token can be made: the App key or id is gone or wrong, the App is not
    installed, or the Environment does not let the default branch deploy.
    The gate job fails. Fix: put the App, key and Environment back (setup
    steps 1 to 3), then dispatch the backfill.
  - The Environment does not exist: the guard job fails. Fix: setup step 3,
    then dispatch the backfill.
  - The guard job cannot see that the Environment exists: the REST read
    fails every try, and after a 5xx or a rate limit GraphQL (which has its
    own rate limit) does not name it either. Comment spam can spend the job
    token's hourly REST limit; while GraphQL still names the Environment the
    gate posts failures instead. The guard job's token needs no extra
    permission for that GraphQL read: with only the job's `contents`,
    `pull-requests` and `actions` read (no `deployments`) it gets the
    Environment's name, and `NOT_FOUND` for one that does not exist (checked
    in a live run). The gate job does not start, as the
    Environment may not exist and naming it would create it. Fix: once GitHub
    answers again, post an issue comment on the pull request or dispatch the
    gate.
  - The head is unknown: on an issue comment or a dispatch with a number, the
    pull request read and git's `refs/pull/N/head` both fail every try.
  - A review trigger's run whose pull request cannot be found: the list of
    open pull requests with its head fails every try (the guard job fails), or
    no open pull request has its head (nothing to judge, the log says why and
    how many GitHub listed on the branch). A run that names no head (its head
    fields missing or not GitHub's form) judges nothing with a warning: most
    likely GitHub's fields are not what the lookup expects (setup step 8); a
    fork deleted while its pull request is open also leaves no head
    repository. A head branch that git allows but the gate does not look up
    (an invisible or joining character such as a zero-width space, or longer
    than 255) judges nothing with a plain log line.
    More than one is no such case: the head is judged once, in the job for
    the lowest number.
  - The backfill cannot list the open pull requests after its tries, or finds
    more than 256 heads. Dispatch again (or once per pull request).
  - A step before start fails for a reason of GitHub or the runner, never
    of the pull request: the toolkit checkout after its own retries, the
    runner does not say the workflow's own commit (`job.workflow_sha`), or
    the guard or target step crashes without an answer (in either job). The
    run's log says which.
  - The run never reaches start: GitHub does not start the workflow, or the
    runner dies, times out or is cancelled before start. A run waiting on the
    same head and check name that a newer one replaces is the exception that
    does no harm: the newer run posts.
  - There is no head to judge: the event names no pull request, or one that
    is merged or deleted, or the workflow passes target a bad repository or
    sha (a fault in the workflow).
- _The head moves._ A run whose head no open, ready pull request has any more
  posts a failure on the old head ("not passed until one has it"), and the new
  head gets its own run.
- _A sibling moves on._ When two pull requests share a head and one gets a
  new push, the other keeps the shared verdict, which can be a failure only
  the moved one caused: it stays red until its next event or a dispatch (it
  fails closed).
- _Old state._
  - An older pass on a head stops counting as soon as a later run on that
    head posts its in-progress check run.
  - A pull request that turns draft gets a failure on its head, so a revoked
    pass is not still green when it is marked ready.
  - A pull request that closes, or changes its base to another branch, starts
    no run that can post: `closed` is no trigger, and a base change runs the
    new base's copy of the caller, which the Environment refuses (or there is
    none). A pass on its head stays; it counts only where a ruleset of that
    other branch requires the same check from the App. Reopening or changing
    the base back judges the head again; an issue comment or a dispatch fails
    it at once.
  - A check run of the same name posted by GitHub Actions (an older,
    non-gate check) does not count once the ruleset binds the check to the
    App.
  - A head shared by two pull requests is judged for both (above).
  - A repository without the Environment: the guard job fails before any
    token is made, and nothing is posted (above).

**Where it blocks more than needed (it fails closed).**

- Comment spam can spend the job token's hourly rate limit. Reads that fail
  every try make the gate post failures (or nothing, when the guard job cannot
  see the Environment at all: "Stops before start"). After posted failures
  the pull request stays red until its next event or a dispatch after the
  limit resets; when nothing is posted, an older pass on the same head stays
  (see "What it does not stop").
- A stranger's open, ready pull request with the same head blocks it: the
  strictest verdict wins until that pull request closes or turns draft. An
  interaction limit on the repository keeps strangers out.
- A sibling that moves on leaves a shared failure (above), a runner that dies
  after start leaves the check in progress, and a re-run or a run of an older
  caller posts a failure. Each one waits for the next event or a dispatch.

**What it does not stop.**

- Anyone who can change the default branch (or the Environment, the App or
  the ruleset) can change the gate.
- A lens comment is still only as good as the people allowed to post it (the
  config's `lens_author_associations`).
- The gate judges the comments that exist when it runs. Between a change (a
  deleted comment, a sibling pull request marked ready) and the start of the
  run it triggers, the check shows the older answer. A run waiting for an
  earlier one on the same head extends that window.
- Spam that spends both the job token's REST and GraphQL rate limits makes a
  run that should revoke a pass (a new NOT SAFE lens comment, a deleted
  override, a switch to draft) post nothing. An older pass on the same head
  then stays green, and the merge queue can merge on it. This needs about a
  thousand events in an hour from people allowed to comment; a new head never
  reuses an older pass.
- The caller must pass `secrets: inherit`. Without it, the guard sees no
  repository or organisation secret of the key's name, so it cannot refuse
  one. Nothing in the gate can check what the caller passes; the Environment
  rule (default branch only) still holds the key.

## Tests

`python3 fork-ci/actions/head-check/head_check.test.py`: real commits (a
local bare repository stands in for GitHub, the checkout is a merge commit as
GitHub makes it) and a fake `gh`; it fails the run if anything starts the real
`gh`.
`python3 fork-ci/actions/head-check/head_gate.test.py`: the gate's steps with
a fake `gh`, and its judge on the same real commits in bare mode. The workflow
itself: `.github/scripts/fork-head-gate-workflow.test.py` and the head-gate
section of `.github/scripts/fork-contracts.test.py`.
