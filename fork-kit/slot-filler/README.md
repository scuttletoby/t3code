# slot-filler

Fills free agent slots from a queue folder, by code: a queue change or a 15 s timer runs
`slot-filler`, it reads each online machine's memory and counts the live children of one parent (orchestrator)
thread per machine from T3 itself, and starts the highest-priority ready items, each on the machine with the most
memory left, until nothing more fits ([Placement by memory](#placement-by-memory)). Slots that no queue item fits take standing work from a backlog folder, and
slots that stay idle with nothing ready for them make the filler tell the parent. A PR that items wait on and whose CI
check failed gets one fix-red writer ([Red PRs](#red-prs)). With a focus it starts nothing outside the areas it names,
and one area's work is one unit: one pull request for its issues, one lens run for its ready lens items ([Focus and
areas](#focus-and-areas)). Part of fork issue #870 ("orchestrator logic as software, not prose").

Uses the Python 3 standard library. Run `bin/slot-filler` from the kit checkout, or [install](#install) it: the
installed copy has the matching [`common/`](../common/) beside it. In a copy made by hand, install
`common/filler_work.py` before updating the executable. It shares the make-room and template readers and owner
instructions with the caretaker. A rendered brief that differs from its expansion must be corrected before launch.
Run its tests with `python3 -I -B fork-kit/slot-filler/tests/filler.test.py`.

## How it starts a task

T3 has no command a script can call to start a delegated task: `delegate_task` is an MCP tool, and its caller must
be a thread with an active run (the parent). The fork adds one small route that runs the server's own
`delegate_task` as the parent thread (`apps/server/src/fork/fillerDelegate.ts`, the same path the lens starter
uses):

- `POST /api/fork/delegate` `{parentThreadId, requestId, issue?, task}` where `task` is `delegate_task`'s input
  (task text, title, `target: {environmentId?, providerInstanceId, model, options}`, role, isolation). `issue`: the
  issue or pull request number the task is for, which T3's pacing gate reads labels of
  ([`usagePacingExempt`](../../docs/fork/settings/server.usagePacingExempt.md)). It returns
  `{state: "started", taskId, childThreadId}` or `{state: "refused", code, message}`. A start sends
  the parent no message of its own: what started where is in `filler.log`, and the parent is woken by the child's
  result. On a linked machine an idle parent's last ended run can take the task. If T3 automatically settled
  a delegate, its next start first reopens it through the same silent wake used for local starts. T3 holds a
  parent run until the child is recorded, then ends it without starting a model turn. All of `delegate_task`'s
  checks apply (slot gate, environments, providers). The route looks the
  `requestId` up first: one that already started returns its task whatever the parent's state now, so asking
  again never starts a second one. One whose start was refused for good answers `request_rejected` (use a new id).
  With `lookupOnly: true` it only answers what the id started (`not_found` when nothing yet, `orchestration_error` when
  the look-up itself failed), and never starts.
  `GET` on a gone parent answers 404 `parent_missing` with `parentGone` set to `archived`, `deleted` or `missing`.
  It still lists any children so their slots stay counted until each ends.
- `POST /api/fork/delegate/notify` `{parentThreadId, requestId, text}` sends the parent one message
  (queued after its run, once per request id and half hour, through the slot gate): `{state: "sent"}`
  or `{state: "refused", code, message}`. The idle alarm uses it.
- `GET /api/fork/delegate?parentThreadId=...` lists the parent's `children` and reports whether settlement
  blocks starts in `parentSettled`. This remains false for an automatically settled delegate, even for an old kit.
  `parentSettlement` gives the reason (`explicit`, `automatic`, `automatic-delegate`, `unknown`, or null when open).
  A settled flag without a reason on an older server still blocks starts.
- `GET /api/fork/delegate/links` answers `{links: [{environmentId, label, status}]}`: each linked machine as
  `t3_environment_links` lists it (`reachable`, `unreachable` or `expired`). The filler asks it once per run when
  a machine has an `environmentId` (see [Offline machines](#offline-machines)).

Both need a session token with the scopes `orchestration:read` and `orchestration:operate` (`POST`), or
`orchestration:read` (`GET`). Issue one with the running server's binary:
`t3 auth session issue --scopes orchestration:read,orchestration:operate --label slot-filler --token-only`, and keep
it in a file only you can read (`server.tokenFile`, mode `600`: the filler refuses a file group or others can read,
without printing it).

## Queue

`<queueDir>/<id>.json`, one item per file:

```json
{
  "id": "fix-login-42",
  "ownerChoices": { "type": "none", "reason": "Restore the existing retry behavior." },
  "title": "Fix the login retry",
  "kind": "writer",
  "brief": "/abs/path/brief.md",
  "priority": 5,
  "readyWhen": { "type": "pr-green", "pr": 41 },
  "machines": ["main", "spare"],
  "account": "claudeAgent",
  "model": "claude-opus-5-5",
  "effort": "high",
  "role": "worker",
  "isolation": "worktree",
  "capacityMb": 3072
}
```

- `id` equals the file name; letters, digits, `.`, `_`, `-`. `kind`: `writer`, `lens` or `other`.
- `brief`: the file with the task's whole text. In its place an item may name a template and its vars:
  `"template": "writer", "vars": {"task": "Retry the login", "issues": "#42 S2"}`. The template is
  `<briefTemplates>/<template>.md` (config: the folder, e.g. the repository checkout's `.t3code/briefs`), and each
  `{name}` in it is replaced by that var (text or a whole number; `${name}` is left for the shell). Each var must be
  used and each field given, else the item is refused (by `add` at once). The rendered text goes in the task text on
  every machine, after that machine's `inlinePreamble` (the server's own machine too), so the same item gets each
  machine's facts and the same body; it is kept as `<queueDir>/briefs/<id>.<hash>.md`, which a started record names.
- To cancel a queued item, move its file from the queue folder to the cancelled folder (`fixRed.cancelledDir`, default
  `cancelled/` next to the queue folder). An id in there never starts: a queue file with the same id is moved there too
  and logged. To queue it again, delete the cancelled file first or use a new id.
- `readyWhen`: `{"type": "none"}` (the default), `{"type": "pr-green", "pr": n}` (the newest run of the CI check
  `ciCheck` (the repo's own, see `parents`) on the PR's current head succeeded; the PR is open), or
  `{"type": "pr-merged", "pr": n}`. A `head` field pins `pr-green` to one head. `{"type": "pr-red", "pr": n,
  "head": "<sha>"}` (the filler's own fix-red items, see [Red PRs](#red-prs)): the newest run of `ciCheck` on
  that head failed; a rerun makes it wait.
- `waitsFor` (optional): the item's dependencies, a non-empty list of `{"type": "pr-merged", "pr": n}` (in the
  item's `repo`). Every one must be merged before the item starts, from the queue or the backlog; then `readyWhen` is
  asked as before. While one is open the item waits, logged once ("waiting `<id>`: waitsFor: PR #8 not merged yet")
  and counted as work (no idle alarm). One closed without a merge can never come: the item never starts, and its
  parent is told once ("... can not start any more ..."). A dependency must be data the filler checks, or the item
  never starts: a free-text `waitsFor` ("After #1968") is refused when it is read (logged once, kept: "put the
  condition in readyWhen/waitsFor as data"), and so is a field that looks like a dependency under a name the filler
  does not read (`readywhen`, `dependsOn`, `after`, `blockedBy`, ...). There is no "item done" condition: a
  `started/` record says an item started, not that its work landed; wait for its PR instead.
  At the first merge wait in the queue, then in the backlog, the filler groups remaining `pr-merged`
  dependencies from both fields by repository and PR number. One live GraphQL request reads up to 50 PRs.
  State, head, draft and labels last only for this pass. The batch and individual retries for missing PRs
  bypass gh-cache. A failed read leaves the item waiting. A new pass starts empty, including after a crash.
  Check results still come from the separate check on the PR head.
- `machines`: allowed machines (default: every machine in the config that takes the item's kind). Among them the
  item goes to a calm one with the most memory left after its start. Leave it out unless the work really needs one
  machine: an item pinned to one machine waits for that machine while the others sit idle. The filler's own items
  (fix-red, autostep lenses and writers, catch-up) carry none. `account`, `model`, `effort` default from the
  config's `defaults`.
- `delivery` (optional) tells a writer who publishes the work. Leave it out or use `"push"` for the usual prompt.
  Use `"delivery": "bundle"` when the parent will review the diff, push and open the PR. The writer gets the
  [delivery instructions](#bundle-delivery) for the machine it starts on. The filler skips workflow
  push checks even for workflow paths in the brief, prompt or PR. An explicit `"needs": ["workflowPush"]` conflicts
  with bundle delivery and is refused, as is any other delivery value.
- `needs` (optional): what the item needs of a machine beyond memory. `["workflowPush"]`: the machine can push
  `.github/workflows/` changes (`canPushWorkflows`, see [Workflow push](#workflow-push-canpushworkflows)). A machine
  without it is skipped ("cannot push workflow files"); when no machine has it, the item waits, never placed where its
  push must fail. Except for bundles and lenses, the filler infers this need if the brief or `prompt` names
  `.github/workflows`, or a PR in `pr`/`prs` changes a file there or gh cannot list its files. A brief that only
  says "do not touch .github/workflows/" also waits for such a machine: drop the path from the brief if that matters.
  The fix-red and autostep writers of a PR that touches `.github/workflows/` get it by themselves, and so does one
  whose PR's files gh cannot list (fail closed). That one is a guess, marked `"needsUnsure": true`: before a machine
  is skipped for it, gh is asked again (once a run), and once it answers the queue file keeps `needs` only for a
  workflow change. `["os:linux"]` (or `os:macos`, `os:windows`; one at most): the machine runs that system, so an
  item whose brief says "a Linux machine" can say so here instead of naming machines. Measured, never listed by
  hand. The filler reads its own system locally. For a linked machine, T3 uses the `os:` label from its
  [placement facts](../placement-facts/README.md) first, then the environment's `platform.os` (`darwin` becomes
  `os:macos`). Older versions that supply neither leave the system unknown. The filler skips a machine that does
  not say its system or runs another ("north runs macos; the item needs linux"). When
  none fits, the item waits. `add` refuses one whose allowed machines are all this one and it runs another system.
  `status` shows each machine's system.
- `account` (in an item or in `defaults`): one account, or a list in order of preference, e.g.
  `["claudeAgent_claude_second", "claudeAgent"]`. On each machine the filler uses the first account that passes
  the usage rules below; when none does, the item waits and the log line gives each account's reason. The account
  used is in the started record (`account`) and the log line ("started `<id>` on `<machine>` as `<account>`").
  On a machine with an `accounts` map (Config), each account is first replaced by the account it runs as there,
  so an item that names an account only the server has still runs on the other machines, as their account.
  With a `provider` too, the item's own list still decides ([Codex queue items](#codex-queue-items)).
- `capacityMb` (optional, a whole number above 0): the memory this item needs, when it is more than its kind's rule
  asks for (a writer that runs a browser test or Gradle: 3072 where writers are checked at 1536). On each machine the
  filler asks that machine's capacity rule for the item's kind (`capacity.<kind>`, Config) with this number in
  place of the kind's when it is larger, never a smaller one (an item at 256 is still checked at the rule's 1536):
  the command's last argument is replaced when the rule says it is the MB number (a `t3-capacity` command, or
  `"mbArg": true`; `["t3-capacity", "1536"]` is run as `t3-capacity 3072`), and a `free` rule's `availableMb`
  becomes this number (`swapfreeMb` stays). Until
  that passes the item stays queued, and the log says so once ("waiting `<id>`: no machine has room (waiting for
  3072 MB on `<machine>`: ...)"), so the child never starts on the smaller check only to wait inside for memory. A rule
  with neither (no MB last argument, and no `free`) never passes for such an item ("its capacity
  rule (...) does not end in an MB number to replace"); a machine with no capacity rule checks nothing, for this
  item as for every other. A bad value (0, a negative or fractional number, a string) refuses the item when it is
  read (logged once, kept). Items without it are checked with the kind's rule as before.
  Only an item with an available account and model on that machine can reserve memory there (#3220).
  Within one pass a machine's capacity refusal binds the items after it (#2695): one asking as many MB or more is
  not asked there ("`<machine>` keeps its memory for `<id>`"), so memory that comes free mid-pass is not taken by
  a lower item; a smaller one is asked, and waits too when the refused MB now fit ("`<machine>` has `<MB>` MB
  again for `<id>`, which goes first next pass"). An item that then starts on another machine keeps no memory here
  (#3004). A big item can still lose memory to smaller ones while its own
  does not fit when asked: it is asked first every pass, and memory is not kept idle for it. When a `t3-capacity`
  refusal names a charge above the MB asked (its `need=`, e.g. a writer's learned peak), both lines say so ("`; the
  rule charges <MB> MB`", "`, the rule charges <MB> MB`"): the asked MB alone read as if that much would have fit.
- `head` (optional, with `pr`): the full 40-character sha of the PR's head the item was made for (the caretaker's
  and catch-up-rebase's writers set it). Right before such an item starts, the filler reads its PR again: one
  GraphQL call through `gh` (so the gh cache) reads the PRs of every such item waiting to start, at most 50 per call;
  a PR missing from a partial answer is read alone. A merged or closed PR, or a head that moved since, is read once
  more past the cache (`GH_CACHE=off`, so an old stored answer never drops an item) and then drops the item to
  `cancelled/` marked `{"by": "slot-filler"}` with one log line ("not starting `<id>`: PR #7 head moved from ...;
  dropped at pick time"): its run could only be wasted, and whoever made it makes a new one for a new head. A writer
  whose PR another agent works on (a live started item naming it, a live child whose title names it: the rule that
  holds back a fix-red writer, or an item started for it earlier in the same run) waits instead, and so does one
  whose PR cannot be read; such waits retire like any other (see [Retired](#retired)). When that confirming read
  fails, the PR counts as unreadable for the rest of the run (every item and check on it waits, none acts on the old
  answer, and it is not asked again until the next run); an item started with no clear answer still holds its PR for
  that run. An item with `head` but no
  `pr`, or a short sha, is refused when it is read.
- `repo` (optional, `"owner/name"`): the repository the item's PRs live in (its `pr`, `prs`, `readyWhen` and
  `waitsFor` PRs).
  Default: the config's `repo`, so an item without it behaves exactly as before. Every PR read of the item asks
  this repository (`gh pr view -R <repo>`, its check runs), so `example/lib#7` and the config's `#7` are two PRs and
  never confused (case does not matter). The item also runs only in a project for this repository, never in
  another (see `projects` in [Config](#config)): a machine with none is skipped ("`north` has no project for
  example/lib (its "projects")"), and the item waits for one that has it. A repository gh's token cannot read holds
  only that item, logged once ("waiting `<id>`: PR example/private#7 unreadable (...); can gh's token here read
  example/private?"); the other items start as before. `slot-filler add` refuses an item that no allowed machine
  has a project for.
- `issue` (optional, a whole number above 0): the issue or pull request the item is for, in the parent's project's
  repository; without it, the item's `pr`. It is sent as the start's `issue`, so T3's pacing gate lets the task through
  while its account is ahead of pace when that issue carries a `usagePacingExempt.issueLabels` label (fork issue #1638).
  Only when the item's `repo` is the parent's project's repository (the parent's `repo` in `parents`, else the
  config's): another repository's number would name another issue there, so none is sent.
- `area` (optional): the item's area, a name of the config's `areas` ([Focus and areas](#focus-and-areas)). Without it
  the area is judged by the item's pull request or `issue`.
- `lens` (optional, a `lens` item): the lens's name (`code`, `state`). Items with it can share a run with others of the
  same lens and area. The filler sets it on every lens item it writes.
- `parentThreadId` (optional): the thread the child reports to (see [Several parent threads](#several-parent-threads)).
  Default: the config's `parentThreadId`. `parentEnvironmentId` (optional): the environment that thread lives on;
  only this T3's own (the config's `environmentId`) is taken.
- The task text is "Act as the `<kind>` sub-agent for this task. Read `<brief>` fully and do what it says. It is
  your whole brief." (`taskTemplate` changes it). Except for bundle delivery, it asks for at most five short lines
  (what, PR and SHA, state, anything the parent must do), with details in the pull request or a comment.

A started item moves to `<queueDir>/started/<id>.json` with `taskId`, `childThreadId`, `machine`, `requestId`,
`parentThreadId` and `startedAt`. When a queue file shares an id already in `started/`, the filler checks every
started record for that id against T3: if T3 reports every prior task as `failed` or `cancelled` with no live child,
the queued item starts again under a new run id (`<id>.r<n>`, with `retryOf: <id>`), keeping the old record(s) and
removing the queue file once started; otherwise (live, completed, unknown, or unreadable) it is refused, logged once,
and told to its parent.

For inline launches the filler saves the sent instructions from the launch marker in a private
`<queueDir>/inline/<id>.txt` file before retiring the marker. The start records its SHA-256 digest.
Retries use the original sent text even if the brief or machine settings change. Keep the private files
with their starts when moving a queue. Repeating jobs discard old copies with their old start records.

If a queued task fails, the filler asks the child's machine whether a turn ever began. Normally only a confirmed failure
before the first turn puts the original item back automatically. The failed account on that machine waits 15 minutes
for this item. Other allowed accounts and machines can take it immediately. Three consecutive failures trigger one
message to the parent. An unavailable machine is asked again later. Starts from before this kit version have no
saved queue item and still need a manual retry.

An unread tiered second lens of an open nightly audit can also retry after its turn began. The filler checks
the latest failed child's account for a full meter, usage limit or active quota hold. It requeues the original
seat on the same tier, preferring a fresh model. The tier's usage checks still apply to every start. The
read-only `slot-filler audit-reviewers` takes a JSON list of seat IDs on stdin and returns their latest launch
models and families, or marks a pending replacement as waiting.

Lenses: `<queueDir>/lens-watch/<name>.json` `{"pr": n, "lenses": [{"lens": "code", "focus": "..."}], "priority",
"maxRounds": 2, "machines"?}`. When the PR's CI check is green on its head, it writes one brief per lens
(`<queueDir>/briefs/lens-<pr>-<lens>-<head7>.md`: PR, head, lens, focus, and the text of `<lensRules>`, so a
lens on another machine needs no file of this one) and queues one `lens` item pinned to that head, with role
`review`. A new head is a new round; at most `maxRounds` rounds per lens. Delete the watch file when the PR is done.

Every `lens` item's task, a rendered or a hand-queued one, ends with the project's lens post format when the config
names one for the item's repository (`lensPostFormat`, below): the merge gate counts a lens report only in that
format, so a lens whose brief left it out, or holds an old copy, would post a report that counts for nothing. A
brief that already holds the format's text (blanks and line breaks aside), as a rendered brief whose `lensRules`
carry it does, gets nothing added: the format is in the task once.
A watch file's `parentThreadId` (and `parentEnvironmentId`) goes into each lens item it queues.

## Several parent threads

One filler serves several parent threads: an overseer (the config's `parentThreadId`) and sub-orchestrators, one
per workstream, that each queue their own work and get their own children's results. An item names its parent with
`parentThreadId`; an item without one reports to the config's. A sub-orchestrator queues work for itself like this
(written whole, e.g. to a temporary name in the same folder and then renamed):

```json
{
  "id": "rev-fix-round-412",
  "ownerChoices": { "type": "none", "reason": "Address review findings." },
  "title": "Fix round for #412",
  "kind": "writer",
  "brief": "/abs/path/briefs/rev-fix-round-412.md",
  "priority": 4,
  "parentThreadId": "<the sub-orchestrator's own thread id>"
}
```

- **One pool:** slots, caps, memory, usage pacing and priority are shared: the filler counts the children of every
  parent it knows (the config's, the `parents` list, and each queued, backlog, in-flight and started item's) and
  places the items of all parents in the one order (priority, then age).
- **Another project's orchestrator** (its PRs in another repository): its entry in `parents` names that repository,
  `{"id": "<thread id>", "name": "lib", "repo": "example/lib"}`, and its items set `"repo": "example/lib"`. A child
  on the server's own machine runs in its parent thread's project, so it starts there only when the item's `repo`
  is its parent's (`parents[].repo`, else the config's `repo`); a linked machine needs that repository in its
  `projects`.
  When that repository's CI check has another name than the config's `ciCheck`, the entry names it too
  (`"ciCheck": "CI / test"`): green, red (fix-red) and the `label` step then read that check for its PRs. One
  repository has one check name (the loader refuses two, or a `ciCheck` without `repo`). An item that waits on a PR
  with no run of its check on the head says so in the log (`has no <check> run on <head7> yet (another name? ...)`).
- **Who is allowed:** with a `parents` list (`[{"id": "<thread id>", "name": "<workstream>"}]`) only the threads it
  names, and the config's, may be named; an item naming another is refused and kept ("its parent thread X is not
  in the config's "parents" list"). Without the list any thread id is taken. A `parentThreadId` that is empty or
  has spaces around it is refused and kept too, never asked of T3. A left-over start (marker) whose parent left
  the list since is only looked up, never started.
- **A closed parent** holds only its own items. The filler logs why and tells the configured `parentThreadId`
  once per held item and parent, grouping siblings. Failed notifications retry. A person settling a thread, a
  handover, an archive or a deletion all block starts. Only a delegate with a matching automatic settlement can
  reopen on start. A parent that answers `parent_missing` at a start is marked gone for the rest of that run.
  Its children still count until each ends.
- **A parent on another machine** (`parentEnvironmentId` other than the config's `environmentId`): refused and kept.
  This T3 starts children only as its own threads; queue such an item in the filler of the machine that runs that
  thread.
- **What the filler queues itself:** a fix-red writer reports to the parent its waiting items share (else
  `fixRed.parentThreadId`, else the config's); autostep items to `autostep.parentThreadId`, catch-up writers to
  `catchUp.writer.parentThreadId`, lens items to their watch file's `parentThreadId` (each: else the config's).
- **Ids:** the queue is one folder and the id is the file name, so ids must be unique across parents: start each
  with the workstream's short name (`rev-`, `ops-`).
- **One parent's items: `slot-filler status --parent <thread id>`** prints only that parent's items, one line each:
  `starting` or `stopped` (a start sent without a clear answer, or stopped until a person deletes its marker),
  `queued` and `backlog` with why each waits at the last run (the line `notes.json` keeps; "nothing noted at the last
  run" when none), `held` (outside the focus), and `started` for its started items T3 lists live, with task, machine
  and status (one line `started: unread (T3: ...)` when T3 does not answer). Nothing for it: "nothing queued, held or
  started for this thread". Read-only, no lock, exit 0. `--parent` with no id reads `T3CODE_THREAD_ID`, which T3
  gives the commands of its `orchestratorState` setting: with `["slot-filler", "status", "--parent"]` there,
  `state_now` and each handoff show the reading thread's items (docs/fork/settings/server.orchestratorState.md).

### Choices for the owner

Every new `add` item needs `ownerChoices`. **Use ask-first for a whole new system, money and trading,
what people keep or lose, how the core system works, or anything hard to change later. In doubt, ask.**
Put project examples in the brief template or in the local config's `ownerChoicesGuidance` string.
The filler includes that string in the refusal so the job writer sees it while choosing.

- Use `none` for work that makes no decision for the owner. Give a short reason.

  ```json
  { "ownerChoices": { "type": "none", "reason": "Review only." } }
  ```

- Use `listed` for reversible choices. The job goes ahead with your picks. Give one or more entries.

  ```json
  {
    "repo": "example/app",
    "ownerChoices": {
      "type": "listed",
      "entries": [{ "choice": "Default view", "options": ["Grid", "Rows"], "pick": "Rows" }]
    }
  }
  ```

- Use `ask-first` for one decision that needs an answer before work starts. Follow the
  [owner question guidance](../../docs/fork/owner-questions.md) on costs, confidence and decision briefs.

  ```json
  {
    "repo": "example/app",
    "ownerChoices": {
      "type": "ask-first",
      "question": "Should we introduce paid plans?",
      "options": ["Keep it free. Cost: no revenue.", "Add plans. Cost: billing support."],
      "pick": "Keep it free for now (fairly sure)."
    }
  }
  ```

Write each field in plain language on one line (up to 500 characters), with at least two distinct options.
For both kinds that publish, set the item's `repo` explicitly and use that project's orchestrator as its parent.
The repository must match the parent's configured repository. Only include text suitable for that repository.
The filler posts the job id and the choices there. It never posts the job's brief or path.

The filler checks the text at `add` (including `--check`) and again before posting. It uses
[leak-guard's matcher and machine settings](../agent-guards/LEAK.md). A queue host needs the sibling
agent-guards checkout or the installed guard library. A missing pattern file allows posts. A broken file
blocks them even for a repository on the private list. A blocked post stays local and the filler tells
the parent once. A listed job still runs, while an ask-first job waits. GitHub text uses a full-width
`＠` so mentions do not notify people.

**On a phone**, open **Choices made for you** in the project's GitHub Issues. The filler creates the list on
first use. `slot-filler status` also prints the link. Each job has a dated comment with its choices, options and
picks. To change one, add a new comment like `Change fix-login-42: use Grid for the default view`. The filler
sends it to that job's project orchestrator and retries if T3 is unavailable.

Questions appear separately in T3's **Waiting on you** and as one GitHub issue per question with the
`status:needs-owner-decision` label. Reply with `Owner decision: your answer`. GitHub must identify the
commenter as an owner, member or collaborator for either kind of reply. Closing a question without answering,
a failed read and elapsed time all leave the job waiting. The filler adds an `owner-answered` condition to
the job's other readiness checks and includes the actual answer in the task. It remembers the answer
between polls while the job waits for a slot. Putting the label back asks again at the next poll.

The filler closes the issue after an answer or when the job leaves the queue, backlog and held folders.
If the job returns, the filler reopens the same unanswered issue and restores its label only when it
recorded closing the issue itself. A manual close stays closed. The filler checks the repository, marker
and current state before closing or reopening an issue, including on retries.

**Rollout and recovery.** Update the filler first, including `catch-up-rebase`, then nightly-audit and
caretaker on each host that queues jobs. Older fillers reject unknown fields. During the gap, the new filler
recognizes those two callers by their generated id, title and brief name, supplies `none` and warns in the
receipt. Existing queue, backlog and held files and direct writes without the field still run.
`status` counts them across all three folders.

Use one filler state directory per queue and keep `stateDir/owner-choices/` with it. Give the configured
GitHub account issue read and write access in each participating project and provision the owner question
label there. `add` writes only the queue or backlog file. The timer saves pending entries before consuming
a job and publishes after filling slots, even on a later run if GitHub was down. It keeps issue numbers and
checks for a previous write after a lost reply. Idle lists and unanswered questions are checked at most
once every five minutes. Use a new job id for new work.

## Adding an item: `slot-filler add`

```
slot-filler add ITEM.json        # or - for stdin
slot-filler add --backlog ITEM.json
slot-filler add --check ITEM.json
slot-filler add --allow-brief-refusal ITEM.json
slot-filler add --json ITEM.json # one JSON receipt or refusal on stdout
```

Include [the choices for the owner](#choices-for-the-owner) on each new item.

Checks one item at once with the rules the timer applies when it reads the queue, so a bad field is refused when the
item is added, not minutes later in the log (or never: a kind no machine takes just waits). One of those rules reads
the brief itself: a brief, `prompt` or rendered template that gates its work on a load condition of its own ("only
when the load average is under 2", "wait until the machine is idle", "if 8 GB is free") is refused, since work is
gated on the capacity check only (#2387; `common/load_gate.py`, which rule-guard's `loadGate` uses for
child starts and schedules). A phrase in a code span is a quote and passes. On top of those rules it refuses what the timer would
only find out later:

- a field the README does not list for an item (a misspelt `machine` or `readywhen` is otherwise ignored without a
  word), and the fields the filler writes itself (`fixRed`, `autostep`, `backlog`); `repeat` and `expires` only with
  `--backlog`, `head` only without it;
- `model`, `effort` or `role` that is not a non-empty string, and an `isolation` other than `shared` or `worktree`;
- a `kind` that no allowed machine takes (`machines`, else every machine, and their `kinds`);
- a `provider`, `jobKind` or `account` that none of those machines has an account for (their `providers` and
  `accounts`, and `modelTiers`), and `needs: ["workflowPush"]` when each of them is known not to have it: this
  machine's `canPushWorkflows` as last measured (`<stateDir>/capabilities.json`, while kept). A linked machine's facts are
  read only by a run, so `add` counts a linked machine as one that may have it;
- an id that is taken: in `started/` with other content (already started: use a new id), a start in flight
  (`stateDir/inflight/`) of another item, an item of the other folder with the same id (queue and backlog), or a file of that id with
  other content;
- an id that clashes with a repeating backlog item's run ids (`<id>.r<n>`), both ways, by the same rule the timer
  uses: an item `foo.r3` (queue or backlog) while the backlog has a repeating `foo`, and a repeating backlog `bar`
  while a queue or backlog item `bar.r<n>` is there. Both would share one `started/` record, and the timer refuses
  that repeating item for as long as the other is there.

Before queueing, `add` checks the brief as each listed machine would receive it, including its preamble and any
lens format. With no `machines` list it checks every machine that takes the item's kind. If any machine would
refuse the brief, `add` names the machine and the reason, including any file only this machine can read. Put the
file's contents in the brief or narrow `machines`. To queue it for the machines that take it, use
`--allow-brief-refusal`. The receipt then names the refusing machines in a warning (`warning` with `--json`), and the
timer checks each start and skips them. An item that no other machine can run is refused with that option too. Both `status` and
`status --parent` check queued briefs again, so an edit can clear the warning without requeueing.

It writes the item as given (not with the defaults filled in) to `<queueDir>/<id>.json`, or the backlog folder with
`--backlog`, and prints the path. `--check` checks only and writes nothing: it takes no lock and creates no folder or
file (not `stateDir` nor `filler.lock`), so a run at the same moment can make its answer stale. Exit codes: 0 added
(or the same item is there already, its start is in flight, or it already started: `started/<id>.json` is that
item, apart from the `account`, `provider`, `model` and `effort` the start recorded from T3's answer and the config's
`parentThreadId` for an item without one, so a retry after a timeout is not a refusal; the `provider`, `model` and
`effort` the item itself asked for, which a start keeps in the record's `itemAsked`, must be the same, so an item that
asks for another model under that id is refused: use a new id; with `--check`: it would be added), 3 refused (the reason on stderr; nothing written), 2 a bad config, command line or unreadable file. While a
filler run holds the lock, `add` waits and reports the wait on stderr immediately and once a minute after that.
Wait for the receipt. If interrupted before it arrives, retry with the same item and id.

With `--json` the one answer is an object on stdout, with the same exit codes: `{"id", "state"}`, where `state` is
`queued`, `inFlight`, `started` (with `taskId`, `childThreadId`, `machine` and `requestId`), `ok` (`--check`) or
`refused` (with `why`). A script that queues work keeps that instead of reading the log; asking again with the same
item gives the state it has by then.

A file written into the folder by hand gets no such answer. When the timer refuses it, its parent is told once per
content, once the file is a minute old (it may still be being written), and the log says why as before.

## Red PRs

A red PR never waits silently. When a queue item with `readyWhen` `pr-green` (or a lens-watch file) waits for PR
`n`, the newest run of `ciCheck` on n's current head **failed** (its conclusion is one of `fixRed.conclusions`,
default `["failure"]`; pending, a rerun or no run yet is not red), and nobody works on `n`, the filler queues one
writer item `fix-red-<n>-<head7>` and logs it ("queued fix-red-41-abc1234: PR #41 fork-ci-result failure on
abc1234 and nobody works on it (waiting on it: ...; run 1 of 2)"). Off without a `fixRed` block or with
`"enabled": false`.

- **Another repository:** an item with its own `repo` waits on that repository's PR, and its fix-red writer is
  `fix-red-<owner>.<name>-<n>-<head7>` (e.g. `fix-red-example.lib-7-abc1234`) with that `repo`, `{repo}` in its
  brief, and the title "Fix the red CI of example/lib#7 (...)"; the config's repository keeps
  `fix-red-<n>-<head7>`. Only items and started records of the same repository count as working on it; a live child
  the orchestrator started names another repository's PR by `owner/name#<n>` in its title. Lens-watch files are
  for the config's repository. Its line in `fix-red.json` and `status` is keyed `owner/name#<n>`.
- **Nobody works on it:** no queued item names the PR (as catch-up-rebase reads it: a `pr` field, an id like
  `w-fix-<n>`, `#<n>` in the title, or `#<n>`, `PR <n>` or `pull/<n>` in its brief), leaving out lens items and
  items that only wait for the PR to go green or be merged; no started record like that whose task T3 lists as
  live (after a handover, under its old parent); no live child of the parent whose title has `#<n>`, `PR <n>` or
  `pull/<n>` (one the orchestrator started itself). Otherwise it is logged once ("not queueing a fix-red writer for PR #41: queued
  w-fix-41 works on it").
- **The item:** kind `writer`, `pr: n`, `readyWhen` `{"type": "pr-red", "pr": n, "head": <head>}`, `fixRed`
  `{pr, head, for}` (the waiting items). Its brief, `<queueDir>/briefs/fix-red-<n>-<head7>.md`, is the
  `fixRed.brief` template with `{pr}`, `{head}`, `{head7}`, `{repo}`, `{check}`, `{conclusion}`, `{waiting}`
  (the waiting items) and `{runs}` (earlier fix-red runs of the PR) filled in; other braces stay as they are.
  Machines: those the waiting items name, in their order (none when one of them names none: every machine). When
  every waiting item names machines but none of them is in the config, nothing is queued and that is logged once.
  Priority: `fixRed.priority` (default 0), raised to one above the highest of the waiting items, every queued
  lens item and every lens-watch file. `account`, `model`, `effort`, `role`, `isolation` come from `fixRed`.
- **A replaced run is not red:** a failure from a workflow run that was cancelled while a newer run of the same
  workflow on the same head exists (queued, running or done; e.g. `fork:merge-ready` starts the full run and cancels
  the cheap one, whose result job still fails) queues nothing and counts toward no `maxRuns` (#2061). The newer
  run's own result decides. The head's runs are read only for a failed check, once per run.
- **One per head:** a head whose fix-red started already never gets another. A new head gets a new one, until
  `fixRed.maxRuns` (2) fix-red items of the PR have started; then the PR is not queued again.
- **Listed in status:** a PR still red after its fix-red ran on this head, or after `maxRuns` red heads, is noted
  once in the log and kept in `stateDir/fix-red.json`; `slot-filler status` prints it ("fix-red: PR #41 red on
  abc1234: 2 fix-red runs on red heads already (...); not queued again: look at it by hand").
- **Told past `maxRuns`:** a PR whose CI check still fails after `maxRuns` fix-red runs is also told to the parent the
  writer would have had, in one message per red head in the run that sees it ([Told once](#told-once)).
- **Ours, no longer red:** a queued fix-red item (not yet started) whose PR head went green, moved on, or whose PR
  closed or merged is moved to `fixRed.cancelledDir` (default `cancelled/` next to the queue folder, as
  catch-up-rebase) and logged. The moved file gets `"cancelled": {"by": "slot-filler", "why", "at"}`: that mark
  is what tells the filler's own cancels from a drop by hand. One being started (an `inflight/` marker) is left
  alone, and nothing is cancelled while GitHub cannot be read. A rerun that is still running only makes it wait.
- **Dropping one by hand:** move `<queueDir>/fix-red-<n>-<head7>.json` to the cancelled folder, or delete it.
  Either way that head of the PR gets no fix-red writer again; a new head gets one as usual. Any
  `cancelled/fix-red-<n>-<head7>.json` without the filler's `cancelled.by` mark counts as a drop. A deleted queue
  file (one the filler queued, with no started record, cancelled file or start in flight) is written to the
  cancelled folder as `{"id", "fixRed", "droppedByHand"}` on the next run and logged. A drop is noted once and
  listed in `slot-filler status` ("fix-red: PR #41 red on abc1234: fix-red-41-abc1234 was dropped by hand (...)").
  To undo a drop, delete that cancelled file.

- **Held while another PR fixes it:** with `"repairs": {"project": NAME, "gardener": COMMAND}` (default command
  `gardener`), the filler asks [`gardener repair ask`](../gardener/README.md#repair-record) before it queues a fix-red
  writer or autostep's `fix`. `held` queues nothing, says why in the log and `slot-filler status`, and is asked again on
  later runs; advice ("fixed by #5: bring the base branch in") goes into the writer's brief. No block, no answer or an
  unclear one: the writer is queued as before. Only for the config's repository; the filler and the gardener run as the
  same user.

```json
"fixRed": {
  "brief": "/abs/path/fix-red-brief.md",
  "maxRuns": 2,
  "priority": 6,
  "account": "claudeAgent",
  "effort": "high"
}
```

## Focus and areas

Both are off without their config keys: no `focus` means everything starts, no `areas` means nothing is batched.

```json
"areas": "/abs/path/to/the/project/checkout/.github/fork-areas.json",
"focus": ["ci", "docs"],
"writerBatch": { "maxIssues": 8, "maxPicks": 2, "skipLabels": ["status:needs-owner-decision"] },
"lensBatch": { "maxPrs": 5 }
```

**`areas`** maps each area's name to its path globs and issue labels: `{"ci": {"paths": [".github/**"], "labels":
["area:ci"]}}`. It is the map itself or the absolute path of a JSON file that holds it, so a project keeps its map in its
own repository (this fork's: `.github/fork-areas.json`). `*` and `?` stay inside one folder, `**` crosses folders. Make
areas broad: one feature area is one unit of work. The map is for the config's `repo`.

**An item's area** is its `area` field. Without one it is judged by its pull requests (`autostep`, `pr`, `prs`,
`readyWhen`): first their labels, then the area that holds at least half of the changed paths. After that by the labels
of its `issue`. A pull request whose merge it only waits for (`readyWhen` `pr-merged`) counts only when the item names
nothing else. When several areas fit, one in focus wins, then the one with the most paths, then the map's order. An
item of another repository has only its `area` field. GitHub's answers are kept 15 minutes in `stateDir/areas.json`.

**`focus`** is a list of area names. With one, the filler starts nothing outside it:

- A queue item of another area, or of an unknown one, moves to `<queueDir>/held/`, logged once by the move ("held x: area
  app is not in the focus (ci)"). When the focus changes or goes, or the item gets an `area` in focus, the next run moves
  it back with its age ("released x from held/"). `slot-filler status` lists the held items, and the idle alarm counts
  them. An item whose start is under way is left alone, and so is one whose id another held item has (logged once).
- Held work is still to be done: like a queued item, it keeps its pull request's ready label off. The filler still
  cancels its own held steps and fix-red items when their head is old, and `catch-up-rebase` its older rebase items.
- A backlog item outside it stays in the backlog, logged once.
- No fix-red writer, lens-watch lens or autostep `lens`, `fix`, `fixRound` or `rebase` step is queued for a pull request
  outside it. The step is taken once the focus allows it. Autostep's labels start nothing and go on.
- While GitHub does not answer, an item whose area needs it waits in the queue: it is not started and not held.
- A name in `focus` that `areas` does not have refuses the config: a misspelt one would hold everything.

**One pull request per area.** A backlog item with `"pick": "issues"` (kind `writer`, with a `repeat`) is a picker: each
run takes all open issues of one area, the oldest first, up to `writerBatch.maxIssues` (8). The area is the item's `area`,
else the first of `focus` (else of `areas`) that has any. Left out are issues with a `writerBatch.skipLabels` label and
issues somebody works on: an open pull request names it in its title or after a closing word, "Part of", "Refs" or
"Issues", or a queue, held, backlog or running item names it. The task is the item's own brief (the project's writer
rules) and then the list, with: one pull request for the area, fold every item, stop at the list. The started record has
the `issues`. Only labelled issues are ever picked, so on a public repository a stranger's issue waits for a label. An
area whose globs cover `.github/workflows/` gives the run `needs: ["workflowPush"]` for push delivery.
A bundle picker prepares one branch for the parent. Its issues stay taken while it runs and for the first 24 hours
from its recorded start. A missing PR never counts against that pick.

```json
{
  "id": "next-issues",
  "ownerChoices": { "type": "none", "reason": "Implement agreed issues." },
  "title": "Next issues",
  "kind": "writer",
  "brief": "/abs/path/writer-rules.md",
  "repeat": 30,
  "pick": "issues"
}
```

**Issues a run leaves out.** When a pick's run has ended and an issue it had is still open with no open pull request that
names it, the run left it out. The filler writes that to `stateDir/left-out.json` with the reason and the run's thread
(whose result says more), logs it once and shows it in `slot-filler status`. No pick takes the issue again for 24 hours,
and after `writerBatch.maxPicks` (2) such runs not until its labels change. A run that failed, was cancelled or was
interrupted is not counted, but the issue waits the same 24 hours. A pull request that names the issue forgets all this.

Writer items queued by hand are not folded: each has a brief of its own, which the filler cannot merge.

**One lens run per area.** When a lens item has a machine to go to, the other ready lens items of the same `lens` and area
join its run, up to `lensBatch.maxPrs` pull requests (5; 1 turns it off), whatever their round. They must start alike
(parent, repository, account, model, effort, the machines they can go to). An item stands for the pull request it reads
(`autostep`, `pr`, then `readyWhen`), never for one whose merge it only waits for; one that names several in `prs` runs
alone, and so does what no longer fits the machine's brief limit. The run's brief lists every pull request at its
head, gives each one's own part and the shared rules once, and asks for one lens comment per pull request, so the merge
gate reads the same comments as before. Each item gets its own `started/` record with the run's task (`batchOf` names the
first item), so rounds count as before.

## Autostep (each pull request's next step)

With `"autostep": {"enabled": true, ...}` the filler starts each open pull request's next step itself, from its
state on GitHub (fork issue #862). Every `everyMinutes` (5) it asks T3 `POST /api/fork/pr-steps` (the same session
token; it needs `orchestration:read`) for `repository` (default `repo`). T3 reads GitHub once for that (one list
request, then one detail request for the green heads; an answer is kept two minutes) and judges each pull request
with the merge gate's own rules (docs/fork/README.md, "Pull request steps route"). The filler acts on each step
once per pull request and head:

Anything unknown, missing or unreadable means "do nothing and say so", never the label. An answer whose
`contract` is not 2 (a T3 older than #1270's fix round) is refused whole: no step is acted on.

| Step            | When                                                                                                                 | What the filler does                                                                                                                                                             |
| --------------- | -------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `lens`          | green, and some lens report this head needs is missing (T3 names each `{lens, reviewer}`)                            | one `lens` item per missing pair: a named reviewer, or the weight's `reviewers.<weight>` (normal and light: Opus high; critical: Opus high and Neon high, two reviewers or more) |
| `fix`           | red after the re-run grace                                                                                           | one writer with the failed runs and the error lines of up to 3 job logs                                                                                                          |
| `fixRound`      | a lens reported a blocker or major on this head, before the last round                                               | one writer with the findings (at most 40 listed)                                                                                                                                 |
| `label`         | every required report is clean (minors only) on this green, mergeable head                                           | reads the pull request again right before: open, not a draft, same head, from this repository, no hands-off or blocked label, `ciCheck` green; then adds `fork:merge-ready`      |
| `unlabel`       | labelled ready, but the head has no clean round on its own change                                                    | takes `fork:merge-ready` off                                                                                                                                                     |
| `unblock`       | labelled `fork:merge-blocked`, and a newer head merges                                                               | takes `fork:merge-blocked` off (the pull request goes on to CI and lenses)                                                                                                       |
| `rebase`        | conflicting, or labelled `fork:merge-blocked`, and no live writer thread of its own answers it (T3's `answer`, #880) | one writer `rebase-<pr>-<head7>` (catch-up-rebase's id, #1268): replays its own changes onto its base as one commit with a count check and a lease (never a merge of the base)   |
| `skip` / `wait` | closed, draft, `do-not-touch`, another repository, past the round cap, CI running, ...                               | nothing (logged once)                                                                                                                                                            |

Item ids are `auto-<pr>-<head7>-<step>[-r<round>][-<lens>-<reviewer>]` (and `rebase-<pr>-<head7>`), with
`"autostep": {"pr", "head", "key"}`. Every value in an id or a file name is checked first (a round is a whole
number from 1 to 99, a lens or reviewer a tag); a row the filler cannot read is skipped and logged, and the others
go on. Each brief (`<queueDir>/briefs/<id>.md`) inlines the rules file (`writerRules` for writers, `lensRules` for
lenses), so a child on another machine gets the whole text; a lens brief names the exact header line, with the
reviewer's tag. The items have no `readyWhen`, but each checks its pull request again when it starts: one that
moved, closed, became a draft or got a hands-off label since the sweep does not start (the next sweep cancels it).
When `autostep.repository` is not the config's `repo`, each item also gets `"repo": "<autostep.repository>"`: it is
placed, checked and started as an item of that repository (its parent, `autostep.parentThreadId`, should be a
`parents` entry with that `repo`: else a machine without `environmentId` starts none of them, and when no allowed
linked machine has a project for that repository either, the log says so once while it lasts, `autostep: <machine>
starts none of the <repo> items`), and it keeps reading that repository if autostep is turned off later.

- **Work by hand still goes first:** a pull request with other work in flight waits: a queue or backlog item, a
  start without a clear answer, or a live child naming it by its `pr`/`prs`, `readyWhen` (not `pr-merged`) or
  `autostep` field, any `#<n>`, `PR <n>` or `pull/<n>` in its title, or a number segment of its id (`w-fix-<n>`,
  `rebase-<n>-<head7>`); a `lens-watch` file holds that pull request's lens steps. A title's `owner/name#<n>` is
  another repository's (and names none of these) only when the filler knows that repository: the config's or
  autostep's, a `parents` or machine `projects` repository, or an item's `repo`; any other `word/word#<n>` still
  names `#<n>`. A later step of the same head
  waits while an earlier one runs.
- **A reviewer that never reports:** a lens item whose child finished, failed or was dropped, and whose pair T3
  still asks for a whole sweep later, is queued once more as `<id>-again`; after that the filler stops for that
  pair and says so (a person looks). The label never comes on a head that lacks a required report.
- **Cancelled:** a queued (not yet starting) autostep item moves to `cancelledDir` (default `cancelled/` next to
  the queue; another mount works too) when its pull request's head moved, or it was closed, made a draft or
  labelled hands-off. Its step is then forgotten, so it is queued again if it is wanted later. A sweep cut short
  (`cut`) cancels nothing for the pull requests it did not reach. A child already running for a moved head is not
  stopped: the log says once that its result is stale.

```json
"autostep": {
  "enabled": true,
  "everyMinutes": 5,
  "repository": "owner/repo",
  "configPath": ".github/fork-pr-queue.json",
  "writerRules": "/abs/path/writer-rules.md",
  "lensRules": "/abs/path/lens-rules.md",
  "reviewers": {
    "critical": [
      { "tag": "opus", "model": "claude-opus-5-5", "effort": "high" },
      { "tag": "neon", "account": "antigravity", "model": "gemini-4-neon", "effort": "high", "machines": ["main"] }
    ]
  },
  "writer": { "model": "claude-opus-5-5", "effort": "high" },
  "priority": { "fix": 2, "fixRound": 2, "rebase": 2, "lens": 1 },
  "labels": { "ready": "fork:merge-ready", "blocked": "fork:merge-blocked", "skip": ["do-not-touch"] }
}
```

`configPath` (default `.github/fork-pr-queue.json`), `labels` and each weight's reviewer tags always go to T3,
and `rerunGraceMinutes` when set. `labels.skip` adds to `do-not-touch`, never drops it. A reviewer or `writer` may
name `account`, `model`, `effort` and `machines` like a queue item; `reviewers.<weight>` replaces that weight's
list. The done steps, and when each lens item was first seen settled, are in `stateDir/autostep.json` (written
after each pull request, so a run stopped half-way keeps what it did; a label added but not written down is seen
on GitHub next sweep, and a lost or broken file starts again empty without queueing twice).

## Backlog

`<backlogDir>/<id>.json` (default: `backlog/` next to the queue folder): standing items in the queue's format, plus

- `repeat`: minutes. A repeating item stays in the folder and runs again: each run gets the id `<id>.r<n>`
  (its record `started/<id>.r<n>.json`), and a new run starts only when the last one is no longer live in T3 and
  `repeat` minutes have passed since it started. A last run started under another parent (before a handover) is
  looked up under that parent, also when that thread is gone or archived (T3 still lists its children). Only the newest 5
  run records per item are kept in `started/`. Without `repeat` the item is a one-off: it moves to
  `started/<id>.json` like a queue item.
- `expires`: an ISO UTC time; after it the item is not started (logged once, kept: delete it).
- `pick`: `"issues"`, see [Focus and areas](#focus-and-areas).

Queue items always go first: the backlog only fills the slots that are still free after every ready queue item
that fits was started. A ready queue item that a machine backs off for (after a refusal: 1 to 15 minutes) keeps
one slot there from the backlog meanwhile ("keeping a slot on X for Y"), but only after a refusal that clears on
its own (`parent_not_active`, `provider_unavailable`, `thread_not_sendable`, `request_rejected`) or an unclear
answer. One refused for a reason about the item itself (`model_unavailable`, `capability_denied`,
`invalid_request`, ...) keeps none ("not keeping a slot on X for Y", logged once): fix or remove it. One refused
for an account's usage (`usage_pacing_hold`, in this run or an earlier one) keeps none either. Within the backlog the order is the queue's (priority, then age). The same machine,
account, usage and capacity rules apply, with the same request ids, markers and atomic move. A backlog item with
the same id as a queue item is refused, and so is a repeating item when another queue or backlog item is named
like its runs (`<id>.r<digits>`): the two would share one `started/` record. Lens items never come from the
backlog.

## Workflow push (`canPushWorkflows`)

GitHub refuses a push that changes `.github/workflows/` from a token without the `workflow` scope (classic) or the
"Workflows: write" permission (fine-grained). Each machine's answer is measured, never listed by hand, and an answer
nobody measured counts as "cannot".

- **This machine:** its record in `<stateDir>/capabilities.json`, `{canPushWorkflows: true | false | null, how,
  token, at}`. `token` is a fingerprint (`sha256:` and 12 hex digits of the token's hash), never the token; nothing
  prints or stores the token. The token measured is the one `git push` uses: git's own credential helpers for
  `https://github.com/<repo>.git` (`git credential fill`, never a prompt), as a writer's push asks them, so a host
  whose git pushes with a GitHub App token ([gh-apps](../gh-apps/README.md) `--git-credential`) or a stored token is
  measured with that, not with gh's login. When that token is gh's too, a classic token answers from its
  `X-OAuth-Scopes` (`gh api -i /`). Otherwise (a fine-grained token without that header, or git pushing with
  another credential than gh's) it gets the push probe, pushed with git's own credentials: one root commit that adds only `.github/workflows/probe.yml` (a
  workflow that runs only by hand, so its push starts no run) goes to `refs/heads/probe/workflows-<machine>` and is
  deleted at once. Pushed: yes; refused for the workflow permission: no; anything else (no network, no access):
  unknown. The record is kept 6 hours (10 minutes while unknown) and measured again at once when git's credential
  is another token (another fingerprint), or after a push from it was refused (`refusedAt`: a writer's recovery
  branch, see [Refused pushes](#refused-pushes-recovery-branches), or a `slot-filler restore` push refused for the
  workflow permission). `slot-filler probe-workflows` measures a yes or no again once it is 5 hours old, so a timer
  tick just before the 6-hour age never drops the label.
- **A linked machine:** the placement label `github-scope:workflow` its T3 reports. Its `factsCommand` (see
  [placement-facts](../placement-facts/README.md)) prints it with one line: `slot-filler probe-workflows --label`.
  That needs only a config with `stateDir` (and `repo`) there, prints `github-token:<fingerprint>`, and adds
  `github-scope:workflow` while that machine's record says yes for that same token and is kept (under 6 hours old,
  no newer refused push). It measures nothing (a facts read must answer within 5 seconds), so run
  `slot-filler probe-workflows` on that machine from its timer, at least hourly (it measures again past 5 hours, so
  the label stays up; a record past its 6-hour age drops the label until it is measured again; a fine-grained token keeps its fingerprint when its workflow
  permission is taken away, so only a new measurement sees that): one line, exit 0 when it can, 1 when not or
  unknown.
- **The machine list:** `slot-filler status` shows each machine's answer: `workflow push yes (push probe, token
  sha256:…, measured …)` here (from the record, measuring nothing), `workflow push no (its facts)` on a linked one.

## Bundle delivery

With `"delivery": "bundle"`, the parent publishes the work. The filler chooses the instructions at launch, including
for already queued items. A retry of an uncertain start reuses the saved prompt verbatim. These instructions do
not revoke permissions. Upgrade every filler reading the queue. Timers predating the field can still ask for a push.

- **On the parent's machine**, the writer reports the checkout path, branch and head SHA. Fetch the branch with
  `git fetch "$checkout" "refs/heads/$branch"`, check `git rev-parse FETCH_HEAD` against the reported head and
  keep it on a review branch. Confirm the final fetch before the writer removes its checkout.
- **On a linked machine**, the writer sends a cumulative Git bundle after the first commit and each larger step.
  Intermediate copies and final copies over 20,000 base64 characters travel as binary attachments. Only a small
  final copy can go inline. Both servers need [linked attachment support](https://github.com/scuttletoby/t3code/pull/2827).
  Only an older server without that support calls for a base64 message instead (120,000 characters total).
  If delivery fails, the writer keeps the checkout and reports the error.

Each copy names the base and head SHAs, file name and bundle SHA-256. A repeated head needs no second copy.
If the writer stops, use the latest complete copy alone. Before the first commit there is no bundle to recover.

In a checkout containing the reported base, save just the base64 as `work.b64` and decode it with the first
command below. For an attachment, save the file as `work.bundle` and skip that command. Replace the three
placeholders with the reported values. Use an unused branch name for the restored commits.

```sh
set -e
python3 -m base64 -d < work.b64 > work.bundle
base=REPORTED_BASE_SHA
head=REPORTED_HEAD_SHA
digest=REPORTED_BUNDLE_SHA256
printf '%s  work.bundle\n' "$digest" | shasum -a 256 -c -
git bundle verify work.bundle
git fetch ./work.bundle HEAD
test "$(git rev-parse FETCH_HEAD)" = "$head"
git merge-base --is-ancestor "$base" "$head"
git branch review-bundle "$head"
git diff "$base" review-bundle
```

The parent can now review and publish that branch. `slot-filler restore` is only for refused pushes.

## Refused pushes (recovery branches)

Nobody can reach a linked machine's disk (no ssh to it by design), so a writer's work that is only there is lost when
its push is refused. With push delivery, an inline writer's task ends with a "Push safety" part:

- push the branch early and often (after the first commit and after each fix), not only at the end;
- when a push is refused, run the shell lines it gives (`RECOVERY_SH` in `bin/slot-filler`) in the checkout. They
  bundle the branch's commits that origin lacks (`git bundle create … --not --remotes=origin`) and push a root commit
  holding only `recovery/<branch>.bundle` to `recovery/<item id>`. It touches no workflow path, so the same token
  can push it. The push is `--force-with-lease` on the value just read, on that item's own branch only;
- if that push is refused too, send the bundle to the parent thread as a T3 attachment;
- the final report says where the work is.

While a push writer started on a linked machine in the last 24 hours (its `started/` record), each run lists GitHub's
`recovery/*` branches (`gh api repos/<repo>/git/matching-refs/…`, one call). For one that
belongs to an item in `started/` without bundle delivery, it marks the machine's record `refusedAt` and tells
the item's parent once per branch tip. A message T3 did not accept is sent again on the next run.
This machine is then measured again before its next workflow item. A linked machine takes no workflow item
for 6 hours while its facts name the same token (`refusedToken`). Branches without a started item are left alone.

To put the work back, on a machine that can push it, in a checkout of the repo:

```
slot-filler restore <item id> [--repo-dir DIR]
```

It fetches the branch, checks each bundle (`git bundle verify`), and pushes the item's own branch only: the one the
recovery commit names (`slot-filler recovery of <branch> (<item id>)`, written by the recovery lines). It never
forces: a branch that moved on meanwhile is reported and left to a person. Any other branch a bundle holds is
refused and not pushed, and so is the repo's default branch even when the commit names it (a writer that committed
on `main` gets its work reviewed by a person, not fast-forwarded). Then it deletes the recovery branch. Exit 0 the
item's branch pushed, 1 not (the reason printed, the recovery branch kept). A bundle that also held another branch:
exit 0, and the last line names the branch pushed, the ones not pushed, and the recovery branch kept for a person. `restore` needs no config. The work is also kept in the
checkout as `refs/recovered/<branch>`, replaced by a later restore of the same branch.

## Retired

Waiting work never piles up. Each run moves to the retired folder (`retire.dir`, default `retired/` next to the
queue folder) every waiting item that can never start, marked with `retiredReason`, `retiredAt` and `retiredFrom`:

- a queue item whose `readyWhen` PR is closed (or merged, while it waits for CI: `pr-green`, `pr-red`), from the
  PR read the run makes anyway; its parent is told once;
- a queue item that waited (not ready) longer than `retire.afterDays` (7; `0` or `null`: never), counted from its
  file's time or from its `retiredAt` when it was moved back;
- an item in `held/` (outside the focus) or in a parked folder (`retire.dirs`: folders where people hold items by
  hand; nothing starts from them) whose `readyWhen` PR, or a lens-watch file's `pr`, is closed or merged that way;
  in a parked folder also one older than `retire.afterDays`, except a standing `repeat` item. These PR states come
  from one `gh pr list --state closed` per repository, kept 15 minutes in `state/closed-prs.json`;
- a nightly audit lens of a night the audit replaced, which the open night does not keep, once a later night covers
  every change it was to read (`common/daytime_review.py`, `replaced`). Its parent is not told: nothing is left to do.
  One whose changes no later night covers stays, and its parent is told which.

A moved head is not retired (it may come back): its parent is told, as before. To queue a retired item again, move it
back with another `readyWhen`. The move is safe to repeat: the copy is written first, then the source goes; a run that
stops between the two finds its own copy next time and writes over it, never a second one, and another item's file of
the same name is never written over (`<id>.2.json`). The retired folder itself, the queue, started/ and the backlog are
never swept.

## Offline machines

A run skips a machine, asking nothing there, when it is parked by hand (`"offline": true` in its entry), when T3
lists its link as `unreachable` or `expired`, or when an in-flight start still names a machine that is gone from
`machines`. Its in-flight starts stay put and are never started on another machine meanwhile; when it is back, the
first run asks there again with the same request id, which finds a start that happened. The log has one line when
a machine goes offline (`<machine> offline: <why>; ...`) and one when it comes back (`<machine> back online`),
kept in `stateDir/offline.json`. An offline machine counts no free slots: it is left out of the idle alarm, and
`slot-filler status` prints it as offline. A T3 without the links route is logged once ("link status unknown"),
and every machine is then asked as before.

## Run cap

Bundle writers neither wait for nor reserve hosted jobs. This cap applies to writers that push.

A writer's pushes start CI runs, and GitHub blocks a repository's Actions when it uses too much hosted compute
(#1858: the fork was blocked at about 400 hosted jobs an hour). So a ready writer item starts only while the item's
repository (its `repo`, else the config's) started fewer than `runCap.maxHostedJobsPer10Minutes` (default 80)
**GitHub-hosted jobs** in the last 10 minutes and fewer than `runCap.maxHostedJobsPerHour` (default 320) in the last
hour (#2438). Only a job a GitHub-hosted runner took counts: a job on a self-hosted runner, a skipped one and one
cancelled before a runner took it do not, so a repository whose heavy CI runs on its own runners is held only by its
hosted jobs. Every workflow and every event counts, also runs the filler did not cause; a re-run counts again. Each
writer of that repository started in the last 10 minutes takes `runCap.hostedJobsPerWriter` (default 10: a pull
request's Fork tests run is about 9 hosted jobs) more from that room, as it pushes only later. The count
(`common/hosted_jobs.py`, shared with schedule-kick and catch-up-rebase) is made once per repository a pass, only once a
writer is ready and a machine has room for it: the runs created in the last hour, and the jobs of each run its cache
(`hosted-jobs-<owner>--<name>.json` in the state folder) does not hold as finished; a count younger than 2 minutes
is answered from the cache, and through gh-cache an unchanged page costs no quota. The filler reads jobs for up
to four runs at a time, then applies the same cap after all reads finish. `maxRunsPer10Minutes` and
`maxRunsPerHour` (the run counts before #2438) are no longer read; a config that has them still loads. A held item
waits, logged as "the run cap holds writer starts: ...", and starts on a later pass. Lenses and other kinds push
nothing and never wait for it. `slot-filler status` prints the config repository's counts and whether writers start.

A hold is never endless. A writer held for `runCap.maxHoldMinutes` (default 30) starts although the cap is reached, at
most one every 5 minutes, the one held longest first (also before a higher priority; queue items still go before the
backlog).
The log says "start of ... sent although the run cap is reached", with the counts and how long it was held, and
`slot-filler status` prints how many writers are held, for how long the oldest is, and the last one sent this way.

`schedule-kick`'s `heads` entries have the same caps and defaults (`hostedJobsPerRun` for a dispatch; the defaults and
why live in `common/hosted_jobs.py`), and `catch-up-rebase` reads this same `runCap` object for its pushes (#1914): one
setting for both. GitHub does not publish its limit, so the caps are a margin, not a guarantee.

To count jobs from a separate GitHub App budget, set the top-level `"hostedJobsGhAs": ["example/app"]`
for repositories with [gh-apps](../gh-apps/README.md) installed and Actions read permission. The filler calls
`/usr/local/bin/gh-as --repo OWNER/NAME gh api ...` for the runs and jobs of those repositories only. All other
operations and unlisted repositories keep the configured `gh`. An App failure never falls back to the user login.
A complete count, including zero, is valid for two minutes from the start of the read. An error never extends it.

If a refresh fails, the filler can use the last complete count for up to five minutes from the original read,
including the normal two-minute cache window. It keeps both totals, reserves any higher usage already seen,
and subtracts the last ten minutes of writer starts, uncertain starts and starts in this pass. A new writer
must fit in full under both caps. Starts outside the filler may still be invisible during that window.

With no such count, writers for that repository wait. The log reports a failed count once per repository
when the decision changes. `status` shows the error and any fallback deadline. The [idle alarm](#idle-alarm)
still tells the parent when machines stand idle for it. The longest hold still applies in either case (#2438).

## Usage reserve mode

The usage guard's `reserve` config ([agent-guards](../agent-guards/README.md#usage-reserve-mode), read through
`usage.guardConfig`, or `usage.reserve` here) applies to the queue as well. While a configured account's weekly window
is at or above its reserve line, an item starts only when it is important:

- `"important": {"kind": "red-main", "reason": "main CI red since run 12345678"}`, checked like the guard's
  `[important:<kind>] <reason>` line (a configured kind, a long enough reason, the kind's evidence); `add` refuses
  one that would not count; or
- it names its pull request (`pr`: lenses, fix rounds, rebases), GitHub says that PR is open, and `open-pr` is a
  kind.

An item whose parent thread's project is exempt (the guard's `reserve.exemptProjects`: the parent's repository, its
`repo` in `parents`, else the config's, is one of a project's `repos`; the child runs in its parent's project) starts
as if reserve mode were off, logged in the reserve log as `"kind": "exempt-project"`.

Every other item stays in the queue or backlog, logged once as `waiting <id>: reserve mode: <account> at X% left; ...;
kept`. It counts as waiting work, so there is no idle alarm, and its issues are not claimed. It starts on the first run
after the window resets. The reading is taken once per run and judged as in the guard (a missing or corrupt reading,
or an old one close to the line, counts as reserve mode with the usage unknown), and so does a guard config that
cannot be read. An important item that starts in
reserve mode is logged in the guard's reserve log (`"tool": "slot-filler"`). A start already in flight (its marker)
is finished, not held.

## Idle alarm

A machine is idle on a run when it has a free agent slot, its capacity check passes, at least one account
(`defaults.account`, or `claudeAgent`) passes the usage rules there, and no ready queue or backlog item fits it (a
ready item that waits only for an account's usage does not count as idle; nor do the leftover lens or other slots of a
machine whose writer slots are all taken while writers wait for it). An item that is queued but not ready (its `readyWhen` is not met yet, or its start is stopped) is work
too, as a ready one of its kind is: no alarm for the machines it may run on. A writer held because its repository's
runs could not be counted ([Run cap](#run-cap)) is no work: the machines it had room on count as idle, in a new streak,
and the message says "the run cap holds writer starts: ..." with the error. An item that can never start is no work:
its PR closed without a merge, or merged while it waits for CI, or its pinned head moved. Its parent is told ([Told
once](#told-once)). After `idleAlarm.passes` (3) idle runs in a row, the filler sends the parent one message through
`POST /api/fork/delegate/notify`: "[slot filler] slots idle: `<machine>` `<free>/<max>` agents (`<free>/<max>` writers)
free since T; ...; queue+backlog empty for those machines." When queued items sit in `queue/` that the filler will not
start (refused, dead, missing lens format, or settled/gone parent), the message never says "queue+backlog empty" — it
names the blocked items and why (and `state/blocked.json` keeps them for `catch-up-rebase`). When a repeating backlog
item only waits for its gap or its
last run, the message says so instead ("nothing else ready for those machines (repeats waiting below)") and lists them
last ("Repeats waiting: backlog/<id>.json repeats every N min, next after T."). The message is at most 1500 chars, in
the order a person acts on it: the idle machines and what to do first, then the stopped markers on other machines ("N
stopped (a person looks): ..."; each one named is whole, the rest are counted: `slot-filler status` lists them all),
then the waiting repeats, which are cut first. Room is kept for the first repeat, so "below" is said only when one is
shown whole; when even that does not fit, the message says "N repeating items wait, cut here: the slot filler log names
them" instead. It sends one alarm per idle streak of a machine (a busy run, or full slots, ends the streak and restarts
the count), and two alarms are at least `idleAlarm.everyMinutes` (15) apart. Every alarm is logged, delivered or not
("idle alarm NOT delivered (...)": a T3 without the notify route, or no slot to wake the parent); one that nobody got
is tried again after `everyMinutes`. `"idleAlarm": {"enabled": false}` turns it off. The state is in
`stateDir/idle.json`. `idleAlarm.to` (a list of thread ids, default: the config's `parentThreadId`) names who gets it;
one that is settled by hand or gone is skipped ("idle alarm NOT sent to X: ...").

`slot-filler status` (read only) prints each machine's live agents and writers from T3, its free slots, the
queue, backlog and in-flight counts, and an `idle:` line per idle machine (free slots, since when, the runs counted,
the last alarm). It exits 1 when T3 does not answer (the rest is still printed).

### Told once

Three things the filler cannot clear itself are sent to the parent in the run that sees them, one message each: a new
stopped marker (a start whose retry was refused `bad_request`, or the malformed marker of an item that left the queue,
[below](#the-state-question)), to its item's parent; a
PR past `fixRed.maxRuns`, once per red head; and an item that can never start (see [Idle alarm](#idle-alarm)), to its
parent, unless autostep queued it and is on (its next sweep cancels it). The item stays queued. When that parent is
settled or gone, the config's `parentThreadId` gets it. The request ids T3 took are in `stateDir/told.json`, so a
message is never sent again; one T3 did not take is logged once ("NOT delivered to ...") and tried again each run.
An item a ready check refuses (a daytime review, a lens of a closed PR, a round past the cap) is told the same way, but
all of one run's new refusals reach a parent as one message: how many, the item ids, and each reason once.

## Wake (`run --if-due`)

`slot-filler run --if-due` is the form for the timer and the path unit. It ends at once, asking neither T3 nor GitHub
and writing nothing, unless one of these holds:

- **Something changed** since its last finished run: a queue, backlog or lens-watch file, a hold file (made, changed or
  removed), a start marker (a person deletes a stopped one), the config, or a file in `wake.files`. Name T3's
  `<T3 home>/userdata/agent-ended.json` there, so a freed slot is a change.
- **A known time came:** a hold ends, a backoff ends, a repeating backlog item is due, the claim of a cancelled item
  ends, autostep's next sweep.
- **The gap is over:** `wake.waitSeconds` (60) while something waits (a queue item, a start without an answer that is
  not stopped, an item the backlog could start, an idle streak still being counted), since GitHub's checks and freed
  memory send no event; `wake.reconcileSeconds` (300) while nothing does, which finds whatever an event missed.

The last finished run is in `stateDir/wake.json`, and `slot-filler status` prints the next time. A run that stopped
half-way, or that T3 did not answer, leaves no record, so the next tick runs. So does a missing or broken file, one
from the future (the clock was set back), and a change made while the run was going. Plain `slot-filler run` always
runs, as before, and removes the file, so `status` shows no next run for it. With `idleAlarm.passes` 3 an idle alarm
comes after about three minutes instead of 45 seconds.

## Config

`--config` (default `~/.config/slot-filler/config.json`, or `$SLOT_FILLER_CONFIG`):

```json
{
  "queueDir": "~/queue",
  "backlogDir": "~/backlog",
  "idleAlarm": { "enabled": true, "passes": 3, "everyMinutes": 15 },
  "retire": { "afterDays": 7, "dirs": ["~/held"] },
  "stateDir": "~/.local/state/slot-filler",
  "log": "~/.local/state/slot-filler/filler.log",
  "parentThreadId": "<orchestrator thread id>",
  "parents": [{ "id": "<sub-orchestrator thread id>", "name": "reviews" }],
  "environmentId": "<this T3's environment id (optional)>",
  "server": { "url": "http://127.0.0.1:3773", "tokenFile": "~/.config/slot-filler/token" },
  "repo": "owner/repo",
  "ciCheck": "fork-ci-result",
  "lensRules": "/abs/path/lens-rules.md",
  "briefTemplates": "/abs/path/to/the/project/checkout/.t3code/briefs",
  "lensPostFormat": { "owner/repo": "/abs/path/to/the/project/lens-post-format.md" },
  "defaults": {
    "account": "claudeAgent",
    "model": "claude-opus-5-5",
    "effort": "high",
    "effortOptionIds": { "antigravity": "thought_level" }
  },
  "usage": { "guardConfig": "~/.config/usage-guard/config.json" },
  "unknownKindCountsAs": "writer",
  "machines": {
    "main": {
      "capacity": {
        "writer": { "command": ["t3-capacity", "3072"] },
        "default": {
          "command": ["t3-capacity", "--long", "1024"],
          "free": { "availableMb": 1024, "swapfreeMb": 1024 }
        }
      }
    },
    "spare": {
      "environmentId": "<linked environment id>",
      "accounts": { "claudeAgent_second": "claudeAgent", "antigravity": null },
      "kinds": ["lens", "other"],
      "inlinePreamble": {
        "lens": "/abs/path/remote-lens-rules.md",
        "default": "/abs/path/remote-rules.md"
      }
    },
    "wsl": {
      "environmentId": "<linked environment id>",
      "projectId": "<that machine's project id>",
      "memoryFloorMb": 2048,
      "diskFloor": { "mount": "/work", "oneAgentMb": 4096, "stopMb": 2048 }
    },
    "mac": {
      "environmentId": "<linked environment id>",
      "projectId": "<that machine's project id>",
      "maxAgents": 2
    }
  },
  "memory": { "floorMb": 1024, "settleSeconds": 120, "costMb": { "writer": 1536, "light": 322 } },
  "runCap": {
    "maxHostedJobsPer10Minutes": 80,
    "maxHostedJobsPerHour": 320,
    "hostedJobsPerWriter": 10,
    "maxHoldMinutes": 30
  },
  "wake": {
    "files": ["<T3 home>/userdata/agent-ended.json"],
    "waitSeconds": 60,
    "reconcileSeconds": 300
  },
  "areas": { "ci": { "paths": [".github/**"], "labels": ["area:ci"] } },
  "focus": [],
  "writerBatch": { "maxIssues": 8, "maxPicks": 2, "skipLabels": [] },
  "lensBatch": { "maxPrs": 5 }
}
```

To show work on an issue before a pull request opens, set a top-level
`"issueLabel": { "owner/repo": "status:in-progress" }` and give the queue item an explicit `"issue": 42`.
Create the label in that repository first. Only listed repositories participate (the item's `repo` or the
config's default). Leaving out the setting turns off both adding and removing labels. A `pr` alone never
selects an issue.

After placement, the filler uses its signed-in `gh` account to label open issues with confirmed starts.
It leaves existing labels alone. It records ownership in `<stateDir>/issue-labels.json` and removes its
label once T3 confirms the last task ended, even if the issue has since closed. A requeued item counts
again when it starts. GitHub errors are logged and retried on later passes. A lost add response or a stop
before ownership was saved can leave a label for manual cleanup. To turn this off cleanly, let the jobs
finish and the filler run once more before removing the setting.

A queue item for a linked machine names it:

```json
{
  "id": "fix-login-43",
  "ownerChoices": { "type": "none", "reason": "Restore the existing retry behavior." },
  "title": "Fix the login retry on Windows",
  "kind": "writer",
  "brief": "/abs/path/brief.md",
  "machines": ["wsl", "mac"],
  "account": ["claudeAgent"]
}
```

**Writers on a linked machine get their own worktree.** Every child there starts in that machine's one project
checkout, so two writers sharing it switch branches under each other's edits. A writer started there asks T3 for
`"isolation": "worktree"` unless its item names an `isolation` itself (an explicit `"shared"` is the owner's choice):
T3 there makes the child a worktree from the project's default branch on its remote, or, with placement on here, from
the parent's pushed commit (refused `parent_not_pushed` while it is not pushed; the item backs off and tries again).
A machine with `worktreeIsolation: false` takes no such writer (`<name> has no worktree isolation`). The worktree
belongs to the child thread there, so that machine's own worktree cleanup removes it (Settings, Worktrees, Cleanup:
merged pull requests, days settled or inactive; a worktree with local changes is kept). A retry sends the same
request id, so T3 there replays the first launch and its worktree, never a second one; a start left over from before
this rule keeps the shared checkout it started in. Lenses and other kinds still run in the project's checkout.

- A machine without `environmentId` is the server's own machine.
- `maxAgents`, `maxWriters` (optional, whole numbers): a count cap, an owner setting only. Without them there is
  none and memory decides ([Placement by memory](#placement-by-memory)). With `maxAgents`, a start also needs a free
  count slot (`maxWriters`, default `maxAgents`, for writers); memory is still checked when it can be read.
- Add `"maxAgentsPerAccount": {"example": 2}` at the top level to let the filler start up to two agents
  on the provider instance `example` across projects, parents and machines. Use the instance id after the
  machine's `accounts` mapping. Use the same id wherever a subscription is shared. Each limit is a whole
  number of zero or more. Zero blocks new starts. Omitted accounts have no limit.
  - The filler checks the timed hold first, then the account limit, then usage. This applies to every queued
    or backlog item, including automatic jobs. An account list or model tier tries the next allowed instance.
    Otherwise the job waits for a place in the usual priority order. `slot-filler status` shows live and
    in-flight counts. A usage reset leaves both counts intact.
  - With limits set, the existing default parent read requests `accountAgents=1`. T3 counts active local
    threads using its slot gate's rules and includes live app-owned children under every parent, including
    linked children and manual starts. A local child with an active run counts once. Older servers only
    expose the children of parents the filler knows, and the filler logs that narrower scope. Work started
    independently on a different server is invisible here. The limit controls this filler's starts only.
  - An unanswered start takes a place until reconciled by request id. For a linked machine marked offline,
    its reported work and unresolved starts keep their places for 15 minutes from the first offline pass.
    After that the other machines can use those places. A job stays pinned to its original machine, and
    counts again when it returns. A long network partition can therefore temporarily put an account over
    its limit. The filler waits for places to free up and leaves running work alone.
- `memoryFloorMb` (optional): this machine's safety floor instead of `memory.floorMb`.
- `diskFloor` (optional) protects the volume holding this machine's worktrees. Set `mount` to the exact mount point
  reported in `t3_environment_read` under `hostResources.disks` (for example `/work` or the Windows drive root
  `"D:\\"` in JSON). Locally the filler checks that mount directly. Update it if you move the worktrees.
  Set both floors in whole MiB with `0 < stopMb < oneAgentMb`. Below `oneAgentMb` only one agent may run at a
  time. Below `stopMb` no agent starts. Running agents always continue. At either floor the less restrictive rule
  applies. The parent gets one message when the limit changes, including recovery.
  A missing mount, unreadable sample, missing timestamp or linked reading older than 120 seconds or more than 60
  seconds ahead holds starts. This includes an older server without per-mount readings. `status` shows the reason
  and both floors. Without `diskFloor`, placement ignores disk space.
- `host` (optional): a name for the computer this machine runs on, the same for each machine of the config on it (two
  WSL systems, a VM and its host). Starts count against the shared memory. When the filler knows which machine reads
  the whole computer (see below), starts there count against the computer's memory only, outside the guest's budget.
  `hosts` (optional, top level) `{"<host>": {"maxAgents": N, "maxWriters": N}}` caps them together, beside each
  machine's own caps. The linked machine's T3 checks its own model policy, usage pacing and slot gate again when the
  start arrives; it does not know `hosts`, which only this filler applies.
- `hosts.<host>.inUse` (optional): `{"file": "<absolute or ~/ path>", "lightAgents": false, "alsoStartWhen": []}`, the
  record that [pc-in-use](../pc-in-use/README.md) keeps for a computer its people also play on. Unless it says `free`, no
  writer and no item with a `capacityMb` above a light start's begins on any machine of that host; other items only with
  `lightAgents: true`. `alsoStartWhen` lists the states that take starts as `free` does: `"settling"` (a game closed
  less than 2 minutes ago), `"unknown"` (no record, an old or a broken one), or both. `in use` never does. It is read again right before each start. A start
  there without a clear answer is only looked up meanwhile, and asked again once the computer is free. Running agents
  go on. `status` prints the state and why.
- `hosts.<host>.roomFloorMb` (optional): the MB `make-room` frees there ([Make room](#make-room)).
  `hosts.<host>.memoryOf` (optional): the machine of that host whose T3 reads the whole computer's memory, for a PC with
  WSL the one on the Windows side. Without it `make-room` takes the one with the most memory, and all of them must
  answer. Starts in the distro check it too ([Placement by memory](#placement-by-memory)).
- `offline: true` parks a machine: nothing is asked there and its in-flight starts wait (see
  [Offline machines](#offline-machines)). Use it instead of removing the machine while starts still name it.
- `projects` (a linked machine only): `{"owner/name": "<that machine's project id>"}`, the project with each
  repository's checkout there (`t3_project_list` with its `environmentId` lists them). An item runs there in the
  project of its `repo`, sent as `target.projectId`, and a machine without one for that repository is skipped for
  the item (logged with the item's waiting line), never given another project. On the server's own machine a child
  runs in its parent thread's project, so `projects` is refused there (set `parents[].repo`).
- `projectId`: the project of the config's `repo` there (as if listed in `projects`), sent only for an item of
  that repository (on the server's own machine too: an item of another repository runs in its parent's project
  with none sent). Without `projects`, a linked machine without it sends none, as before, but only for an item
  whose repository is its parent's: T3 then takes the project there with the parent's repository, or refuses ("No
  project there has this repository"). An item whose parent is another repository's is skipped there ("`north`
  has no project for ..."). With `projects`, the config's repository needs an entry or `projectId`. Check that it
  is that repository's checkout: a `projectId` of another project (an empty scratch project) sends every item of
  the config's repository there.
- `worktreeIsolation` (default: true): whether T3 can give a child its own worktree there. Set it to false for a
  project that is not a git checkout. An item with `"isolation": "worktree"` is refused when it is read (logged
  once, kept) if one of the machines it names, or every machine when it names none, has this false. When it names
  no machines, it runs only where this is true. A linked machine with it false takes no writer (see above).
- `inlineBrief` (default: true when the machine has an `environmentId`): the brief's text goes in the task
  text, since another machine cannot read this machine's files (at most 100,000 characters, else refused). An
  inlined brief that names a file in this machine's own folders (`serverOnlyPaths`: an absolute, `~/`, `$HOME/` or
  `${HOME}/` path, a shell-quoted `"$HOME"/x` too, that is a file here under one of them as written or with its links
  resolved, such as a rules file it says to read; a path is also tried with up to 8 next words after a space, so
  `$HOME/my notes.md` is found) is refused on that machine ("names files
  only this machine has"), and the item goes to the next allowed machine: put that file's text in the brief
  instead. Files every machine has (`/usr/bin/env`, `/bin/sh`), paths that are not files here (a folder to clone
  into) and URLs are fine. The in-flight marker keeps the task text a new start checked (`prompt`), and a start
  asked again from a left-over marker sends that text unchanged, without reading the brief or preamble again (its
  first try may have made the task; the same request id finds it), and still goes only to the marker's machine. So
  an edited brief, or an item queued again with the same id, cannot skip the checks, and a retry is never longer
  than its first try. A marker from before the text was kept is checked as a new start (refused: it stays, with a
  note, and is asked again only there each run). A machine where an item's brief is refused
  does not count that item as waiting work for the idle alarm.
- `inlinePreamble` (`{kind or "default": file}`): a file of this machine whose text goes before an inlined brief
  of that kind, e.g. the rules for a lens on a linked machine (no `t3-capacity` there, where to clone). A missing
  file refuses the start on that machine, logged once; the item is kept.
- `accounts` (`{account: account or null}`): which account an item's account runs as on this machine. An item
  (or `defaults`) that names `claudeAgent_second`, an account only the server has, runs as `claudeAgent` on a
  machine mapping it so; `null` means it never runs there (e.g. a provider not signed in there): that account is
  skipped, and an item with no account left waits with "no account of `<id>` runs on `<machine>`". An account the
  map does not name runs as it is. The map is followed to its end: with `{"A": "B", "B": null}` an item asking
  for A never runs there, and an account mapped to itself ends there; a cycle (`{"A": "B", "B": "A"}`) refuses
  the config ("has a cycle: A -> B -> A"). The usage meter is the mapped account's, and the started record and log
  line name it. A machine where no account of an item runs does not count that item as waiting work for the idle
  alarm.
- `kinds` (default: every kind): the item kinds this machine takes. An item of another kind skips it ("`<machine>`
  takes no `<kind>` items"), and it is not counted as idle for that item.
- `capacity.<kind>` (or `default`): a command that must exit 0, or, with `free`, whose
  `available=NNNMB swapfree=NNNMB` line must show at least those numbers (its exit status is then not used, except
  for a command that takes the MB number, a `t3-capacity` one or `"mbArg": true`: that one answers for the MB it is
  asked, so it must exit 0 too and `free` can only refuse more (#882 S7: one answer with t3-capacity);
  a short `swapfree` does not count while the capacity rule's level there is ok: the line's `level=` (`t3-capacity
  --long`) when it has one, else this machine's own reading, as for `floor`; a machine whose reading shows no swap
  never holds on swap). End the
  command in the kind's MB number (`["t3-capacity", "1536"]`) so an item's larger `capacityMb` can take its place
  (Queue). A `t3-capacity` command's last argument is taken as MB; for another command set `"mbArg": true` (and
  `"mbArg": false` turns it off). Any other trailing number (`--timeout 30`) is never replaced. `free` must be an
  object and its `availableMb` and `swapfreeMb` whole numbers of MB, 0 or more (`1024.0` counts as 1024, as for
  `capacityMb`); anything else (`"1024"`, `"1k"`, `1536.5`, `true`) refuses the config when it loads. A value that
  still is not a whole number when the check runs is not guessed at: the check is not run and the item waits
  ("`<machine>` capacity unreadable (free.availableMb ...)").
- `usage`: `maxUsedPercent` (95), `maxAgeMinutes` (90), `cacheDir` (`~/.t3/caches`), `remoteAccounts`
  `{environmentId: {account: meterName}}`, read from `guardConfig` when given. A machine is skipped for an
  account whose meter (`<cacheDir>/<meter>.json` `usageLimits`) has a window at or above `maxUsedPercent`, or was
  read longer ago than `maxAgeMinutes`, or is missing. Windows scoped to another model family and windows whose
  reset time has passed do not count: the same rules as the usage guard.
  `maxUsedPercentByAccount` `{meterName: percent}` (also from `guardConfig`) gives one meter its own cap in place of
  `maxUsedPercent`; a meter not in it uses `maxUsedPercent`.
- `defaults.effortOptionIds` `{account or provider: optionId}`: the id of the effort option sent for an item that
  starts as that account (or an instance of that provider). Without one, the provider's own id: Claude `effort`,
  Codex `reasoningEffort`, antigravity `thought_level` (another id is dropped). An item named by account only (no
  `provider`) takes the provider of its instance: the machine's `providers` list that names it, else its id
  (`codex`, `codex_*`, `antigravity*`, `claude*`); an instance of no known provider sends `effort` (#2062).
- Hold files: `<stateDir>/holds/<account>.json` `{"until": "<ISO time>", "why": "..."}` holds that account on every
  machine until `until` (the item waits, logged as "out of usage until ... (hold file)"), also an account no meter
  covers (antigravity). An unreadable file, or one without a zoned `until`, holds too (fail closed); a past `until`
  does nothing. The orchestrator writes one when a run reports its quota reached (e.g. a Neon "quota reached").
- `usageFallback` (optional): `{account: {"account", "model", "effort", "kinds", "machines"?}}`. An item of one of
  those `kinds` that names only that account (by `account`, or by `provider` without an `account`) and finds no usage left for it on any
  online machine that could run it starts as the fallback's account, model and effort instead of waiting, on the
  fallback's `machines` when it lists some, else on the item's own; the log says so once ("`<id>` runs as ...").
  No usage left is what stops a start by usage everywhere else: meter full, hold file, a missing or stale reading, the
  wait after a usage refusal. No machine having the account counts too, but an offline machine does not: when only
  offline machines have the account, and no hold file holds it, the item waits for them. The `started/` record keeps
  what the item asked for (`itemAsked`, and `fellBackFrom` names its account), so adding the same item again is still
  "already started". Default:
  `{"antigravity": {"account": "claudeAgent", "model": "claude-opus-5-5", "effort": "high", "kinds": ["lens"]}}`, so
  a Neon review never waits for Neon's week to end, while other Neon work still waits. `{}` turns it off. Tiered
  items (`jobKind`) never fall back here: their tier lists their models.
- `lensPostFormat` (optional): the project's lens post format, a file whose text goes at the end of every `lens`
  item's task (see Lenses above; inline, so a lens on a linked machine needs no file of this one). Either one file
  for every repository, or `{"owner/name": file}` for each project that has one (case ignored); a repository the
  map does not name, and a config without the key, get nothing added, as before. A missing, unreadable or empty
  file keeps the project's lens items queued ("waiting <id>: the lens post format file ... is empty; kept") instead
  of starting a lens whose report would not count; its other items start as usual. The format and the lens names
  are project facts: this fork's file is `fork-kit/review/lens-post-format.md`.
- `dispatchCheck` (optional; `false` turns it off): the check before a `lens` or `writer` item starts and before
  autostep's ready label (fork issue #888). Keys: `issueCheck` (the check run of the pull request body's issue
  check), `headCheck` and `roundCap` (the merge gate's `rounds.max`); each is off (null) unless the config names it.
  They are project facts: set them for every repository at the top, or per repository under `"repos":
  {"owner/name": {...}}` (case ignored; an entry's keys win for that repository only), e.g. `{"repos":
  {"owner/app": {"issueCheck": "Issues named", "roundCap": 2}}}`. T3's own step already caps rounds by each
  project's `rounds.max`. A check run passes as GitHub counts a required check (success, neutral or skipped), the
  same rule before a lens starts and before the label. A lens never starts on a merged or closed pull request (the
  ones its `pr`, `prs`, readyWhen and autostep mark name; a readyWhen `pr-merged` PR is one it waits for, not one it
  reads), nor while `issueCheck` failed on the head (it starts by itself once the check passes). A lens or writer
  whose `round` (an item field; autostep sets it, and lens-watch when its entry has no `maxRounds` of its own) is past
  `roundCap` never starts. The ready label goes on only when `issueCheck` passed on the head, and `headCheck` too when
  it is set: name the gate's check run there (`"head_check"`: every required lens read that head, findings and rounds
  judged by the gate) only in a project that posts one as a check run; where only the merge command judges the head,
  leave it out. Each refusal is told to the item's parent once (per item and reason, per head for a label), never only
  logged, and so is a label that waits for a check with no run on the head at all; a check still running, or GitHub
  unreadable, only waits.
- `nightlyAuditStateDir` (optional, default `~/.local/state/nightly-audit`): the nightly audit's `stateDir`. Before
  every other check, an item that is a review (kind `lens`, role `review`, or a title that is a review round of a
  pull request or a fix of review findings) starts only when its id, title or brief names an item of the audit's
  open night (`na-<project>-<yyyymmdd>-...`, or a replaced night's lens the open night keeps; the audit's
  `state.json` decides, not the clock) or carries the owner's
  own request (`[owner-asked-review] "<the owner's words>" (owner <date>)`): daytime pull requests merge on green
  with no review (owner 12-19; the rule is `fork-kit/common/daytime_review.py`, shared with agent-guards'
  `review-guard`). Any other such item is held, not deleted: its parent is told once, and it starts by itself if a
  night opens that names it ([Retired](#retired): a replaced night's lens goes aside
  instead). No setting turns this off. A filler without `common/daytime_review.py` holds every
  `lens` and `review` item and says so.
- `roleProfiles` (optional): `{"<kind>": "<MCP profile name>"}`. Each child of that kind starts with that profile
  (`narrowMcpProfile` of delegate_task; T3 refuses one wider than the parent's, so it can only take tools away). Set
  `lens` to a read-only profile (GitHub reads and the repository); writers keep theirs. Every lens task also says
  that CI runs the tests, so a lens runs no test suite.
- `serverOnlyPaths` (default: the home folder, `queueDir` and `stateDir`): the folders whose files only this
  machine has, for the inlined-brief check above. A list given here replaces the default; `/` alone is ignored.
  Each entry must be absolute after `~` and `$VAR` are expanded (a relative one is refused when the config loads).
- `runCap` (optional; whole numbers, `maxHostedJobsPer10Minutes` and `maxHostedJobsPerHour` from 1 to 5000,
  `hostedJobsPerWriter` from 1 to 500, `maxHoldMinutes` from 1 to 1440): the [run cap](#run-cap), also read by
  `catch-up-rebase`; each left out keeps its default. `maxRunsPer10Minutes` and `maxRunsPerHour` are accepted and
  ignored (#2438).
- Children the filler did not start count as `unknownKindCountsAs` (default `writer`, the safe side).
- Machine and host slots are counted from the children of every parent the filler knows (see
  [Several parent threads](#several-parent-threads)). Agents of other threads on the same machine are not seen
  here; the server's own slot gate still counts them and refuses a start over its limit.

## Codex queue items

Set `"provider": "codex"` on a queue or backlog item to use that machine's
`machines.<name>.providers.codex` instance. Supply `model` and `effort` to choose a model and reasoning
effort, or omit either to let T3 select it. A machine without a Codex mapping is skipped for that item.
Items with no `provider` use the existing account selection; one that names a Codex account there reads that
account's meter as well.

An item with a `provider` (any of them) and its own `account` runs only as the accounts it names, in that order,
each through the machine's `accounts` map. A named account counts on a machine only when the machine's `providers`
list for that provider has it (without a `claude` list: when its id starts with `claude`), so another provider's
account never starts. When every named account is full or not there, the item waits and the log says why; it never
moves to an account it did not name. Without an `account` of its own it uses the machine's list: `defaults.account`
does not count.

```json
{
  "id": "fix-login",
  "ownerChoices": { "type": "none", "reason": "Restore the existing retry behavior." },
  "title": "Fix the login retry",
  "kind": "writer",
  "brief": "/abs/path/brief.md",
  "provider": "codex",
  "model": "<codex model id>",
  "effort": "high"
}
```

Add these fields to the local filler config and replace the example instance IDs with the IDs for those
environments. Keep the rest of each machine's config.

```json
{
  "machines": {
    "local": { "providers": { "codex": "codex_local_example" } },
    "linked": {
      "environmentId": "<linked environment id>",
      "providers": { "codex": "codex_linked_example" }
    }
  },
  "usage": { "guardConfig": "~/.config/usage-guard/config.json" }
}
```

The [usage guard config](../agent-guards/README.md#usage-guard) supplies `unsupportedCooldownHours` (4 by
default), the local meter and database paths, and `remoteCodexUsage` for linked environments. The same
fields can be set directly in the filler's `usage` object. When the instance's cache reports unsupported
usage with no windows, a typed usage-limit failure on that instance holds new starts until the cooldown
expires. The cooldown uses the failed run's completion time and works without a reported reset time.

When several machines use one Codex account, the newest valid reading of that account decides on all of them, full
or free: T3 does not read an idle Codex account again by itself, so one machine can keep a reading from before a
reset. Each pass asks this machine and every `remoteCodexUsage` reader once. Machines share an account only when
both cache files name the same email and workspace; the reader sends a hash of them, never the email. Everything
else keeps the machine's own answer: an unknown account, a missing, corrupt or future-dated reading (a hold), a
reader that does not answer, and an installed `t3_codex_usage.py` from before this rule. The filler stores nothing
for this, so a run that repeats or stops half-way reads again. The usage guard still uses each machine's own answer.

Linked Codex and Antigravity commands have five seconds to answer. A failed read holds the start and reports
elapsed time and the cause. For nonzero exits, the filler recognizes common errors on the last stderr line and
redacts other text. It also logs successful commands that take at least two seconds.

The Codex reader writes `usage-stage <stage> <elapsed-ms>` to stderr before each step, starting at Python script
entry. Keep stderr separate from the JSON on stdout. The filler reports the last stage reached and the slowest
completed step. For example, `reader 80 ms to query` means the query started 80 ms into the script. It gives no
duration for that unfinished query. On a completed read, time outside the script includes SSH, session setup
and Python startup. Older readers and transports that discard stderr still work without this breakdown.

A pending Codex start keeps its original target across filler restarts and mapping edits. While the
instance is held, the filler can recover an already-started task by its request ID and waits to dispatch
any start that T3 has yet to record.

## Model tiers

Set `"jobKind"` (or `"tier"`) on a queue or backlog item to route it through the ordered model-tier table instead
of pinning one provider and model. The filler walks the job kind's allowed models best-first and picks the first
entry whose provider is configured on a fitting machine and has usage room under both its cap (`maxUsedPercent` /
`maxUsedPercentByAccount`) and its pace line (when `usage.pacing` or `usage.usagePacing` is configured). If no
allowed model has room, the item waits (logged once; repeat runs stay quiet) and starts automatically on a later
pass when usage returns — it is never downgraded to an unallowed model. Items without `jobKind`/`tier` keep
existing behavior unchanged.

`slot-filler tier-families` prints a JSON object mapping valid job kinds to their ordered, distinct model families
with accounts on machines that take lenses. The [nightly audit](../nightly-audit/README.md) runs
`slot-filler tier-families -` with its `item` JSON on stdin to restrict that list to machines that can take
the project's lenses. It reads no usage meters and starts no work.

Default kinds in the fork kit (`normal-review`, `critical-review-second`, `writer`, `mechanical`, `design`,
`claude-refused`) match existing defaults. Projects override or add kinds in `modelTiers` in the filler config:

```json
{
  "machines": {
    "local": {
      "providers": {
        "claude": ["claudeAgent_a", "claudeAgent_b"],
        "codex": "codex_local_example",
        "antigravity": ["antigravity", "antigravity_alt"]
      }
    }
  },
  "modelTiers": {
    "writer": [
      { "provider": "claude", "model": "claude-opus-5-5", "effort": "high", "family": "claude" },
      { "provider": "codex", "model": "gpt-6.2-sol", "effort": "high", "family": "openai" }
    ],
    "critical-review-second": {
      "soleReviewer": false,
      "requiresDifferentFamily": true,
      "models": [
        {
          "provider": "antigravity",
          "model": "gemini-4-neon",
          "effort": "high",
          "family": "google",
          "soleReviewer": false
        },
        {
          "provider": "codex",
          "model": "gpt-6.2-sol",
          "effort": "high",
          "family": "openai",
          "soleReviewer": false
        }
      ]
    }
  },
  "usage": {
    "guardConfig": "~/.config/usage-guard/config.json",
    "usageReadingsDir": "~/.t3/userdata/usage-readings",
    "pacing": { "enabled": true, "reservePercent": 5 }
  }
}
```

- **Multiple instances per provider:** `machines.<name>.providers.<provider>` (`claude`, `codex`, `antigravity`)
  accepts either one instance ID or a non-empty ordered list; when the first account is full or paced, the filler
  tries the next instance on that machine. Outgoing tiered targets pin `providerInstanceId`, `driverKind`, `model`,
  and `options`.
- **Usage & pacing:** Claude, Codex, and Antigravity readings fail closed on missing, stale, future-dated,
  corrupt, all-expired, or `probeFailed` data (preserving Codex's explicit `unsupported` cooldown fallback).
  Antigravity reads T3's usage cache (`<cacheDir>/<meter>.json`) and/or history
  (`<usageReadingsDir>/<meter>~.jsonl`, each capital as `~` plus its lowercase letter; also the
  `<meter>.jsonl` of older T3 versions, newest reading wins) and requires fresh matching bucket evidence for the requested model
  (`gemini-*`, `gemini-argon-*`, `gemini-carbon-*`, or `3p-*`). Pace math matches T3's `UsagePacer` (no window
  duration inference, `burnFirstWindows: []` applies even pace to all windows). Repeat runs stay quiet while held
  even when usage or pace percentages tick under the same hold reason.
- **Review seat rules:** families normalize to canonical names (`claude`, `openai`, `google`, accepting common
  aliases such as `anthropic`, `chatgpt`/`codex`, and `gemini`/`antigravity`; unrecognized labels are rejected).
  An item's `excludeFamilies` (list) or `otherReviewerFamily` (string) excludes matching families, and second-seat
  critical tiers (`requiresDifferentFamily: true` / `critical-review-second`) require valid family evidence and
  fail closed when it is missing. For a nightly second seat without that requirement, `otherReviewerFamily`
  puts matching families last. Explicit `excludeFamilies` still applies. A tier's `"soleReviewer": true`
  requirement is non-overridable (items may tighten
  to `true`, never relax to `false`), so an entry with `"soleReviewer": false` never fills a sole-reviewer seat.
- **Crash recovery & isolation:** an in-flight start stores its complete `target` (`providerInstanceId`,
  `driverKind`, `model`, `options`) and `tierChoice` in `stateDir/inflight/<id>.json` and retries with the same
  target and request ID — never switching models mid-start. Incomplete or mismatched tiered markers are held for
  recovery instead of falling back to the legacy builder. A malformed `modelTiers` override, queue item field, or
  provider meter reading fails closed in isolation without stopping unrelated work in the pass.
- **Run & finding ledger:** each started job records its effective `providerInstanceId`, `driverKind`, `model`, and
  `options` in `started/<id>.json` (`chosenModel`) and idempotently appends a compact JSONL line (deduplicated by
  `requestId`/`taskId` and guarded against torn final lines) to `<stateDir>/tier-runs.jsonl`, recovering the ledger
  row if a stop happens right after writing `started/<id>.json`. Record confirmed findings against a run or reviewer
  model for data-driven tuning with:
  `slot-filler record-finding --config <config> --run-id <id> --severity blocker --summary "<short summary>"`
  (cross-checked against recorded run metadata when `--run-id` or `--task-id` is given).

## The state question

- **Runs again:** one run at a time (a lock in `stateDir`; a second run exits at once). `slot-filler add` takes the same lock from its
  check to its write (waiting for a run that holds it, without a limit), so no run starts or moves an item of that id in between; a run
  that finds the lock held by an add exits and the next one goes on. Adding the same item again prints that it is
  there (or its start is in flight, or it already started) and changes nothing; an item with other content under a taken id is refused, never written over. A run with nothing new
  writes nothing: a waiting or refused item is logged once and again only when its reason changes
  (`stateDir/notes.json`, keyed `item/<name>.json` and `backlog/<name>.json` with lines `waiting <id>: <why>`).
- **`add` stops half-way:** it writes `<id>.json.tmp-<pid>` whole, then links it to `<id>.json` (a link never replaces a
  file, so a file someone wrote meanwhile wins and the add is refused). A stop before the link leaves only the
  `.tmp-<pid>` file, which no run reads as an item; the next `add` into that folder removes it once it is 5 minutes
  old. A stop after the link leaves the whole item. A missing queue or backlog folder is made.
- **Stops half-way:** each queue item gets one request id, kept in `stateDir/requests/<id>.json` and reused on
  every run until the item started or left the queue. Before asking T3 it writes `stateDir/inflight/<id>.json`
  with that id (written whole or not at all: a stop inside the write leaves only `<id>.json.tmp-<pid>`, which no
  reader counts as a marker and a later run removes once it is 5 minutes old; only that exact name, so the marker
  of an id such as `pr-1.json.tmp-7`, `pr-1.json.tmp-7.json`, is never removed). The next run asks again with the
  same id, and T3 looks it up before any refusal: it answers with the task it already started (even if the parent
  is idle or the slots are full by now), or starts it now. So a start is never lost and never doubled. Only `request_rejected` (T3 refused that id for good) gets a new id;
  its backoff count stays.
- **Recovery inputs:** A start saves its exact target with the request. An unreadable or broken marker
  remains in place for repair. If a cancelled item's machine disappears, a lookup can still use the
  saved target. Without that target the marker stays. Offline time still extends the claim.
- **Give-back interrupted:** The filler records the new task ID in `room.json` before updating the
  starts for the old ID. Both IDs count as active until all matching files are updated. The next
  run uses that receipt to finish the updates without asking for another continuation.
- **An item cancelled or deleted while its start has no answer:** T3 may have made its task, so the marker stays and
  the request is only looked up (`lookupOnly`), never started. A task found is recorded in `started/` as any other. The
  marker is dropped when T3 clearly answers that the request has no task, 15 minutes or more after the last real start
  (`askedAt` in the marker; a marker without it counts from when its item was first seen gone), also when its parent was
  archived meanwhile. Time its machine is offline does not count: each run while it is offline moves `askedAt` to now,
  also while the item is still queued (its parent can be archived, or the item cancelled, before the machine is back),
  so the 15 minutes start again when it is back and a task recorded late is still found. A lookup that failed answers
  `orchestration_error`, never `not_found`, so the marker stays (a T3 from before this rule answers `not_found` for a
  failed read too). Until then `add` refuses that id as in flight: for the same work wait, since a new id could run it
  twice. A marker too malformed to be looked up is stopped after those 15 minutes (at once when its
  machine is no longer in the config): it stays and keeps its id taken, but holds no slot, and its parent is told once
  which file to check and delete.
- **An unclear answer:** a refusal T3 gives before it dispatches (`slots_full`, `parent_not_active`,
  `usage_pacing_hold`, `provider_unavailable`, ...) means nothing started. Any other answer (`orchestration_error`,
  such as a linked machine that stopped answering after it launched the thread, or a code the filler does not
  know) may hide a start there. The marker then stays on that machine, it counts as a slot there, and the item is
  asked again only there (same request id, after its backoff) until that machine answers with a task or a clear
  refusal. Only then is another machine tried. An `orchestration_error` whose message is the tool's own refusal
  as JSON (servers before the fix for an idle parent sent `parent_not_active` this way) counts as that inner code.
  The log names the case: `parent idle` (the orchestrator thread had no run to start it under; the machine was not
  asked) or `machine unreachable` (the linked machine did not answer). A machine T3 already lists as offline is
  not asked at all ([Offline machines](#offline-machines)).
- **`bad_request` on a retry:** the server checks the body before it looks the request id up, so a left-over
  marker's retry refused `bad_request` may still have a task from its first try. The marker stays (with
  `stopped`), pinned to that machine, and is not asked again: the log says to check that machine's children and
  then delete the marker. A new start refused `bad_request` drops its marker as before. A stopped marker holds
  no slot: the server has answered it, so a task its first try made is a live child in T3 and is counted there.
  `slot-filler status` lists it as `stopped:` (not in flight) with the refusal and the file to delete, its parent
  gets one message about it ([Told once](#told-once)), and the log repeats its line once a day while it stays.
  Deleting it starts the item again with the same request id, so a task the first try made is found, not started
  twice.
- **A stop and then a handover:** the marker and request file keep their parent. A left-over start whose parent is
  not the configured one is only looked up there (`lookupOnly`). It is never started again: when it is not found,
  the item waits with a note to check that thread's children and then delete the marker. When that old thread is
  gone or archived and the lookup finds no task, the marker is dropped, 15 minutes or more after the last real start, and
  the item starts under the current one. If the started record was written before the stop, it only finishes the
  move. The queue file moves only after T3 returned a task id. Every file it writes is written atomically.
- **T3 down or the token bad:** the run stops at its first call, logs why, and keeps everything. One such run is a
  skipped tick (exit 0); from the second in a row on it exits 1. When T3 answers
  again it logs that and carries on.
- **A start that times out:** T3 took the start but gave no answer within the client's timeout (a slow linked
  machine). It may have started there, so its marker stays and nothing more is asked on that machine this run
  (reruns of the run included); every other item and machine is still handled, and the run exits 0. The next run
  asks there again with the same request id, never on another machine meanwhile. Only T3 itself not answering
  (refused, reset, 5xx) stops the run.
- **Machine offline or environment unlinked:** T3 refuses the start (`environment_*`, `slots_full`, ...). The filler
  logs the refusal once, removes the marker (nothing was started), keeps the item, and tries the next allowed machine
  or the next run. A machine that reports `slots_full` is skipped for the rest of this pass and tried again on
  the next pass if it has room. Other clear refusals double that item's wait on that machine (1 minute, then 2, 4, ... up to 15),
  logged as "<machine> backing off after N refusal(s) (last: code) until T", so a refusal the server checks after the
  wake does not wake the parent every minute, and a machine that keeps refusing does not hold back a free one. A
  wait more than 15 minutes ahead (the clock was set back) is cut to 15 minutes. A child on an environment no machine names still counts, under no machine.
- **Meter missing or old:** that machine is skipped for that account, with a log line; the item's next account,
  if it names one, is tried there.
- **An account fills during a start:** the intent marker records the account it asked with. A start that stopped
  half-way, or got no clear answer, is asked again with the same request id on the same account, never moved to
  the next one (it may have started there). A usage refusal from the server (`usage_pacing_hold`: its guard
  holds an account that is ahead of pace, possibly well under this meter's limit) removes the marker and backs off
  only that account on that machine (1, 2, 4 ... 15 minutes, in `stateDir/requests/<id>.json` under `accounts`),
  so the next run starts the item on its next account. Other refusals back off the whole machine. The queue
  file is never rewritten: it keeps its list.
- **Old queue files and markers:** an `account` string is a list of one, and `null` means the default, as before.
  A marker from before account lists holds the item with its string and is asked again as it was. A request file
  without `accounts` has no held account. A lens-watch `account` is checked like an item's: a bad one refuses
  the watch file (logged once, kept).
- **Items with a `provider` and an `account` from before the filler kept to that account:** a queued, held or
  put-back file is read again on each pass, so it follows its own list from the first run after the update. A left-over
  marker keeps the account it asked with, named or not (it may have started there); a started record stays as it is.
- **An item's own capacity (`capacityMb`):** the check runs on every run before anything is written for the item
  (no marker, no request file), so a run that stops half-way leaves nothing behind, and a run that finds the same
  answer logs nothing new. Once the start is asked, the item's start goes on as any other (a retry from a
  left-over marker is not checked again). Old queue and backlog items have no `capacityMb` and old configs need no
  change: both are checked exactly as before; a rule that does not end in a number only matters to items that set it.
  One edge, once, during the update: a marker left by an older filler for an item with `capacityMb` was checked at
  the kind's smaller number, and its retry goes on without the larger check. A config whose `free` numbers are not
  whole numbers (a quoted `"1024"`, a fraction) now fails to load with a message naming the field; before, a quoted
  number was read and a fraction was cut down to its whole part.
- **A stale reading:** "usage reading for X is N min old" is logged once; the minutes growing is not a new
  reason.
- **Brief deleted:** the item is refused and kept until the brief is back.
- **Brief templates (`template` + `vars`):** each run renders the item again; the rendered file's name holds a hash
  of its text and is written whole (a temporary file, then a rename) only when missing, so a run again writes nothing
  and a stop half-way leaves no part file under that name. A template edited before the start changes the text the
  start sends; a start asked again from a left-over marker sends the marker's text unchanged, so an edited template
  never changes a task that may have started. Old items with `brief` work as before. No `briefTemplates` in the
  config, a missing folder or template, or a var missing or unused: the item is refused with the path or name
  (logged once and kept; `add` refuses it). `add` writes no rendered file; a run does.
- **System need (`os:`):** nothing is stored: each pass reads this machine's system and linked machines' facts
  anew, so a run again, a stop half-way or an old queue item without `needs` changes nothing. A linked T3 too old to
  give facts labels counts as "does not say", never as a match. When gh settles a guessed workflow need, the queue
  file keeps its other needs (an `os:` one stays).
- **Lens post format (`lensPostFormat`):** a lens started again (a new id) gets the same text added once, never
  stacked; a start asked again from a left-over marker sends its kept task text unchanged, which already holds it.
  Items already in `started/` are not changed. A config without the key adds nothing. A missing or empty file keeps
  the project's lens items queued until it is back.
- **Workflow push (`canPushWorkflows`):** measured again only when its record is stale, so a run, `status` or a
  second `probe-workflows` asks nothing (`status` and `--label` never measure). A probe stopped half-way leaves
  either no record (measured again next time) or a probe ref on GitHub, which the next probe force-pushes and
  deletes; the record is written whole after the probe. An old record without `canPushWorkflows` (scopes only) is
  measured again before a workflow item is placed, and `add` never counts it (nor a no for another token) as a
  known no. A changed token (another fingerprint) is measured again at once, and `--label` drops `github-scope:workflow` until it is. A broken or
  missing `capabilities.json` is measured again; nothing unknown counts as "can".
- **Recovery branches:** a writer that saves again pushes to the same `recovery/<id>`, replacing its own stale one
  (lease on the value it just read). A bundle is complete or absent: it is written whole, then committed and pushed
  in one push. Each step is recorded after it is done: `stateDir/recovery.json` (the tip whose machine was marked
  refused, per id) after the mark, only when it changes, and the parent's message in `told.json` once T3 took it
  (request id `recovery:<id>:<tip>`, and T3 sends one message per id), so a run with nothing new writes nothing and
  a stop or a refused message between the steps finishes them on the next run. A missing or broken `recovery.json`
  marks each started item's machine once more. A `started/` record that is not a JSON object is skipped with one
  log line (by the slot count too); the others are still checked. `restore` run again after it finished finds no branch and changes
  nothing; stopped half-way (or refused on another branch in the bundle), it kept the recovery branch, so running it
  again pushes the item's branch again (an unchanged push is a no-op) and replaces its own `refs/recovered/<branch>`
  from an earlier run.
- **Autostep runs again, stops half-way, or meets an old or empty state file:** a step is written down as done
  (`stateDir/autostep.json`, `{version, lastSweepAt, done: {"<pr>@<head>:<step>[:r<round>]": when}}`) only after
  all its items were queued or its label added. The item ids come from the pull request, head and step, so a step
  whose items are already in the queue, `started/` or `inflight/` is never queued again: a run that stopped
  half-way queues only the missing items (each brief and item is written atomically), and a missing, empty or
  broken state file (logged once) starts again empty without starting anything twice. `lastSweepAt` is written
  before T3 is asked, so a failing route is asked once per `everyMinutes`, logged once, and the filling goes on.
  A state file of a newer version is not swept and not written. Done steps older than 30 days are dropped. A
  label that GitHub refused is tried again next sweep (adding a label twice changes nothing).
- **Old lens briefs and pinned items:** a lens brief rendered before the rules went inline says "Read `<lensRules>`":
  on a linked machine that is a file only the server has (when `lensRules` is under `serverOnlyPaths`, e.g. the
  home folder), so a new start is refused there and runs on the server, as before. Queue items that name `"machines": ["<server>"]` stay pinned: the filler never widens what an item
  names; drop `machines` from them to let them run anywhere. A config without `accounts`, `kinds`,
  `inlinePreamble` or `serverOnlyPaths` works as before, except that an inlined brief naming a file under the home,
  queue or state folder is refused on a linked machine (it could not read it there). An in-flight marker left by
  an older filler (no `prompt`) is checked as a new start before it is asked again.
- **PR closed:** `pr-green` and `pr-merged` items wait with a log line ("closed without a merge"). Their
  parent is told once and they do not hold back the idle alarm. Delete them by hand. One whose PR is opened again
  waits (and counts as work) as before.
- **Items of another repository (`repo`):** an old item, record or marker without `repo` is the config's
  repository, so it reads, matches and is placed exactly as before; old fix-red ids, `fix-red.json` keys and
  autostep state are unchanged. A repository gh cannot read holds only its items (each logged once, kept) and stops
  nothing else; a run that reads it again logs nothing new. One PR number in two repositories is two PRs: each run
  reads each (repository, number) once, fix-red ids and state keys carry the repository, and a writer of one
  repository never holds back another's fix-red, autostep step or catch-up rebase. The filler running twice changes
  nothing here (one run at a time, ids per repository and head). An item whose `repo` no machine has a project
  for waits in the queue with each machine's reason; `add` refuses it at once. A start left in flight is asked again
  only on its machine with its request id (T3 answers the task it already started), so a `projects` change made
  meanwhile never starts it a second time elsewhere.
- **Parent thread gone, or settled by hand (handed over):** only the items that report to it stop. They stay in the
  queue, logged once with the reason ("set parentThreadId (the item's, or the config's for items without one) to
  the thread that runs now"); every other parent's items go on in the same run. Its children still hold their
  slots until they end.
- **A parent explicitly settled half-way:** an item started before is recorded as usual. A left-over start (marker) of that
  parent is only looked up (`lookupOnly`) on its machine with its request id: a task its first try made is found
  and recorded in `started/`, and when none is found the marker stays and nothing starts under that parent (the
  log line names the marker to delete). Its queued items wait. A parent gone or archived: when the lookup finds
  no task 15 minutes or more after the last real start, the marker is dropped ("dropped the intent for `<id>` ... is gone or archived") and the item waits in
  its file, so giving it another `parentThreadId` starts it there. When the parent is unsettled, or the items name another, they start. A marker of an item
  without its own parent, after the config's `parentThreadId` changed, is only looked up, as after a handover.
- **An old item without `parentThreadId`:** it reports to the config's `parentThreadId`, as before. Old markers,
  request files and started records without one are read as the config's.
- **A crash between the start and the move to `started/`:** the marker keeps the request id and the parent it
  asked under. The next run asks that parent again with that id, and T3 answers with the task it already started,
  so the move is finished, never a second start. The marker keeps the item as it was asked: a `parentThreadId`
  edited in the queue file meanwhile does not move that start to another parent.
- **Two parents queue the same id:** there is one queue file per id, so the last one written wins and the other is
  lost; one written after the first started is refused ("started/`<id>`.json exists ... use a new id"). Keep ids
  unique per workstream (a prefix). A request file made under one parent is replaced by a new request id when the
  item now names another.
- **Empty, broken or incomplete queue file:** refused with the reason, logged once, and kept.
- **Missing queue folder, empty queue:** nothing to do. A missing backlog folder (an old config without
  `backlogDir`) is an empty backlog; the filler never makes it.
- **A start in flight whose item expires or clashes:** its request file (and so its backoff) stays while its marker
  does, so it is asked again after the backoff, not every minute.
- **Backlog item killed half-way:** its marker records where it came from (`from`, and `keep` for a repeating
  item). The next run asks again with the same request id and only finishes the move, so a one-off never starts
  twice; a repeating item's run id `<id>.r<n>` is fixed until that run's record is written.
- **Idle alarm runs again or stops half-way:** the time of an alarm is written to `idle.json` before the message is
  sent, with `told` on each machine it names, so a stop never sends a second one for that streak (a stop before the
  send loses that one alarm). Its request id is made from the machines it names and the start of their streaks, so a
  retry that names the same ones is the same message, and one that names another machine is a new one. An `idle.json`
  without `told` (from before) sends one more alarm for a streak that still lasts. `idle.json` is written only when it
  changes (the count stops at `passes`), so long idle runs write nothing.
- **Run cap, runs again, stops half-way, or meets an old config or a GitHub error:** each pass counts again from
  GitHub and `started/`, and a held item stays in its file. `run-cap.json` keeps only when the cap first held each
  queued writer, and the last one sent past it; it is written at the end of a pass, only on a change. A hold ends when
  a pass finds room for the item, it starts, or its file is gone. A stop before the write loses that pass's new holds:
  they start a pass later. An unknown hold start (no or a broken file, an unreadable time, one ahead of the clock) is
  now, so it waits at most `maxHoldMinutes` more and nothing goes early. A start cut short is asked again from its
  marker without asking the cap (at most that one item). A config without `runCap`, or without `maxHoldMinutes` in it,
  gets the defaults. An empty runs list is full room. A count that fails holds the writers like a reached cap: after
  `maxHoldMinutes` one every 5 minutes goes, the others wait (#2438). The hosted-job cache
  (`hosted-jobs-<owner>--<name>.json`) is a temporary file then a rename, written only when what it holds changes; one
  that is missing, broken, of another format or repository, or ahead of the clock is read again from GitHub (more
  calls, never a wrong count), and a count that failed half-way keeps the runs it read. `uncounted` in `idle.json` marks an idle
  streak of such a hold; a file without it (from before) starts a new streak, so it sends at most one more alarm.
- **Told once, runs again or stops half-way:** `told.json` is written after T3 took the message. A stop in between
  sends it again with the same request id, which T3 takes as one message within the same half hour of the clock (a
  retry after :00 or :30 is sent twice). A missing or broken `told.json` (also the first run of this version) tells
  each stopped marker, each red PR past `maxRuns` and each item that can never start once more. Its ids are never
  removed (one short line each).
- **Recovery starts even if caps are now full:** the route's own slot gate still refuses it.
- **Fix-red, runs again:** the item's id is one per PR head, and the run count is read from `started/`
  (`fix-red-<n>-*`), so a run with nothing new writes nothing; `fix-red.json` is written only when its list
  changes. A rerun of the check makes the queued item wait (not cancelled); a rerun that turns the head green
  cancels it; a rerun that fails again on a head whose item was cancelled queues it again (none has run there).
- **Fix-red, stops half-way:** the brief is written first, then the item (atomically). A stop between the two
  leaves a brief and no item: the next run writes both again. A stop after the item finds it queued and does not
  write it again. A stop between a cancel and the next head's item: the next run queues it. A start stops
  half-way like any queue item (above).
- **Fix-red, old or missing files:** no `fixRed` block (an old config): off. A missing template is logged once
  and nothing is queued. Broken queue files are skipped (they are refused and logged as before). An old started
  record without `kind` that names the PR and is live counts as working on it. A missing or broken
  `fix-red.json` is an empty list. Deleting `started/fix-red-<n>-*` records resets the run count. A
  `cancelled/fix-red-*` file from before the `cancelled.by` mark has no mark, so it counts as a drop for its head:
  that head was green, moved on or closed when it was cancelled, so this only holds back a rerun that fails again
  on that same head, or a reopened PR with that head; it is logged and listed in status, and deleting the file
  lets it be queued. An old `fix-red.json` without `queued` knows no queued items yet: the next run reads them
  from the queue folder, so a deletion is seen from then on.
- **Fix-red, drops and stops half-way:** a cancel writes the marked copy to the cancelled folder first (atomically)
  and then removes the queue file, so there is never an unmarked copy of ours. A stop between the two leaves both:
  the next run finds the queue file and cancels it again (or keeps it, if the head is red again), and the marked
  copy is not a drop. `fix-red.json` lists our queued items (`queued`: id to head); it is written after the item,
  and each run also adds the fix-red items it finds in the queue folder, so a stop before the state is written
  never makes a queued item look deleted. A start removes the queue file only after its started record is
  written, so a started item never looks deleted either.
- **Fix-red, two items waiting on one PR** (two lens items, a lens-watch file and a writer, ...): one fix-red item
  for the PR head, named in its brief, on no machine list: it goes wherever it fits.
- **Placement by memory, runs again mid-start:** the lock holds the second run off; a queue file written meanwhile
  gives the first run one more pass at once. A start that has no clear answer yet keeps its marker; its cost counts
  as pending on its machine (from the marker) until settleSeconds, so a second run does not place on memory that
  start will use.
- **Stops after a start, before recording it:** the marker stays; the next run asks again only there with the same
  request id (T3 answers the task it made), and the marker's cost counts as pending meanwhile.
- **An old config with `maxAgents`/`maxWriters`:** still a cap there, an owner setting; memory is also checked when
  read. A config without them has no cap.
- **An empty queue:** nothing is placed; memory is read only for the idle alarm's free-room check.
- **A machine goes offline between the reading and the start:** the start goes through T3 as before: a refusal
  backs off on that machine, an unclear answer keeps the marker and is asked again only there; the next run's link
  list marks it offline and nothing more is asked there.
- **A pending reservation left by a crash:** it is read from the record's or marker's own time, so it ends after
  settleSeconds (or at once when the task has ended, or when its time is more than 60 s ahead); it never blocks for
  good.
- **The kit stops answering or its tier changes.** Each pass prices starts from the records and the current reading.
  Losing the local gate restores full costs. Losing a linked gate restores one shared allowance on a fresh reading.
  Restarting the filler keeps the original start times.
- **A reading that fails** (this machine's `/proc/meminfo`, or one linked machine's): that machine is skipped for
  that run only; the others still fill. A linked one gets more chances first ([a slow answer](#a-slow-answer)).
- **A missing, broken or half-written `readings.json`**, or an entry without a usable time or memory: no last reading,
  so a machine that gives no answer now is skipped. The file is renamed into place, so a run that stops leaves the
  old one or the new one. One older than 120 s is shown by `status` and never used for a start.

- **Focus, held items and batches.** _Runs again:_ a held item is not looked at on GitHub again before its answer is 15
  minutes old, and nothing new is logged. A picker's brief is written again only when its issues changed, and each of its
  ended runs is judged once (`left-out.json`). _Stops
  half-way:_ a hold is one rename. A release is a link and then a remove, so a stop between them leaves both names of one
  file and the next run removes the held one; it never replaces another queue item. A lens batch is one start with one
  marker, which names every item: while it is open none of them starts alone, and a stop after the first record is
  finished by the next run (each item's record, then its queue file). _Old or empty state:_ a missing or broken
  `areas.json`, or one of another map or focus, starts empty and GitHub is asked again. A missing or broken
  `left-out.json` starts empty and is filled from the run records still kept, so an issue may be picked a few times
  more. A queue without `held/`, and items without `area` or `lens`, work as before (such a lens runs alone). An older
  filler does not read `held/`: lift the focus and let one run release the items before going back to one.

## Placement by memory

Each run reads every online machine's memory once, when an item could start there or the idle alarm asks: this
machine's from `/proc/meminfo` (`MemAvailable`, `SwapFree`) in-process and its pressure level from the host kit's
`heavy facts --kind agent-writer` (the capacity rule's level for the agents' group, as t3-capacity gives it for an
agent: ok, elevated or severe; a job's group can read calm while the agents' slices thrash). Where the kit gives no
level (missing, slower than 5 s, a broken answer or exit 1: slow is likeliest under memory pressure) the filler reads
`/proc/pressure/memory` itself, once, by the rule's PSI limits (avg10: full >= 10 % severe, some >= 10 % or full >= 2 %
elevated, no hold-down); no file or an odd one is unknown. The linked ones are read
in one `GET /api/fork/delegate/memory` (T3 asks each over its link, 3 s each). A start there fits when

`available - pending - cost - floor >= 0`

- `cost`: the item kind's cost (writer, or light for any other kind), or the item's `capacityMb` when that is more.
  The kind's cost is `memory.costMb.writer` (default 1536) or `memory.costMb.light` (default 322); the defaults are
  the measured cold costs (one constant in the code). On this machine the host kit's learned cost (`heavy facts
  --kind agent-writer` or `agent-light`, its `memory.costMb`: what that kind's last runs used, #882 D5) raises it
  when it is more, never lowers it: the kit's writer cost is the agent alone (its tests are separate heavy jobs),
  while 1536 MB is a writer with its tests. The kit is read once per run, 5 s at most per kind. A linked
  machine's learned cost comes the same way from its own kit, in its memory reading (`learnedCostMb`, #882 S8: its
  T3's slot gate reads its kit at most once a minute, in the background, so the reading never waits on it). Where
  the kit is missing, slow or does not say (or a linked T3 is older), the config or default cost stands. Pending
  starts are priced when asked, after the machine's reading, so they count at the same cost as a new start there.
- `pending` counts each recent start or in-flight marker at full cost for `memory.settleSeconds` (default 120),
  counted up to the time the machine's reading was taken, so an older reading does not hide a start made after it.
  A live child then counts as settled, including one under an old parent. Its memory is already in the reading.
  The same rule applies to every provider, including records without a provider. A live child without a usable
  start time stays at full cost. Ended tasks, expired markers, older records with no live task and times more than
  60 seconds ahead count for nothing.
  - Here, settled children add nothing when the kind about to start has a `capacity` rule and the current
    `heavy facts` tier is `full`. Otherwise each still counts in full.
  - On a linked machine with a fresh reading (`sampledAt` within the last 120 seconds or up to 60 seconds ahead),
    settled children add nothing at tier `full`, `machine` or `macos`. With any other tier or no tier, keep one
    allowance per machine equal to the largest settled child's cost. An old or undated reading gives no reduction.
- `floor`: `memoryFloorMb` of the machine, else `memory.floorMb` (default 1024): memory every start leaves. Swap
  (where the machine has swap: free swap at least the floor or half the swap) counts only with memory pressure, as
  the machine rule says: low swap beside this machine's level ok is cold pages and starts go on; low swap with the
  level unknown waits, and so does low swap on a linked machine, whose T3 reports pressure `none` also when it could
  not read PSI there. earlyoom stays the last guard.
- A WSL distro and the Windows around it (`host`): a start in the distro must also leave the floor of the whole
  computer free, by the reading of the machine that sees it: the host's `memoryOf`, else the one whose T3 reports the
  `capacityTier` `windows` (its reading must be fresh, as for a start there) or the `os:windows` label. `Windows' available - its own pending - max(0, the distro's pending + cost - its file cache) -
  its floor >= 0`. The distro's file cache (`fileCacheMb`, what its `MemAvailable` counts beyond `MemFree`) is memory
  Windows already counts as used, and the start reuses it first, so it counts as free for a start in the distro. For a
  start on the Windows side it does not: Windows cannot use it until WSL gives it back ([Make room](#make-room)).
  An older T3 in the distro sends no `fileCacheMb`: 0, the safe side. With `memoryOf` set, a Windows side that is
  offline or gives no reading holds every start in the distro; without it and with no such label, only the distro's own
  memory decides, as before. This is the filler's check: a T3 that starts a child itself checks its own machine only.
- Memory pressure (this machine's capacity-rule level, or the level a linked T3 reports) at `elevated` or `severe`
  starts nothing there this run.
- The capacity gate (#2459): a writer, or an item with `capacityMb`, goes to a linked machine only when its reading's
  `capacityTier` (its T3's facts: its kit's tier) is `full`, `machine` or `macos` (a Mac with the kit installed per
  user: heavy README, "macOS, per user"). Elsewhere (`basic`, also a reading there that failed; `none`: no kit read
  though the system has one; `unknown`: no answer yet) it waits ("`<machine>`'s capacity gate cannot pass (its
  kit's tier: ...)"), as its tests would wait there on a t3-capacity that never says OK. Other items go as before. A T3 too old
  to say (no `capacityTier`) is placed as before. This machine's gate is its `capacity` rule (below).
- Set `"noKitByDesign": true` only on a linked machine deliberately built without the kit, such as a WSL distro
  without a user service manager. At tier `none` it then uses the Windows memory checks below. Pending starts, the
  shared growth allowance, the floor and the surrounding computer's `host` limit still count. Builds run without
  `heavy` there. The machine's `inlinePreamble` must tell the agent this and how to run its builds and tests.
  Omit the key elsewhere. It cannot admit `basic` or `unknown`, and a marked machine needs a fresh reading even
  when an older T3 omits the tier. A local key or any value other than `true` is a configuration error.
- Windows (tier `windows`): no kit exists for it, by design, so no gate waits there and free memory alone decides, for
  writers too. The check above runs on its reading as on any other (no `memoryFloorMb`: `memory.floorMb`; no
  `capacityMb`: the kind's cost, so no start goes unpriced), then that machine's T3 asks its own slot rule. The reading
  must be fresh: one older than 120 s by its own time (`sampledAt`), with no time, or from a clock more than 60 s ahead
  starts no writer and no `capacityMb` item, and one with no memory is never placed by count. T3's memory rule there is
  full only in `agentSlots.mode: "enforce"`; the other modes know only `minFreeMemoryMb`. A new child there is told,
  after its brief, that `t3-capacity` and `heavy` do not exist, to run only the tests it touched, one at a time, and to leave
  whole-repo checks to CI. An item whose brief cannot do without a Linux command must say so with `needs: ["os:linux"]`:
  the filler never guesses it from the text. A Windows T3 from before this tier says `none`, and stays refused.

The item goes to the machine with the most memory left after its start (ties: the item's or the config's order). A
machine short of CPU comes after every calm one (#3004): this one when work waited for a CPU in 25 % or more of the
last minute (`/proc/pressure/cpu`, `some avg60`), a linked one at 85 % CPU use or more (`cpuPercent`; an older T3
does not say and counts as calm). It still gets what fits nowhere else. After each start
here this machine is read again, and the run goes on until no ready item fits. A machine whose
reading fails is skipped for that run only, never taken as free or full after it. A linked machine on an older
T3 has no reading (this T3 has no route, or that machine's environment read carries no memory): with `maxAgents`
it is placed by its count alone, as before; without, it waits (logged once). Capacity rules (`capacity.<kind>`)
still run when set, after memory, as the outer guard: the example keeps `t3-capacity` on `main` for that.

<a id="a-slow-answer"></a>**A slow answer (#3004).** All linked machines are read side by side in one call. When one gives
no answer in time, the run uses its last good reading if that is at most 120 s old (`stateDir/readings.json`); else it
asks once more at once, and once more 20 s later if items are still being placed. Only then is the machine out for the
run. A machine T3 lists as unreachable is not asked at all. `slot-filler status` shows per machine the last good
reading and its age, why it starts no writer now, and how many queued items may run there at all.

**Link read times.** Each linked machine's reading says how long T3's read over its link took (`readMs`, whole
ms, a failed or timed-out read too). A run appends one line per pass that read a link to
`stateDir/link-latency.jsonl` (`{"at", "ms": {machine: ms}, "failed": [machines]}`; a T3 without `readMs` writes no
line); past 512 KB the file keeps its newer half (still days of passes). `slot-filler status` (which writes
nothing) adds to each linked machine `link read 412 ms now, median 380 / p95 900 / max 3001 ms over 40 passes (2
failed)`, from the kept lines: the numbers to set the 3 s read limit and to judge a pass's remote cost on real links.

A run takes the lock; a queue or backlog file written while it runs makes it run once more at once (at most 3
more), so an item written during a run does not wait for the timer.

## Make room

For a computer its people need now (a game, a video call), from any shell on the filler's machine:

```sh
slot-filler make-room HOST [--floor-mb 8192]   # HOST: a "host" of the config; default: hosts.HOST.roomFloorMb
slot-filler give-back HOST
```

`make-room`, in this order:

1. Drains every T3 on that host ([the machine drain](../../docs/fork/README.md#machine-drain-route-apiforkmachine-drain)),
   so nothing new starts there from anyone: not this filler, not a `delegate_task` or `t3_thread_launch` of an agent there
   or on a linked machine (refused `slots_full`), not a scheduled run. Messages to threads there wait, its people's own
   too; the app's **Undrain** opens that machine at once.
2. Gives the host `--floor-mb` as its floor and reads its free memory. If that is too little and the host has more than
   one machine, it waits up to 150 s for the WSL distro to hand its file cache back to Windows
   ([pc-agents](../pc-agents/README.md#the-file-cache-goes-back-to-windows-while-make-room-holds-the-pc)): that stops nobody.
3. Still too little: stops the running children of its parents there, newest first, up to 30 s apart, until enough is
   free. A stopped job keeps its thread, branch and uncommitted files. Its slot stays taken in the filler's counts, so
   nothing starts a second job for its work, and its parent is told once.
4. Prints what it stopped, what still runs there and how much is free. Exit 1 when a machine could not be drained or
   there is still too little.

Left running, and named: a thread that is no child of one of the filler's parents, a job whose turn is only starting, one
that waits for an answer (a question, an approval, a secret), and one whose provider has no session to resume. With
memory it cannot read it stops nothing.

`give-back` ends those drains (never one someone else set), puts the config's floor back and sends each stopped job a
message to go on in its own thread; T3 records that as a new task of the same parent, and the item's `started/` record
moves to it. Commands and servers a job had running are gone, and the message says so.

With [`inUse`](../pc-in-use/README.md) set for the host, `give-back` starts nothing while its people use it. As long as
the PC is `in use` its T3s stay drained, because the end of a drain starts at once what waited there. The drains end when
it is `settling`, `unknown` or `free`; a stopped job goes on when the filler may start such a job there (`free`, or a
state in `alsoStartWhen`; a light one with `lightAgents`). Every run looks again, so nobody has to repeat the command.

**The state question.** `<stateDir>/room.json` names each held host and its stopped jobs, and is written before each stop.
Run either command again at any time: a job is stopped, told and continued once. After a kill half-way the same command
finishes the work, and `give-back` undoes a half-done `make-room`. What cannot be undone yet (a sleeping machine, no free
slot, a job T3 still ends) stays in the file, shows in `status`, and each run tries it again. No file means nothing is
held; one that cannot be read stops the runs, since a stopped job would otherwise start twice. A T3 without the route
(older) is named as not held; there only this filler starts nothing. Both commands wait for a run under way, and no run
starts while they work.

## Install

```sh
fork-kit/slot-filler/bin/slot-filler-user-install [--config FILE]   # install, or update to this checkout
fork-kit/slot-filler/bin/slot-filler-user-install --uninstall       # settings, queue, state and jobs stay
```

Or list `{ "dir": "slot-filler" }` in
[fork-align's `userKits`](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release) so it
follows each release. Linux and macOS, as the user whose T3 and queue it uses. Windows is refused: a Windows PC gets
its work from a linked Linux or macOS machine.

- **The copy:** both tools and the `common/` they import, in `~/.local/share/fork-kit/slot-filler`, switched as one
  folder. The commands `~/.local/lib/slot-filler/slot-filler` and `.../catch-up-rebase` become links to it, so units and
  other kits keep their paths. Their first line names the Python that ran the installer; run them as commands on
  macOS, where `/usr/bin/python3` is too old for them. A copy an older installer left at those paths is replaced; its `~/.local/lib/common`
  is no longer used.
- **Your settings stay:** no install writes the config, also not to add a new key; a key that is missing has its
  default ([Config](#config)). The new copy first reads the config: a key it does not know is ignored, and with a
  value it refuses (or with no config) nothing is installed and the old copy keeps running.
- **Your jobs stay:** the installer starts, stops and changes no unit.
- **Run again or stopped half-way:** the same result; each command is the old or the new copy, and both are whole.

Install this filler before a config without `maxAgents`: an older filler reads a missing `maxAgents` as 0 and
starts nothing. A linked machine without `maxAgents` also waits until this machine's T3 has the memory route.

The units belong to the machine's private config: a user service running
`%h/.local/lib/slot-filler/slot-filler run --if-due --config <config>` (`Type=oneshot`), a path unit that starts it
when the queue or backlog folder changes (`PathChanged=`, so a queued item runs it at once) and when a delegated
child ends (`PathChanged=<T3 home>/userdata/agent-ended.json`: T3 writes that file beside its
`server-runtime.json` each time one ends, so the freed slot fills at once), and a timer with
`OnUnitInactiveSec=15s` as the fallback ([`--if-due`](#wake-run---if-due) makes most of those ticks a few file reads;
list the same `agent-ended.json` in `wake.files`, or its event finds nothing due). The timer still covers what has no event: a child that ends while a run
is going (the run holds the lock), memory a finished child frees later when its session stops, and a T3 older
than the file. Enable with
`systemctl --user enable --now slot-filler.timer slot-filler.path`. A run with nothing to start reads, counts and
writes nothing new; it takes well under a second (its time is T3's answers).

## After an upstream catch-up: `catch-up-rebase`

fork-follow rebases the fork's series onto a new upstream tag, so main's history is new and an open PR still holds
the old series. GitHub then merges it against the old upstream point and calls it CONFLICTING in dozens of fork
files that are not the PR's (the 11-29 catch-up: 31 of 36 open PRs). `bin/catch-up-rebase` (fork #862) brings them
back by code: it replays each such PR's own changes onto main and pushes that (as ONE commit on main when the
branch holds the old series, else as a merge of main into the branch; always with a lease on the head it read), and
queues one rebase writer only for a PR whose own changes really conflict. A landing that force-moves main (old tip
kept as a `backup/main-pre-*` tag) is a catch-up too.
On the 11-29 catch-up that is 21 PRs pushed and 9 writers instead of 31 writers.

- **When:** a timer every 5 minutes. A run fetches main, the `fork-follow/pre-*` tags (one per catch-up, on the
  old series' tip) and the landing backup tags (`landingTagPrefix`, default `backup/main-pre-`) into a bare
  clone; only a tag it has not seen makes it read the PR list (one `gh pr list`).
- **Which PRs:** open, on main, not draft, known to be from this repository (`isCrossRepository: false`), a head
  branch that is not main or in `protectedBranches` (default `["main"]`), without a `skipLabels` label, and
  CONFLICTING on GitHub. One try per PR head and main. A PR
  still UNKNOWN, or one tried again later (below), keeps the catch-up pending (next run) for `pendingHours`.
- **Other writers first:** a PR with other writer work is left alone and tried again next run: a queue item that
  is not a lens and works on the PR itself (a `pr` field, a fix or rebase id like `w-fix-<n>`, `fix-red-<n>-…` or
  `rebase-<n>-…`, or a brief line that pushes to the PR's head branch), or such a `started/` record whose task T3
  still lists as live (asked with the filler's `server` settings; when T3 cannot be asked, every such record counts
  as live). An item that only mentions the PR (an install job whose brief names it, `#<n>` in a title) is no writer
  of it. A queued item the filler will
  not start (recorded in `state/blocked.json` or `state/notes.json`, or next to a non-retryable `started/` record) is
  logged once with why it is blocked and is not counted as a working writer. Its own items carry
  `"pr": <n>`. When the head or main moved, its own older `rebase-<n>-*` still in the queue is moved to
  `cancelledDir` (default `<queueDir>/../cancelled`), so one PR never has two. The last check, that move and the
  push or queue item all run under the filler's `filler.lock`, so the filler starts nothing for the PR in
  between (while a filler run holds that lock, it waits for the run to end). **Not seen:** a writer that is not in the
  queue or `started/` (a delegate an orchestrator started directly, a person working on the branch); the push
  lease (below) still refuses to overwrite a branch that moved.
- **The replay:** base = the PR's merge base with main or with an old series tip (either tag kind), whichever
  leaves it the fewest own commits; `git merge-tree --merge-base=<base> main <head>`, with attributes from main (so
  a `merge=union` in main's `.github/.gitattributes` applies). Clean: when the head holds old-series commits (on a
  tag, not on main), ONE commit with parent main and the PR's own commit subjects (a merge would list the whole
  old series in the PR and in a squash merge's message: 12-06, ~1,060 commits per PR); else a merge with parents
  `<head>`, main. The one commit's message lists the own subjects (kept from an earlier catch-up-rebase commit
  after a second force-move); its author is the first own commit's, the others get `Co-authored-by` lines.
- **Checked before the push (content, not only counts):** the commit's tree is the computed result;
  `main..<commit>` is 1 (or the head's own commits + 1) with no old-series commit; in merge mode `<head> --not main`
  has as many commits as `<base>..<head>` (a difference: a criss-cross, or an old series under it); the diff from
  main changes only paths the PR's own commits change (its non-merge commits, and its own merges where a file
  differs from every parent, e.g. a generated file regenerated while merging main, counted only when the merge's
  parents carry no old-series commit outside the replay base: a merge of the rewritten main into the old branch
  that mixed old and new lines stays stray; main's renames since the base, or since its fork point on an old
  series, mapped: an own path main deleted, against every path main added, counts under a stray new name only when
  that is git's only match for it (two plausible new names stay stray); a time-bounded diff, done before the slot
  filler's lock, and neither for a PR with no change of its own nor in a dry run). A PR with no change of its
  own (the result is main's tree, or it has no own commit: main already has it, or all of it is on a tag) is never
  pushed. Any failed check: nothing is pushed, the branch is left, the record says `refused: <why>`, and the
  parent thread is woken and a "## Rebase" comment says so (once per head and kind). A head with no tagged commit
  whose commits over main are not its commits since its fork point (main already has some of them through another
  merge: a criss-cross) is refused the same way before any replay (never merged, never queued for replay).
  Git runs without the host's global and system config (only its credential helpers and name and email are
  passed on, includes followed, read in an empty folder outside any repository so an `includeIf` never depends on
  where the tool was started, and `user.useConfigOnly`) and without ANY of the caller's `GIT_*` variables (every
  one is unset: config by env, identity, `GIT_DIR`, `GIT_SHALLOW_FILE`, `GIT_EXEC_PATH`, `GIT_SSH_COMMAND`,
  `GIT_ASKPASS`, `GIT_TRACE*`, `GIT_SSL_*`, ...; git sees only the ones the tool sets); the committer is passed
  explicitly. The push authenticates with the host config's credential helpers, not with the environment. With no
  `user.email` (nor `GIT_COMMITTER_EMAIL`) nothing is committed, never a guessed login@host. A failed ancestor or
  merge-base check, a git or gh error or a timeout is an error, not "none": that PR is tried again (the others
  still run), and one that keeps failing for `pendingHours` on the same head gets one note to the parent thread
  (with the error) and one "## Rebase" comment in fixed words (git text can hold local paths); never on a PR
  closed, merged, left alone or on another head since (its `errors.<n>` entry is dropped). No network (a name not
  resolved, a connection refused or timed out, an HTTP 5xx; a 4xx, an auth failure or a full disk is an error): one
  log line and exit 0; in one PR's handling that PR is skipped this run, the others still run and the catch-up stays
  pending, also past `pendingHours`. Timer runs in a row with such a blip are counted (`network` in the state; the
  first run without one drops it); from the `networkRuns`-th on (default 6) one note goes to the parent thread, a run
  stopped by it exits 1 with the reason on stderr, and a PR skipped for it gets its error entry reported at once (a
  real error on record stays the one reported). Every run still tries.
- **Push:** with `--force-with-lease=refs/heads/<branch>:<head>` (a compare-and-swap: a
  branch moved on or back since it was read is refused, never overwritten). The head is read again first from
  `refs/pull/<n>/head`; GitHub can leave that ref stale for hours on a conflicting PR, so when it differs from the
  PR list's head the branch is read too and decides (tried again next run only when both differ). A branch not on
  GitHub is "branch gone": left alone, no error record, tried again next run (never marked done: a deleted branch
  closes the PR, so the next PR list drops it; a branch renamed since the list was read is listed under its new
  name). That branch read leaves `refs/pr-branch/<n>` in the clone; each run that reads the PR list (a full page)
  drops those of PRs no longer open (one `update-ref` transaction; a failure is logged, next such run; a dry run
  deletes no ref and logs "would prune N"). A "## Rebase"
  comment (given up after 5 failed tries). Not clean: `<queueDir>/rebase-<pr>-<head7>-<main7>.json`
  (kind `writer`) and its brief in `<queueDir>/briefs/`, naming the files that still conflict and the commands
  that give the writer the same replay with markers (one commit on main with a count check and a lease when main
  was rewritten; the brief forbids merging main then, as does the "do not replay" brief).
  Our queued item whose PR is closed, merged or MERGEABLE is
  moved to `cancelledDir` and its record dropped (while one waits, each run reads the PR list).
- **Never old-series content:** the replay is not used, clean or not (not pushed; a writer item gets the reason
  and no replay commands in its brief, and the state keeps the reason) when no tag covers the PR's fork point (its base from main is an old upstream point under a tag's
  series, or there is no tag at all; its base from a tag is on main too), or when one of its own commits (on its
  head, not on main or any tag) is in a tag's old series by patch-id or by author, date and subject (fork #43: a
  PR from a series older than every tag). A series' patch-ids are kept in `<stateDir>/catch-up-series/<tip>.json`
  (the first time fetches its blobs: a minute or two per tag).
- **Run cap (#1858, #2438):** each push starts CI runs, and a catch-up can push most open PRs at once. Before the first
  push of a run, it counts the GitHub-hosted jobs the repository started in the last 10 minutes and the last hour, of
  every workflow and every event (the slot filler's count, `common/hosted_jobs.py`, and its cache in `stateDir`; GitHub
  blocks a whole repository's Actions for its hosted compute, not one workflow's). A run pushes only while fewer than
  `maxHostedJobsPer10Minutes` (default 80) started in the last 10 minutes and fewer than `maxHostedJobsPerHour`
  (default 320) in the last hour. Each push of its own counts as `hostedJobsPerWriter` (default 10) jobs, so on a quiet
  repository a run pushes 8 PRs, not all of them. The other PRs are held for a later run. Self-hosted and skipped jobs
  do not count. A dry run reads no cache and writes none.
- **A hold is never silent and never endless.** Each run logs one line, and `catch-up-rebase --status` prints it: how
  many PRs are held and which, the counts and how long the oldest has waited. When room opens, the PR held longest goes
  first. A PR held for `maxHoldMinutes` (1 to 1440, default 30) is pushed although the cap is reached, at most one a run
  and only when the cap left the run no room at all, and the log says so. So on a repository that never drops under the
  cap this adds at most 12 pushes an hour (a run every 5 minutes), and with several PRs held each next one waits 5
  minutes more. A count that fails holds the PRs like a reached cap, says so in the same line, and has the same longest
  hold. A held PR keeps its catch-up pending past `pendingHours`, so it is not dropped.
- **`--pr` skips the run cap.** It is one PR, and a merge may wait for it, so it is pushed at once and the log says that
  it did not ask the cap. Its runs count toward the totals the next timer run reads.
- **One PR now:** `catch-up-rebase --pr <n>` (no catch-up needed; e.g. a PR the conveyor blocked for a conflict).
  On a MERGEABLE PR it acts only when the head carries an old series (a writer merged the rewritten main into the
  old branch): with the current main in it, one commit on main with the same tree; after an older main (main moved
  since), its own changes replayed onto main. Both get the checks above; a conflicting replay queues a writer
  marked `keepWhenMergeable`, which the timer does not cancel as "no longer conflicts" (it does once the PR's head
  moved).
  Exit 0: something done now (pushed, queued, or its head recorded); 3: nothing done (not open, left alone, not
  CONFLICTING, a writer on it, to try again, or already handled for this head and this main); 1: refused or
  stopped. While a timer run holds `catch-up.lock`, `--pr` waits for it to end: its caller asks once per head
  and main.
  Exit 3 prints the last log line (why nothing was done) to stderr.
  `--dry-run` logs what it would do and changes nothing (it fetches no blobs for the content check either).
  A failing run (exit 1, "refused" or "stopped") prints its reason to stderr as well as to the log.
- **Config:** a `catchUp` block in this config. No block, or `"enabled": false`: off. The run cap's keys are in a
  top-level `runCap` block beside it (`"runCap": { "maxRunsPer10Minutes": 20, "maxRunsPerHour": 100, "maxHoldMinutes": 30 }`),
  each optional; another key or a value out of range is refused (exit 1, nothing pushed).

```json
"catchUp": {
  "clone": "~/.local/state/slot-filler/catch-up.git",
  "tagPrefix": "fork-follow/pre-",
  "landingTagPrefix": "backup/main-pre-",
  "branch": "main",
  "protectedBranches": ["main"],
  "maxAgeHours": 24,
  "pendingHours": 6,
  "networkRuns": 6,
  "skipLabels": ["do-not-touch"],
  "comment": true,
  "briefHeader": "/abs/path/writer-rules.md",
  "writer": { "priority": 6, "machines": ["main"], "account": "claudeAgent", "effort": "high" }
}
```

`clone` defaults to `<stateDir>/catch-up.git`, `log` to the filler's log; `briefHeader` (optional) is put above
each writer brief (the machine's writer rules). The state question is answered in the script's docstring: once
per head and main (a later catch-up looks at the same head again), the state written after each PR, a run killed after its push finds its own merge and posts the comment
while GitHub still calls it CONFLICTING (the comment's marker stops a second one),
a queue item already in the queue or `started/` is not written again, an old tag on a first run or of a newly watched
prefix is only noted, a
broken state file is refused and kept.

| The run cap meets                    | What happens                                                                                        |
| ------------------------------------ | --------------------------------------------------------------------------------------------------- |
| A second run                         | it counts again from GitHub; only since when each PR is held is kept (`held` in `catch-up.json`)    |
| A run stopped half-way               | each hold is written at once, so no waiting time is lost; pushed PRs are recorded as before         |
| A config without the run cap's keys  | the defaults: 80 hosted jobs in 10 minutes, 320 an hour, 10 a push, held at most 30 minutes         |
| A state file from before the run cap | no PR is held yet: a hold starts now                                                                |
| An empty run list                    | full room                                                                                           |
| A GitHub error on the count          | the PRs are held, the line says why, the next run asks again; after `maxHoldMinutes` one a run goes |

Pushing needs the user's git credentials for the repository (as a
writer's push). Units: a user service `/usr/bin/python3 -I -B <path>/bin/catch-up-rebase --config <config>`
(`Type=oneshot`) and a timer with `OnUnitActiveSec=5min`. Tests: `tests/catch-up.test.py`.
