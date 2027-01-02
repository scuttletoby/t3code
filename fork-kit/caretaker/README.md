# caretaker: issues, boards, branches, the agent queue and handoff files kept in step with the work, every 5 minutes

Keeps the bookkeeping around the work in step with the work itself, every few minutes, so outdated or stuck things
are fixed or listed before anybody has to look for them. Routine work makes no model calls: it reads GitHub, T3 and
the slot filler's queue, writes the small fixes itself, and hands only real work (a stuck pull request, a stale
handoff file) to the slot filler as a writer item.

Plain Python 3 standard library plus `gh` (logged in). One private config file names the repositories, boards,
files and parent threads; nothing about a project or machine lives in this kit.

## What it fixes by itself

| Thing                                                                                                       | When                                                                                                                                                                                                                                                        | What it writes                                                                                                                                                                                                                                                                                                              |
| ----------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Board card of a closed or merged issue/PR                                                                   | its status is not the board's "done"                                                                                                                                                                                                                        | status -> done                                                                                                                                                                                                                                                                                                              |
| Board card of an open issue/PR                                                                              | status empty or "Ready", and an open non-draft PR closes it or a live agent has it                                                                                                                                                                          | status -> "In Progress"                                                                                                                                                                                                                                                                                                     |
| A card the caretaker itself set "In Progress"                                                               | no open PR and no live agent for `claimHours` (24)                                                                                                                                                                                                          | back to "Ready" (without `releaseClaims` a status someone else set is only reported)                                                                                                                                                                                                                                        |
| Open issue a merged PR closes                                                                               | merged into the default branch; no owner label; no open steps in its `issue-state` block; not opened again after the merge (checked on the issue's timeline); the repository has no issue-state job (`issueState: false`); `closeDelivered: true`           | closes it (reason "completed") with a short comment                                                                                                                                                                                                                                                                         |
| Head branch of a merged PR                                                                                  | still at the merged head; same repository; not protected; no open PR uses it as head or base; `deleteMergedBranches`; no `prune.branches` for the repository (then prune takes it, with all its keeps)                                                      | deletes it (the PR page can restore it)                                                                                                                                                                                                                                                                                     |
| Conflicted or red open PR (`stuck.conflict` / `stuck.red`: `"queue"`)                                       | quiet (no push, no update) for `graceMinutes`; nobody works on it; no skip or owner label; same repository                                                                                                                                                  | queues ONE writer per head through `slot-filler add` (`care-<repo>-<kind>-<pr>-<head7>`), at most `maxPerRun` per run                                                                                                                                                                                                       |
| Green, mergeable open PR nobody merged (`stuck.green: "queue"`)                                             | as above; checks not running                                                                                                                                                                                                                                | one writer that finds what holds it (a night-only check, a label, the queue) and lands it through the repository's own merge lane; the caretaker itself never merges                                                                                                                                                        |
| Any other open PR, drafts too (`stuck.idle: "queue"`)                                                       | as above; checks not running                                                                                                                                                                                                                                | one writer that brings it to merge-ready and onto the merge lane, or marks it for the owner if it is superseded                                                                                                                                                                                                             |
| Red PR whose run failed before its tests ran (`stuck.infra: "rerun"`)                                       | the run is finished; every failed job failed at a checkout or runner step (`infraSteps`), lost its runner, or its log names a known flaky test (`flakyTests`); a summary job (`summaryJobs`, such as `fork-ci-result`) that failed with them does not count | reruns the failed jobs once (`rerun-failed-jobs`, first attempt only); if the rerun fails so again, one writer at once (kind `infra`, when `stuck.red` is `"queue"`) that confirms it from the logs, runs the changed code's tests, lands it through the owner-bypass path and opens one follow-up issue; never a parked PR |
| Board claim "In Progress" of a dead agent (`boards[].releaseClaims: true`)                                  | no open PR and no live agent for `claimHours`                                                                                                                                                                                                               | back to "Ready"                                                                                                                                                                                                                                                                                                             |
| Writer item still queued for a PR merged or closed before the item was written (`cancelFinishedQueueItems`) | not started                                                                                                                                                                                                                                                 | moves it to `cancelled/` marked `{"by": "caretaker"}`, under the filler's lock                                                                                                                                                                                                                                              |
| Handoff, queue or doc file (`docs[].fix: "queue"`)                                                          | a line speaks of work as going on while everything it names is closed or merged (a file whose first three lines say "generated by", "do not edit" or "history only" is skipped)                                                                             | queues one tidy writer per file and set of lines (at most once a day per file)                                                                                                                                                                                                                                              |

"Nobody works on it" is read the way the slot filler reads it: a queue, held, parked or backlog item that names
the PR (its `pr` field, id, title or brief), a started item whose T3 task is live, or a live T3 child whose title
names it. Set `filler.backlogDir` if the backlog lives outside the default `backlog/` next to the queue.
The caretaker reads `retire.dirs` from the configuration used by `filler.command` on each snapshot.
Pass `--config FILE` or `--config=FILE` in that command, or use `SLOT_FILLER_CONFIG` or the default
`~/.config/slot-filler/config.json`. A wrapper must expose the same path. The file must be readable
and agree on the queue and state directories. The usual held and parked folders are always checked.
For templated work, set `filler.briefTemplates` to the same folder the slot filler uses. Queued and backlog
items use the template and its variables. Any saved output must match that expansion. Started tasks use their
saved brief. Owner instructions count in both cases. Jobs stopped by make-room stay active until give-back
clears them from the filler's `stateDir/room.json`. If work cannot be read, pruning and affected writers wait.
Without `filler.defaultRepo`, a writer with no explicit repository counts wherever its PR number matches.
A conflict resolver from the merge conveyor or catch-up-rebase is a queue item, so it goes first; the caretaker's grace is the
fallback.

Before submitting a PR writer the caretaker reads work again for that candidate. The filler checks the
snapshot under its add lock after syncing the proposed item and just before linking it into the queue.
It needs a writable location on the queue filesystem outside the watched directories (the filler state
folder, the queue's parent or an existing queue `briefs/` folder). Update both kits together, including
`common/filler_work.py`. An older filler without conditional add support will refuse the request.

For inline starts, the caretaker checks the original sent text as well as the current brief. A missing or
changed private copy defers work. Older starts without a copy still use their recorded brief and metadata.
An empty external brief defers pruning and writers for its repository. For a file-only launch the
caretaker sees the current file. It cannot reconstruct earlier text after a nonempty rewrite.
The caretaker watches the local Linux `started/` directory for in-place edits while pruning. If that watch
is unavailable or reports any change or overflow, pruning with discarded starts waits. A conditional add
checks those starts' file stamps once per writer. Neither path reads ended tasks' briefs.

For each snapshot the caretaker asks T3 once per configured parent and once per additional parent found in started items,
up to 32 additional parents per snapshot, newest start first. It reads all retained starts, including long runs.
A deleted or archived parent can still list running children. An extra parent refused without a usable list, or
beyond the limit, keeps its own items in use. A configured parent refused without a usable list leaves work
unknown, as does a server or authentication failure.

Each queued writer names its PR and head (`pr`, `head`): the slot filler reads the PR again right before it starts it
and drops it when the PR merged, closed or got a new head in the meantime, or holds it while someone else works on it
(see the slot filler's `head` field).

## What it only reports

One comment per repository on its report issue (`reportIssue`; the gardener's report issue where there is one),
marked `<!-- caretaker-report:NAME -->` and edited in place: when what it says changes, and at least once per
`every.heartbeat` minutes so its time shows the caretaker runs. Text anyone else wrote on the issue is never
touched. A local copy is in `<stateDir>/report-NAME.md`. Listed:

- open PRs that wait on the owner (owner label): with the fast lane on, these should be the only open PRs left;
- open PRs of a kind set to `"report"` once quiet for `idleHours`, PRs from another repository, a writer that ran
  and left the head as it was, a slot filler that refused a writer;
- open issues a merged PR closes but that the caretaker may not close (owner label, open steps, merged into
  another base, or a repository with its own issue-state job);
- `Part of #N: done ...` lines of PRs merged in the last 7 days that the issue's state block does not list yet
  (issue-state repositories);
- a merged PR's branch that got commits after the merge;
- board cards open but "Done", "In Progress" claims with no PR or agent, cards without a status;
- stale lines in files with `fix: "report"` (base name and count only);
- a red PR whose CI cannot run at all (the runner service is paused, a spend limit or billing stop): its rerun
  failed so again and the log says so; only the owner can lift it, so no writer is queued;
- a runner with `runnerAlert.jobs` (3) or more jobs failed before their tests ran in `runnerAlert.hours` (6), by
  name;
- what could not be read this run, and runs held by the bulk guard.

**One red writer per (PR, head, failing checks).** A red PR's failing checks are the names of its failed runs at
the head (read with the CI runs, ETag: free when unchanged). A red writer starts once for a PR, its head and those
checks; only a new head or a check that newly fails at the same head starts another. Its brief asks it, when it
stops without a push, to end its PR comment with a `<!-- caretaker-red head=... checks=[...] -->` line; before
queueing, the caretaker reads the PR's comments since the head commit, and a line that covers this head and these
checks means the cause is told: no writer, and the report links that comment. Only a line by someone with write
access (OWNER, MEMBER or COLLABORATOR) counts, and only one whose checks are a list of names; any other is skipped.
Comments are read in write mode only. A red writer waits until every run at the head has finished, so a slow check
that fails later is in the first writer's checks, not a reason for a second writer; a run that has not finished
after `writerHours` since the last push shows up in the report as needing a look.

**Parked PRs.** A PR with a label in `parkedLabels` (default `["parked"]`) or a parked reason in its title
("(parked for upstream #123)", "(parked until ...)", "[parked]" or a title that starts with "parked:") is red or idle on purpose: no
writer of any kind, no CI reads, and the report lists it under **Parked** with the reason (the label, or the title's
words up to the closing bracket). A title that only mentions parking ("Show parked PRs") or uses it as a commit scope ("feat(parked): ...") is
not parked.

**Red main (`mainRed`, opt-in per repository).** The newest finished run of each listed workflow on the default
branch is read every run (with the ETag of the last answer: unchanged is a free 304). When it failed, timed out or
could not start, a **Fix first** line goes above everything else in the report: how many runs in a row are red,
since which commit, the failed jobs and steps (read once per run). With `threadId` and the T3 `server`, the
caretaker also tells that thread at once, in write mode only, through T3's notify (no model call), and again every
`remindMinutes` (120; 0 = once) while it stays red. A green run ends the line; nothing is sent for that. Unfinished,
cancelled and skipped runs and runs of pull requests say nothing. `fixLabel` names the label that makes the fix PR
merge before anything else (the message asks for it).

**A published release (`onRelease`, opt-in per repository).** The repository's newest published release is read
every run (ETag: unchanged is a free 304). In write mode the caretaker runs `onRelease.command` with the release tag
added last (at most `timeoutSeconds`, 300), again on every run, until it exits 0 for that tag; a newer tag replaces
one that never got there. Exit 75 ("going, ask again") is listed as in hand; any other exit is a report line with the
command's last line. It is how a machine installs releases as they land: the command is golive's
`t3-golive follow --target` on a machine whose T3 is a golive boot service (that kit's page, `t3-golive follow`), run
by the caretaker of the user T3 runs as. Shadow mode only lists what it would run.

The daily gardener report stays the safety net. Daytime fast lane (every kind `"queue"`): an open PR that does not
wait on the owner and that no live writer has is caretaker work, so the only open work left is the owner's. The
nightly audit keeps its own to-do list; the caretaker never holds a PR open for it.

## Safety

- **Read again before every write.** Each write reads its object again right before it changes it and goes on
  only when it is still what the plan saw: a status a person changed, a label added, a push, an issue opened
  again all win. Every write goes to `<stateDir>/journal.jsonl` with what was there before.
- **Never from a partial answer.** A list (open PRs, board items) that does not add up to GitHub's own total, a
  GraphQL answer with errors, or a page that did not come is an error for that part: nothing is planned from it.
  An item GitHub does not return is unknown, never "closed".
- **Bulk guard.** More than 5 issue closes, 25 branch deletes or 5 queue cancels planned for one repository in
  one run (times `maxClosingScale`) does none of that type and reports it.
- **Budget.** A run starts only with `minRemaining` GraphQL and REST points left (defaults 1000 and
  1500). The core reading comes from a fresh authenticated user response. When a response brings it
  to or below the reserve, later calls in this pass stop. Set top-level `"actionsGhAs": ["owner/repo"]` to read
  Actions runs, jobs and logs through that repository's installed `gh-as` App (Actions read). Token failures
  surface as read errors. Writes still use the configured user. A normal
  run reads open PRs; 3 days of merged PRs and the issues they name only when a PR was merged or a merged PR
  changed since the last scan, the last scan planned writes, or `every.merged` minutes (30) passed (the newest
  merged PR comes with the open-PR read); a board every `every.board` minutes; files every `every.docs` minutes;
  21 days of merged PRs once a day. PR pages hold 49, not 50: GitHub prices that page at 1 point instead of 2. The
  Actions runs of a red PR's head are read with the ETag of the last answer (kept in the state file): an unchanged
  list comes back as 304, which costs no rate limit (`notModified` in the run's `gh` counts).
- **Only what is configured.** It reads and writes only the repositories in `repos` and the boards in `boards`;
  a board card of another repository is ignored, a file line naming another repository is kept.
- **Public reports.** What is published names `#N` references and file base names only; home paths, addresses,
  thread ids and tokens are masked.
- **One run at a time** (a lock in `stateDir`).

### The state question

- _It runs again:_ every write is planned from what GitHub says now, so a done write is not planned again; a
  writer item has one id per PR head, and `slot-filler add` takes the same id once.
- _It stops half-way:_ the state file is written at the end. A run that stopped plans again from GitHub's state;
  a writer it queued is the same id; a queue cancel writes the marked copy before it removes the queue file; the
  journal reader skips a cut line.
- _It meets old or empty state:_ missing keys in an old state file are filled (no merged mark or ETag: read
  everything again; an entry that is not one is ignored); an empty state starts every grace
  from now (no writer at once); `--dry-run` and `mode: "shadow"` write nothing and keep the plan in
  `<stateDir>/plan.json`; the first run in a new mode reads everything again (full scan, boards, files), so the
  switch from shadow to write does at once what the shadow run planned.
- _Red writers:_ the queued entry keeps the checks it covers. An entry from before checks were kept, or queued
  while they could not be read, covers every check at its head (unknown never starts a second writer). Lost state:
  the writer's id carries the head and the checks, so the slot filler's add is the same item, and a told cause is
  found again in the PR's comments.
- _Red main:_ the message's request id is made from the streak (the repository's short name, the workflow, the
  oldest red run back to the last green one, and the reminder number), so a run again or a run that stopped after
  the message and before the state is saved sends the same message, which T3 sends once; T3 down or refusing: in
  the report, and asked again (down) or not (refused) on the next run. Empty state: the streak is found again from
  the runs; only a streak longer than the 20 runs read keeps its id from the state.
- _A published release:_ only an exit 0 records the tag as done, so a run that stopped before that asks again, and
  lost state asks once more (the command says the build is live and exits 0). The command, not the caretaker, keeps
  a second install from starting while one runs (golive's lock).

## Branch and tag pruning (`prune` in the config)

Live, with no ages: a branch or tag is deleted on the pass after the one that planned it, as soon as nothing live
uses it. Merged-PR branches go at once through GitHub's "automatically delete head branches"; the caretaker takes
the rest (closed unmerged PRs, branches with no PR, unreferenced tags) every `every.prune` minutes (default 5).
With `branches` on, prune is the only path that deletes a branch: `deleteMergedBranches` is off for that repository.

A **branch** is kept while any of these holds: it is the default branch, protected, named in `prune.keep` or
`protectedBranches`, or GitHub Pages publishes from it; an open PR has it as head or base, in this repository or
in its parent or a `prRepos` repository (a fork's PR to upstream); a worktree on any configured source has it
checked out (local name or upstream name, or mid-rebase or bisect while detached); an Actions run on it is queued,
waiting or in progress; a pinned file names it; a live T3 agent's title, or a queued or started slot-filler item's
title, prompt or brief, names it. When live use is not known, no branch is deleted that pass: no worktree source
configured, a required source that fails or lists no worktree (a glob whose fixed folder is missing counts as failing,
and so does a machine whose pushed list did not arrive since the previous pass started; an existing folder with no
checkout in it is a valid answer: nothing checked out there),
a `filler.queueDir` that is not there, no `parents` to ask T3 about, T3 not answering, a live T3 agent on a linked
machine that no worktree source lists in `environments` (T3 does not say which branch such an agent works on), or
pinned files not read. A branch put back by hand at the commit it was deleted at is kept.

A **tag** is only looked at when it matches a `prune.tags` family (the first one it matches). It is kept while a
GitHub Release uses it (unless the family says `"releases": "delete"`, see below), it is in `keepTags`, it is one
of the newest `keep` of its family (`order` date or name; `group: "dir"` keeps the newest N per folder, e.g. per
module in `<module>/vX.Y.Z` or per `backup/<branch>/`), or one of the following sources names it.

- a pinned file, including the files at an open PR's head described below
- a queued slot-filler item or a started item whose task is still live, or that has no `taskId` (title, prompt or
  brief)
- a live T3 agent's title

All three match the tag name, its full sha or its commit's full sha (e.g. a workflow's `uses: ...@<sha>`, a
`pin.json` `"sha"`, a kit's `versions/<sha>/` folder). They also match a sha256 that a file of its GitHub Release
has or its annotated tag message names (a release tag's `jar: <file> sha256=<hex>` lines cover a tag whose Release
is missing or partial). A tag put back by hand at the same sha stays. If the caretaker cannot read the open PRs,
queue, active briefs or live titles completely (a configured parent T3 refuses counts too), it deletes no tags that
pass and its error says what was not read. Kept tags show which source named them.

A `command` source can keep a running build by printing its file's sha256. A tag whose date or commit could not
be read is kept, and so is a tag in a `"releases": "delete"` family whose Release
has a file without a sha256 from GitHub. For families whose names carry a timestamp or a version, `"order":
"name"` needs no date reads.

`prune.pins` lists where pinned files are read:

- `{"repo": "OWNER/REPO", "paths": [".github"]}`: the files under those paths in that repository's default branch
  (or `ref`), e.g. workflows that pin `ci/vNN`. For tags, it also reads those paths at the head commit of each
  open PR that changes a file under them, including PRs from forks. It caches the changed paths by base and head
  sha and the selected files by head sha. A PR whose comparison reaches GitHub's 300-file limit counts as
  changing them.
- `{"name": "this machine", "globs": ["~/.config/*/pin.json*"], "names": ["/usr/local/libexec/*/versions/*"]}`:
  on the caretaker's machine, the text of each file a `globs` glob matches and the path of each entry a `names`
  glob matches (an installed kit's `versions/<sha>/` folder keeps that release). Only whole files count toward the
  500-file cap. Every glob must match something, every matching folder must be readable during expansion,
  and a `globs` match must be a file (a folder would give only its name, not what it holds); `"maxAgeHours"` also
  refuses a file older than that (pins another machine copies here and stopped updating);
- `{"name": "other machine", "command": ["ssh", "<host>", "caretaker", "pins", "<globs>", "--names", "<globs>"]}`:
  another machine's pins (`caretaker pins` prints what a `globs`/`names` source reads and fails the same way); the
  command must exit 0 and print something, so it must fail when any part of it is not read (no `|| true`);
- `{"name": "mac", "report": true, "repos": ["OWNER/REPO"]}`: what that machine pushed (its reporter's `--pins` /
  `--pin-names`, below), from `<stateDir>/machines/<name>/pins.json`. It counts only when it arrived after the
  previous pass started; missing, older, refused (empty: not read there; over 1 MB) or no earlier pass: not read.

A repository source that is not read (a GitHub error, a file over 1 MB) means nothing is deleted that pass. A
machine source that is not read, or read only in part, means no tag is deleted that pass in the repositories it
lists in `"repos"` (OWNER/NAME; none listed: every repository); branches still go (machine pins name tags and
shas). `"required": false` leaves it out with a note instead (only for a machine that holds no pins, e.g. a
`"report": true` source for a machine that pushes only its worktrees: its pins count if it starts sending
them).

Each read of the pinned files builds a fresh index. A tag name can start anywhere and must end before a
character other than an ASCII letter or digit, or at the end of the text. A commit or tag pin needs 40 hex
digits and a file digest needs 64. Both accept either case and must be complete hex strings.

Tag planning shares two minutes per pass across repositories. If it runs out, the current repository gets no
tag plan or tag deletes, and the reason goes in `prune-plan.json`. The time is checked between tags and date
lookups, so a lookup in progress can finish. Completed dates and annotated tag lookups stay cached for the next
pass. Branch planning and the rest of the upkeep continue.

`"order": "name"` on a family whose tags are all versions (`v1.2.3`, `v1.2.3-rc1`, `v1.2.3+build`; per folder)
sorts by version number, a release above its pre-releases, and two builds of one version by their date.

`"releases": "delete"` on a tag family (default `"keep"`): a Release no longer keeps its tag. Right before the
tag goes, each of its Releases is read (name, text, draft, dates, file names, sizes and digests go into the
`deleting` log line) and deleted, then the tag. The Release files are not archived: the commit is, so they can
be built again. Use it only where the newest N releases are all anyone downloads. Such a family needs
`"liveSource"`: the name of a required machine pin source whose `"repos"` lists the repository (the config check
refuses it otherwise; a source that covers every repository by default does not count): what runs where, by
sha256, so a live build's Release never goes.

How a delete happens:

1. Pass 1 plans it (`<stateDir>/prune-plan.json`); nothing is deleted. A dry run (`caretaker prune`) or `"mode":
   "shadow"` also plans (it "arms" the next pass), so the first real pass only deletes what a dry run listed.
   `caretaker run --dry-run` plans without saving anything.
2. The next pass plans it again at the **same sha**, within three passes of the plan (an older plan does not
   count); only then is it "ready". A push or a new use in between drops it.
3. At most `maxPerPass` deletes per repository and pass (`caretaker prune --write --max N`: N this time); a
   backlog goes over several passes, the oldest tags of each family first. The rest stay planned and are listed
   as `skipped ... a later pass`.
4. Each ready ref is first copied into a local bare archive (`<archiveDir>/<owner>__<name>.git`, ref
   `refs/caretaker/<heads|tags>/<sha>`, fetched from `gitUrl`, default `https://github.com/{repo}.git`); a ref
   that did not arrive is not deleted and counts like a refused delete (step 5). After archiving, the caretaker
   reads slot-filler work and live titles again for both branches and tags. Incomplete work reads defer both.
   It also checks branch worktrees again and rereads pinned files and open PRs for tags.
5. Right before the DELETE it reads the ref again: same sha; for a tag no GitHub Release; for a branch no open PR
   (here or in the parent or `prRepos`) and no Actions run that is not completed. When the slot filler is
   configured, the caretaker holds its lock through each branch or tag delete. A busy lock, an unresolved launch or
   a change in the queue, backlog, held, parked or started directories since the work read defers the delete.
   The same check covers edits to active job files, briefs and templates, including files outside the queue.
   The caretaker checks again after syncing the journal and before every Release and ref delete. If it
   pauses midway, the next pass reconciles the journal with GitHub. The filler lock is advisory. External
   editors can still race the last check and a link or remote request, and filesystem notifications do
   not cover every change through remote mounts or memory maps. Use the same lock for local edits.
   A local quota pause leaves the remaining refs planned for a later pass without counting a refusal.
   A delete GitHub refuses (or an
   archive miss) three times at one commit is held until the ref moves or its entry leaves `prune-held.json`. For a tag: no Release in the list read again (a `/` in the
   name is safe) and no Actions run on it that is not completed; in a `"releases": "delete"` family, the same
   Releases and file sha256s the plan judged (a Release made or changed since then stops it).
6. Every step goes to `<stateDir>/prune.jsonl` (`deleting`, then `deleted` or `failed`, with sha, reason and
   archive ref). What was deleted and what GitHub refused is saved in `<stateDir>/prune-held.json` before each
   DELETE, so a pass that stops half-way still knows it: a ref the next pass still finds at that commit was never
   deleted and is tried again; one it finds gone and later back at that commit is kept.

Restore: `gh api repos/OWNER/REPO/git/refs -f ref=refs/heads/BRANCH -f sha=SHA` (or `refs/tags/TAG`, with the tag
object's sha for an annotated tag); the sha is in `prune.jsonl` and the commit is in the archive (`git -C <archive> push https://github.com/OWNER/REPO.git
refs/caretaker/heads/SHA:refs/heads/BRANCH` if GitHub no longer has it). A deleted Release: put the tag back,
build its files again from that commit and `gh release create TAG <files> --title NAME --notes BODY` with the name
and text from the `releases` field of its `deleting` log line.

Reads are REST with ETags (`If-None-Match`; an unchanged answer costs no quota), refs come from
`git/matching-refs` in one call, and the pinned files are read by blob sha and cached.

```json
"prune": {
  "mode": "shadow",
  "maxPerPass": 25,
  "archiveDir": "~/.local/state/caretaker/archive",
  "worktrees": [
    { "name": "this machine", "globs": ["<checkout dirs>/*", "<agent checkout dirs>/*"] },
    { "name": "other machine", "command": ["ssh", "<host>", "caretaker", "worktrees", "<checkout dirs>/*"],
      "environments": ["<its T3 environment id>"] },
    { "name": "mac", "report": true, "environments": ["<its T3 environment id>"] }
  ],
  "pins": [
    { "repo": "OWNER/REPO", "paths": [".github"] },
    { "name": "this machine", "globs": ["~/.config/*/pin.json*"], "names": ["/usr/local/libexec/*/versions/*"] },
    { "name": "other machine", "command": ["ssh", "<host>", "<prints its pin files>"] },
    { "name": "mac", "report": true, "repos": ["OWNER/REPO"] }
  ]
}
```

List each folder where agents create independent clones. Git lists linked worktrees from any checkout
of their shared repository, even outside the glob. An independent clone has its own list. For clones one
level deeper, also include `<agent checkout dirs>/*/*`.

**Other machines.** An agent machine the caretaker cannot reach (no inbound ssh) pushes its list instead: a
`"report": true` source named after the machine reads `<stateDir>/machines/<name>/worktrees.json`. On the agent
machine, from a fork checkout:

```sh
fork-kit/caretaker/bin/caretaker-user-install --report mac \
  --ssh 'ssh -p <port> -i ~/.ssh/caretaker-report -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 <user>@<caretaker host>' \
  '~/.t3/worktrees/*/*' '~/.t3/projects/*' \
  --pins '~/.config/<kit>/pin.json' --pin-names '<libexec>/<kit>/versions/*'
```

copies `caretaker` there, writes `~/.config/caretaker/report.json` (ssh command, globs), makes the key
`~/.ssh/caretaker-report` and runs `caretaker report` every 3 minutes (Linux: systemd user timer; macOS: launchd;
Windows: scheduled task, `pythonw`, no window). It is done only when the scheduler's own first run finished well
(its exit status); otherwise it exits 2 and says why (key not pinned yet, a macOS privacy prompt for its python
with that python's path, or the run's exit status). While the run goes on it prints a "still running" line
with its pid and log every 30 s; nothing cuts it off. On a pc-agents machine it writes nothing and points to the kit's
own reporter (`caretakerReport`, fork-kit/pc-agents/README.md "Caretaker reporter"): user units there fail its
walls, and its agent cannot reach the caretaker. On the caretaker's machine pin that key to one command in
`~/.ssh/authorized_keys` (OpenSSH, not Tailscale SSH: it ignores this file):

```
command="/usr/bin/python3 -I -B <home>/.local/share/fork-kit/caretaker/bin/caretaker receive mac --config <home>/.config/caretaker/config.json",restrict ssh-ed25519 AAAA... caretaker-report:mac
```

`--pins` / `--pin-names` (each repeatable; optional) send the machine's pins too, as a second payload on the same
ssh command: what `caretaker pins <--pins globs> --names <--pin-names globs>` prints there (every glob must match;
a pin read that fails sends an empty pins payload, so its pins are unknown at once). Without them no pins go, and
a `"report": true` pin source for that machine holds its tags.

`caretaker receive mac` takes only a configured `report` source, one payload under 1 MB that ends with its end
line (`caretaker-report v1 end <byte count>`: a payload cut off on the way is refused, never stored as the whole)
and lists a worktree (`worktrees.json`) or pinned text that is not empty (`pins.json`; a refused pins payload
replaces the file with the reason, so the last good pins stop counting), and replaces the file in one rename
(through its own temp file) with this machine's clock as `received`. Two reports of one machine at once (a run by hand
next to the timer; the timers never overlap): the one that lands last stays. A list counts when it arrived after
the previous pass started and is not stamped after the clock now (a stamp from a clock that ran ahead counts again
only once the clock passes it): a machine that is off, asleep or cut off is unknown after one pass, and no branch is
deleted until it reports again (a checkout made after its last report and before the delete is the one gap; the
archive and the other live checks cover it). The first pass after an install, or with old state, has no previous
pass to compare with: unknown too. `--report-uninstall` removes the reporter.

and per repository in `repos[]`:

```json
"prune": {
  "branches": true,
  "keep": ["release", "release/*", "queue/*", "fork-follow/*", "gh-readonly-queue/*"],
  "prRepos": [],
  "keepTags": ["ci/*"],
  "tags": [{ "match": "backup/*", "keep": 2, "order": "name", "group": "dir" },
           { "match": "*/v*", "keep": 3, "order": "name", "group": "dir", "releases": "delete",
             "liveSource": "<the machine pin source that lists the running builds>" }],
  "archiveSeed": "<a local clone, for a fast archive>"
}
```

State question for pruning: _runs again_: a deleted ref is gone from GitHub's list and never planned again; a
half-done delete (`deleting` without `deleted`) is read again next pass. _Stops half-way_: the state file is written
at the end of a pass, so the next pass compares with the last full plan and deletes only what that plan and its
own fresh read agree on (same ref, same sha); every delete is logged before it is sent; the archive is first built
in a `.part` folder and renamed. _Old or empty state_: a missing or broken `prune-state.json`
starts from scratch (pass 1 only plans); a plan from another sha, another repository (a changed `repo`), the first
state format, or older than three passes never counts. The public report shows only a count of prune problems.
For details, check the latest local `prune-plan.json` or the caretaker service journal. The journal records new
and changed errors and when they clear, grouping repositories that share the same error.

## Config (`~/.config/caretaker/config.json`, private)

```json
{
  "mode": "shadow",
  "stateDir": "~/.local/state/caretaker",
  "server": { "url": "http://127.0.0.1:3773", "tokenFile": "~/.config/slot-filler/token" },
  "filler": {
    "command": ["python3", "-I", "-B", "<slot-filler>", "--config", "<its config>"],
    "queueDir": "<queue>",
    "stateDir": "<filler state>",
    "defaultRepo": "OWNER/REPO",
    "localMachine": "<the filler's name for this machine>"
  },
  "parents": ["<parent thread ids whose children count as workers>"],
  "aliases": { "short": "OWNER/REPO" },
  "repos": [
    {
      "name": "short",
      "repo": "OWNER/REPO",
      "reportIssue": 1,
      "closeDelivered": true,
      "issueState": false,
      "deleteMergedBranches": true,
      "cancelFinishedQueueItems": false,
      "skipLabels": ["hold"],
      "parkedLabels": ["parked"],
      "protectedBranches": [],
      "ownerLabel": "status:needs-owner-decision",
      "stuck": {
        "conflict": "queue",
        "red": "queue",
        "green": "queue",
        "idle": "queue",
        "graceMinutes": 45,
        "idleHours": 72,
        "maxPerRun": 2,
        "infra": "rerun",
        "flakyTests": ["<a known flaky test's name in the log>"],
        "maxReruns": 5
      },
      "mainRed": {
        "workflows": ["<daily full run on main>.yml"],
        "threadId": "<thread that fixes main>",
        "remindMinutes": 120,
        "fixLabel": "<label that merges a PR first>"
      },
      "onRelease": {
        "command": ["/usr/local/bin/t3-golive", "follow", "--target"],
        "timeoutSeconds": 300
      },
      "writer": {
        "parentThreadId": "<thread>",
        "model": "<model>",
        "effort": "high",
        "priority": 5,
        "briefHeader": "<file put before each brief>"
      }
    }
  ],
  "boards": [
    {
      "ownerType": "user",
      "owner": "OWNER",
      "number": 1,
      "repos": ["OWNER/REPO"],
      "reportTo": "short",
      "claimHours": 6,
      "releaseClaims": true
    }
  ],
  "docs": [{ "path": "<handoff file>", "reportTo": "short", "fix": "report" }]
}
```

Board status names default to Status / Ready / In Progress / Done (`boards[].status` changes them). Never set the
"done" status on an open issue: a board's "auto-close" workflow would close it; the caretaker only sets "done" on
closed or merged items.

## Commands

```
caretaker run [--config FILE] [--dry-run]    one cycle (the timer runs this); --dry-run writes nothing
caretaker status [--config FILE]             the last cycle's numbers
caretaker prune [--repo NAME] [--write] [--max N]
                                             branch and tag pruning; without --write a dry run that prints the list
caretaker-user-install [--config FILE]       copy to ~/.local/share/fork-kit/caretaker; the first install starts the
                                             5-minute timer, an update leaves it on or off as it was
caretaker-user-install --uninstall           stop it; config, state and journal stay
```

Rollout: install with `"mode": "shadow"`, read `<stateDir>/plan.json` after one cycle, then set `"mode": "write"`.

## Tests

`python3 -I -B fork-kit/caretaker/tests/caretaker.test.py`: the rules, the read-again before each write, and the
state question against a fake GitHub. `tests/prune.test.py`: pruning (plan then delete, read again, unknown live
use, bulk guard, old state, bad config) against a fake GitHub, and the archive and worktree reader against real git.

## General vs project

General (this kit): the rules, the safety, the report and the installer, for any repositories, boards and files.
Project (private config only): which repositories, boards, report issues, handoff files, parent threads, model,
the red-main workflows, thread and fix label, which machine runs which `onRelease` command,
writer brief headers and machine names; for pruning, the worktree folders and commands, pinned files, keep lists
and tag families.
