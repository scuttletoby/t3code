# The fork: settings and install

## Install the fork today

Choose your computer on the [download page](download.md) or use a direct link below. You don't need stock T3 Code.

- [Windows x64](https://github.com/scuttletoby/t3code/releases/latest/download/T3-Code-Windows.exe) — Open the installer.
- [Mac with Apple silicon](https://github.com/scuttletoby/t3code/releases/latest/download/T3-Code-Mac.dmg) — Open the disk image and drag the app to Applications.
- [Linux x64](https://github.com/scuttletoby/t3code/releases/latest/download/T3-Code-x86_64.AppImage) — Make the file executable and open it.

Before opening, [check the download and read about security warnings](#choose-a-desktop-app).
If a link is unavailable, expand **Assets** on the [latest fork release](https://github.com/scuttletoby/t3code/releases/latest)
and use the versioned files below. The download site, package managers, `npx t3` and the installers
in the upstream [installation guide](../user/install.md) give you stock T3 Code.

**Already using T3 Code?** Quit it and stop any background service first. Both use the same data
folder (`~/.t3` by default, including `userdata`). Make a private backup of the whole folder while
T3 is stopped. Opening it can upgrade the database and resume unfinished work. To keep server data
separate, set `T3CODE_HOME` to a new absolute folder before every launch. To go back,
quit the fork and use the original folder with the original build. If you shared the folder, keep
the newer data aside and restore the backup first. Work since the backup won't be in that copy.

**On Windows, the installer can replace your existing app.** Both builds use the same install
folder and uninstall entry. Even with a separate `T3CODE_HOME`, they share the desktop profile,
single-instance lock and `t3code://` links. First launch can also add `t3` to your PATH.
To keep your installed app, try the [standalone ZIP](#command-line-and-services) with a separate
data folder.

### Choose a desktop app

Download one file and compare its SHA-256 with that file's line in **SHA256SUMS** on the same
release. This checks the download, not the publisher. Only proceed if you trust the source and the
hash matches. Stop if your computer reports malware or damage, or your administrator blocks the app.

- **Windows x64** — Use `T3-Code-Windows.exe` or the file ending in `-x64.exe`. Check with `Get-FileHash .\filename.exe`
  in PowerShell, using the downloaded filename. `Get-AuthenticodeSignature .\filename.exe`
  reports `NotSigned`. When you run the installer,
  [SmartScreen](https://learn.microsoft.com/windows/apps/package-and-deploy/publish-first-app)
  may say **Windows protected your PC**. If offered, choose **More info → Run anyway**.
- **Mac with Apple silicon** — Use `T3-Code-Mac.dmg` or the file ending in `-arm64.dmg`. In Terminal, type `shasum -a 256` followed
  by a space, drag the downloaded disk image into Terminal and press Return. After checking the
  hash, open the disk image. For a first install, drag **T3 Code (Beta)** to Applications
  and open it there. For a [separate trial](#trying-the-fork-on-a-mac), leave the existing app in place.
  The disk image is unsigned and the app uses a self-signed certificate.
  macOS may say **“T3 Code (Beta)” Not Opened**
  because Apple could not verify the app is free of malware. For that warning only, if you
  trust the download, choose **Done**. Within about an hour, go to
  [System Settings → Privacy & Security → Open Anyway](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unknown-developer-mh40616/mac)
  for **T3 Code (Beta)** and confirm when prompted.
- **Linux x86-64** — Choose `T3-Code-x86_64.AppImage`. Run `sha256sum T3-Code-x86_64.AppImage`,
  then `chmod +x T3-Code-x86_64.AppImage` and `./T3-Code-x86_64.AppImage`. Keep the original file
  for updates.

There is no Intel Mac, Linux ARM or native Windows ARM desktop build here. Skip the source archives,
blockmaps, YAML files and Mac updater ZIP.

### Trying the fork on a Mac

Both desktop builds share a profile and allow only one running copy per macOS account,
even with separate `T3CODE_HOME` folders. Opening a second copy can bring the first window
forward. For an isolated trial, use a separate macOS account and copy the app to a folder
in that account's home. Open the copy from there.

The Mac app includes its own server. You can open it and
[connect to another computer](#reach-a-server-from-other-devices) without installing Node.js,
Homebrew or developer tools. If your agents run there, choose **Start without an agent** on
the Mac's Welcome page.

## Next steps

- [Start your first thread](#first-start) and check what agents can do.
- [Check for updates](#updates) or [run the standalone server](#command-line-and-services).
- [Connect another device](#reach-a-server-from-other-devices) or [pair a phone](#pair-a-phone).

## Fork settings and reference

See [all fork changes](../../FORK_CHANGES.md) or [browse settings](settings/README.md).

New installs let agents delegate and wait for results. Supervised mode asks before commands and file changes. Local activity reporting, GitHub review
tools and extra model turns for handoff notes start off. Existing installs keep their settings.
Each [setting](settings/README.md) lists its default and where it was decided.

## Where settings live

Server settings are in `settings.json` in the server's `userdata` folder (by default
`~/.t3/userdata/settings.json`). The server reads the file again when it changes; no restart is
needed. Fork settings also have rows on the app's own **Settings → Fork** page (named on each setting's page), grouped into
a few scannable sections (Overview, Agents & capacity, Threads, reviews & updates, and Interface), with
rarely changed settings and tuning folded under one collapsed **Advanced** section, and one line per
feature at the top saying whether it is on, by the same rules as the fork report below
(on a server, a project's override or one thread's handoff entry counts too). A project's overrides are set in **Settings** with that project chosen at the top ("Applying settings
for …", see [project settings](../user/project-settings.md)).

To check what a T3 home has switched on without changing anything, the fork's hidden command
`t3 __fork-report --base-dir <home>` prints it as JSON, each feature with where it is on (the server,
the managed policy's lock, a project's override or one thread's handoff entry). It reads this machine's
managed policy as a start does for settings (defaults and locks); the policy's provider limits are not
applied, and no fork feature depends on them. It never migrates, takes no lock and creates no file, with the one exception below.

Not covered: a T3 that is stopping. Run the report while T3 is running or stopped. A clean stop at
the instant the report opens the database leaves an empty `statev2.sqlite-wal` behind
([#179](https://github.com/scuttletoby/t3code/issues/179)): harmless, since T3 reuses it, but a file
the report created. The report does not remove it: a T3 starting at that moment may already be
using it. When the first open or read fails, the report checks and reads once more, at once; only a
second failure is reported. A stop still tidying the database can fail that second read too: then the
problem names the T3 server process still using the home, and a run once it has stopped reads the
stopped database.

A home with only the old V1 database (`state.sqlite`) reports its database `missing` and names the V1
file in `database.v1Import`: a start would import it. A `userdata` folder the report may enter but not
write (or a home without one that cannot take a new folder) is a problem, since a start would fail.

## Settings

Each fork setting has its own page in [settings/](settings/README.md), named by the setting
(`server.<key>.md`, `projectOverride.<key>.md`, `client.<key>.md`): what it does, its default, whether
that default leaves the machine as upstream's, where it was decided, and how to switch it on. A
setting the fork added and later removed is listed there too.

## Slot filler route (`/api/fork/delegate`)

Lets a program start a delegated task as a given parent thread, so a script (fork-kit/slot-filler)
fills free agent slots and the parent is still woken by each child's end (#870). There is no setting:
the route needs a session token with `orchestration:read` and `orchestration:operate`
(`t3 auth session issue --scopes orchestration:read,orchestration:operate --token-only`), and a
browser request (one with `Origin`) gets a plain `404`.

- `POST /api/fork/delegate` `{parentThreadId, requestId, wake?, task}` runs the server's own
  `delegate_task` (async) with `task` as its input, as the parent thread, the way `lens_start` does.
  Every check of `delegate_task` applies: the slot gate, the model policy, linked environments,
  providers. The `requestId` is looked up first (and again after a refusal): one that
  already started answers with its task whatever the parent's state, so a caller that lost the answer
  asks again safely; one refused for good at its dispatch answers `request_rejected`. With `lookupOnly: true` it
  stops there (`not_found` when nothing started yet, `orchestration_error` when the look-up failed). A start
  in a linked environment needs no active run: under an idle parent the task goes under the parent's last ended run
  whose children can still report (not a stopped one), with no message and no turn. For any other start, a parent
  with no active run gets one short message (`wake`) so it has one. That run is held before its turn while the task is
  started under it, then let go whatever the answer, so even a very short turn cannot end first (#1775). When the
  message has to queue behind another run, the start asks again for up to 40 s. A request wakes its parent at most
  twice per half hour, the second time only when the first wake's run ended and nothing started; after that it
  answers `parent_not_active`. A server restart ends a held run, except one for an automatic update, which keeps it:
  the next server lets it go once it is active (not under `--hold-work`). It answers `200` `{state: "started", taskId,
  childThreadId}`, or `{state: "refused", code, message}` with `404` (`parent_missing`), `409` (any
  other refusal, such as `slots_full`) or `400` (a bad body).
- `GET /api/fork/delegate?parentThreadId=...` (`orchestration:read`) lists the parent's children
  (`taskId, title, status, live, environmentId, childThreadId, providerInstanceId, model`). `parentSettled`
  tells old and new kits whether settlement blocks starts. `parentSettlement` explains the decision.
  Only a delegate whose last accepted settlement was automatic reopens on its next start. Even a linked
  start uses a held wake in that case. An explicit settle or missing history keeps the thread closed.
  A missing, archived or deleted parent returns 404 with `parentGone` and any children still counted.
- `POST /api/fork/delegate/notify` `{parentThreadId, requestId, text}` (`orchestration:operate`) sends the
  parent one message the way the wake is sent: queued after its active run, through the slot gate, once per
  parent, request id and half hour (asking again with the same id never sends a second). `text` is trimmed and cut
  to 1,500 characters. The slot filler's idle alarm and the host kits' alerts use it. With no agent slot free to give
  the parent a run it is held (`fork/heldMessages.ts`, in `fork-held-notifies.json` in the state folder, kept over
  a restart; an outside client's refused `t3_thread_send` is held there too) and sent once
  a slot frees, oldest first per parent; a send that fails then is kept and tried again, under a fresh command
  id when T3 recorded the one before as rejected (it does so for one failed read too), at most 8 times over about 20
  minutes. A delegated task's question held for a slot is sent by the same code. A `503` send asked again gets a
  fresh command id the same way. A held one is given up only when its parent is archived or deleted or all those are
  rejected, each with a log line. It answers `200` `{state: "sent"}` (`held: true` when it is on disk and waits), or
  `{state: "refused", code, message}` with `404` (`parent_missing`), `503` (`orchestration_error`: not sent and not
  saved, or too many are held; ask again) or `400` (a bad body or no text).
- `GET /api/fork/delegate/links` (`orchestration:read`) answers `{links: [{environmentId, label, status}]}`:
  each link's status as `t3_environment_links` works it out (`reachable`, `unreachable`, `expired`), never its
  addresses or access; `503` when the links cannot be read. The slot filler skips an offline machine with it.
- `GET /api/fork/delegate/memory?parentThreadId=...&environmentId=...` (`orchestration:read`, one to 32
  `environmentId`s) answers `{machines: [{environmentId, availableMb, totalMb, pressure, labels, sampledAt,
  learnedCostMb, capacityTier, fileCacheMb, diskFreeMb} |
  {environmentId, error}]}`: each linked machine's memory and disk space, read with `t3_environment_read` over its link as
  the parent thread (concurrently, 3 s each; past that, or on a refusal, that machine is an `error`). `pressure` is
  that machine's memory pressure level, `labels` its placement labels, `learnedCostMb` its
  `agentCostMb` (whole numbers above 0 only; left out when it gives none), `capacityTier` its own. A machine whose read carries no memory (an
  older T3 there) is an `error` with `noMemory: true` (and its `capacityTier`, when it gives one): the slot filler
  can still place it by count unless it needs a fresh reading. When the host reports volumes, `diskFreeMb` maps
  each mount to its free space in whole MiB at `sampledAt`. A configured `diskFloor` requires a fresh reading for
  its exact mount even when the machine has a count cap.
  It starts nothing and needs no parent run;
  `404` (`parent_missing`) when the parent is gone. The slot filler places by memory with it.

## Pull request steps route (`/api/fork/pr-steps`)

Tells a program (the slot filler) each open pull request's next step, so it starts that step itself
(#862, fix 2). No setting: the route needs a session token with `orchestration:read`, and a browser
request (one with `Origin`) gets a plain `404`. It stores nothing: the caller keeps its own
once-per-head record.

- `POST /api/fork/pr-steps` `{repository, configPath, rerunGraceMinutes?, labels?, reviewers?}`
  (`configPath`: the queue config, repo-relative, read at the default branch; `rerunGraceMinutes`
  defaults to the armed sweep's 12; `labels` to `{ready: "fork:merge-ready", blocked:
  "fork:merge-blocked", skip: ["do-not-touch"]}`, and `do-not-touch` always stays in `skip`;
  `reviewers` to `{critical: ["opus", "neon"], normal: ["opus"], light: ["opus"]}`, reviewer tags
  in any case, compared and answered in lower case, two or more for `critical`) answers `200` `{state: "ok", contract: 2, sweptAt, cut, steps: [{number, url,
  title, head, step}]}`, or `{state: "refused", code, message}` with `400` (a bad body), `403` (a
  repository that is no project's of this T3 and no thread links a pull request of, as the armed
  sweep reads them: the server's `gh` login never reads another) or `502` (a GraphQL read failed or
  gave part of an answer: nothing is judged then). `cut`: more than 200 open pull
  requests, or a node GitHub gave that is no pull request read whole: the list is not whole.
- One sweep is two kinds of `gh api graphql` request: the list (50 per page, with each head's checks,
  labels, label events, draft and cross-repository flags, and the queue config) and, for the green
  and the `ready`-labelled heads only, their last 100 comments and reviews, their inline review
  comments and their files (5 pull requests per request); then, per such pull request, GitHub's
  compare of its base with its head and with each read commit (at most 8, taken only from the posts
  the gate counts: an outsider's comment never names one), for its own change, 6 at a time; an
  answer is kept an hour. A compare GitHub does not answer (a timeout, a rate limit, a 5xx) makes
  that pull request `wait` (asked again next sweep), never `unlabel`. A 404 or 422 is never kept: on a
  `ready`-labelled pull request it is a `wait` too (but a read commit's 404: that commit is gone),
  else a change of its own, as is a change of 300 files or more or one with no common ancestor. The same request within two minutes gets the
  kept answer, and one sweep runs at a time.
- The rule throughout: anything unknown, missing, cut at a page or unreadable is a `skip` or a
  `wait` that says why, never `label`. A page with more after it (labels, checks, comments, reviews,
  inline threads) is a `skip`; a check run that finished without a passing conclusion is never green.
- The steps, in order: closed, merged, a head in another repository (or GitHub did not say), a
  read cut at a page, draft or a `skip` label: `skip`. Both the `ready` and the `blocked` label:
  `unlabel` (blocked wins; the conveyor would merge on the ready one). The `blocked` label: `unblock` once the head
  is newer than that label and GitHub says it merges (the filler takes the label off, and the pull
  request goes on to CI and lenses), else `rebase` (`conflicting` says whether GitHub sees a
  conflict). The `ready` label: its lenses are read again (below): a clean round on this head, or on
  a commit with the same own change (the head only merged its base), is `wait` (the conveyor has
  it); anything else is `unlabel` (the filler takes the label off), but past the round cap a
  person's label stays only while a valid override comment (`<override prefix> <head sha>:`)
  names this exact head (never by commit date: whoever commits sets it). A `ready`-labelled head
  that is red or conflicts is `wait` too: the conveyor has it, and one it cannot merge gets the
  `blocked` label from it, which then answers `rebase`. A conflict: `rebase`. Then the
  config's required checks but its head check, judged by the armed sweep's judge: running or not
  started, or red inside the re-run grace: `wait`; red after it: `fix` with the failed check runs
  and their pages (and each red required check without such a run, with no page). A config that
  requires no check but its head check has no CI to wait for: the lenses decide.
- A green head goes to the review rules of the config (the gate's ports), when the gate is enforced
  (`mode: "enforce"`, else `skip`): the lenses of its files. A report counts as the gate counts it
  (a lens author, no bot) and is keyed by lens and reviewer (its `reviewer:` field naming one known
  tag, matched whole: `opus-2` is never also `opus`): one reviewer's newer report never stands for another's. A post the gate reads as a broken
  report (`NO_HEADER`: a prose first line, then a header) or a newest report that was edited or
  hidden is a `skip` (a person reads it). The round counts each own change once: a head that only
  merged its base (a rebase or catch-up merge) is no new round. Past `rounds.max` it is a `skip` (a
  person decides), never `label`. A critical change needs each lens reported on this head by every
  `critical` reviewer; a normal or light one by any reviewer. Findings of each (lens, reviewer) are
  read from its newest report on this head; a report on another head (even a newer one, a slow
  run of an older head) never clears or adds one here, but a newer edited or hidden report (its
  head unread) is a `skip`. An earlier blocker or major stands
  until the same reviewer reports that lens on this head (a reviewer no tag names: `skip`). Missing
  reports: `lens` with the round, the lens names and `pairs` (`{lens, reviewer}`, reviewer null for
  any of the weight's). All reported: any blocker or major on this head, of any lens, is a
  `fixRound` with the findings, but at the last round a `skip` (a person decides); none is `label`
  once GitHub says it merges. A report without a findings section, a file rename (GitHub names no
  old path), more than 100 files or a config the gate refuses is a `skip` saying why.
- One answerer per blocked or conflicting head (#880 S4). Each such row (not a `skip`) also has
  `answer: {by, why}`, decided from the armed sweep's last report: `writer` (with `threadId`) while
  the sweep, `on`, follows the pull request and woke a live thread that links it; `pending` while
  the sweep has not judged that head yet; else `filler`. A `rebase` that is not the filler's is a
  `wait`, and catch-up-rebase queues no writer for it. The writer has 30 minutes from its wake: a
  head that has not moved by then is the filler's. A head answered `filler` stays the filler's, and
  the sweep wakes nobody for it, nor for a blocked head no linking thread is live for while a filler
  asked for that repository in the last 30 minutes. This is held in memory: after a T3 restart the
  sweep may wake a writer for a head the filler took just before it; the push leases keep the two
  from overwriting each other.

## Update barrier route (`/api/fork/update-barrier`)

The update pause barrier ([#886](https://github.com/scuttletoby/t3code/issues/886)): a program on this
machine raises it before an update stops T3, waits until every thread is at a safe point, and lifts it
after. golive and the built-in updater raise it. There is no setting: only a loopback caller with no
proxy or browser headers that sends the home's token gets an answer (anyone else a plain `404`, a
local caller without the token `401`). The token is `secrets/update-barrier-token.bin` in the state
folder (mode 0600, made at the first start), sent base64url-encoded as `Authorization: Bearer <token>`.

- `POST /api/fork/update-barrier/raise` `{by, targetVersion}` closes the work gate: no new turn,
  launch, scheduled run or delegation starts, they wait. The barrier is recorded in
  `runtime/work-held-for-update.json`. Raising again keeps the first barrier (`alreadyRaised: true`).
  `409` `{state: "refused", reason}` when some work does not go through the gate, the last update's
  held work has not all started, or under `--hold-work`.
- `GET /api/fork/update-barrier` answers `{raised, barrier, paused, startingWork, notPaused: [{threadId,
  title, why, since}], cannotTell, onlyInUse}`. `paused` is true only while raised, with nothing
  still starting through the gate, every terminal idle (below) and every thread at a safe point: no tool call or background work of its own session running,
  no approval or question open, no turn starting. A delegated child (it is judged on its own thread),
  a thread wait and a held tool call (below) are safe points, and so is a turn between model outputs
  on a provider whose next call is held. A turn on any other provider is paused only once it has
  ended; until then it is named with "no safe-point hook". `503` when thread state cannot be read.
  While raised, each read also records the threads' live runs in the barrier (the runs a stop would cut).
- `POST /api/fork/update-barrier/lift` opens the gate again, or answers `"none"` with no barrier up. An
  automatic update's own hold, if one is on, stays. The answer is the resume check:
  `{state: "lifted", heldRuns, runs: [{threadId, runId, outcome, why?}]}`. `heldRuns` were saved while
  work was held and start now. Each recorded run reads `continues` (its restart continuation starts
  now), `running` (no stop cut it), `ended` (it finished by itself) or `not-continued` with a reason.

- `POST /api/fork/update-barrier/ended` `{threadIds, before}` is for a caller whose wait ran out. It
  answers `{ended: true}` once what `notPaused` named for these threads is over: their work from before
  `before`, and their terminals by the same rule as `paused`. `{ended: false}` after 20 seconds means
  ask again. `{ended: null, cannotTell}` means T3 cannot tell.

**Terminals.** An update ends every terminal, so each must be idle. T3 looks at processes, not at what
was typed, so every shell counts the same way. A terminal is idle when two process scans at least a
second apart both show no command of its shell, and nothing was typed or printed in between. What a
command is, one rule decides for this check and for the app: any child of the shell, except an async
prompt helper. That is a child with the shell's own name, without a child of its own, while the shell
has the foreground; on Windows there is none. A failed resource monitor does not matter as long as `ps`
(PowerShell on Windows) gives a full table. Terminal input closes before the last scan: what is typed
after that waits for the lift, and goes only to the terminal it was typed in. A status that is not
`paused`, a status that is cut off and the lift all open input again. What this does not see:

- A half-typed line is lost at the update.
- Work the shell does itself, with no child process and no output, does not hold an update: a plain
  `read`, or a loop of shell built-ins only. The same goes for a silent background subshell that runs
  only shell built-ins: it looks like a prompt helper. One that runs a real command holds, unless both
  scans fall between two of its commands.
- Work that left the shell is not seen and stops with the service: `setsid`, `(command &)`, a detached
  `tmux` or `screen` job.
- A shell that prints all the time (a clock in the prompt) holds every update until that terminal is
  closed.

Every terminal in the way is named with its thread, the reason (a command running, in use a moment ago,
or T3 cannot tell) and what to do: close it, or update by hand. `onlyInUse` is true when nothing but
terminals used a moment ago is in the way. An idle shell that redraws after a resize counts as used, so
golive's last look before the stop asks once more then, and refuses if the answer is still not `paused`.

`cannotTell` is set when nothing else is in the way but two scans in a row failed or did not show the
shell. That is neither idle nor ended. Waiting does not help, so golive's run ends with that text,
lifts the barrier at once and does not raise it again. The built-in updater does not raise it while it
gets that answer.

**A restart behind the barrier.** A server that starts while the marker holds the barrier boots behind
it: restart continuations, held work and new work all wait at the gate until the lift, then start
once. A second restart, or a rollback to a build with this rule, boots behind it again. A build
without it reads the marker as a plain update hold, so its continuations start at once. A lift that
dies half-way leaves a plain update hold: the next start begins the held work once, after the update
commits. A missing, unreadable or invalid marker boots open. So does one older than 2 hours. A barrier
nobody lifts lifts itself 2 hours after it was raised, in the running server or at the next start, and
logs a warning.

**Safe points: Claude and Codex.** While the barrier is up, a Claude or Codex run's next tool call (a
Claude sub-agent's too) waits in its PreToolUse hook before it starts, so the run stays running and a
stop writes its continuation; after the restart the agent asks for the call again. A call already
running finishes. On Claude the account order's clean pause still refuses first, and is asked again
after the lift. The call goes on at the lift or the self-lift; a stop of the run ends the wait, and a
wait that cannot be read, or a hook that fails, lets the call run. The supervisor takes no progress
sample of a held run, so it never reads as silent.

Codex gets its hook in each T3 thread's own config, as an `mcp_tool` hook on T3's server (a tool no
model is shown), trusted by its hash in the same config: Codex runs a hook given there only when that
config trusts it. The hook's timeout and T3's server timeout are both past the self-lift. A Codex
thread counts as held only once the hook of its current load has reached T3, the proof that Codex runs
it (with Codex hooks turned off it never does); until then its turn pauses only once it ends. Its first
call after the barrier goes up still waits at the hook, and proves it. Codex writes the id of the thread
it runs the hook for into the call itself (`_meta.threadId`), and T3 compares it with the thread it
loaded. So a native sub-agent, which has a copy of its parent's hook, proves nothing: its call goes on,
and the parent waits for it. A call without that id, or from an older load, is not held either.
Antigravity and the other
providers have no hook T3 can give a session (Antigravity reads its hooks from one profile file, the
machine's guard hooks), so their turns pause only once they end.

## Machine drain route (`/api/fork/machine-drain`)

Drain this machine before it goes away ([#884](https://github.com/scuttletoby/t3code/issues/884) S3).
Callers and answers follow the update barrier's rules above, with its own token,
`secrets/machine-drain-token.bin`. **Settings → Fork → Drain this machine** appears when the selected
computer has a linked computer or an active drain. It drains and undrains the selected machine over `fork.ownerAct` (an owner's drain; its Undrain ends a sleep's
too). The desktop sends its own machine's sleep (`start {trigger: "sleep"}`) and wake
(`end {onlyTrigger: "sleep"}`) in order, and its start counts as a wake, so a sleep's drain whose
wake never came (the app quit or crashed asleep) ends then. A desktop with a WSL backend sends
nothing (the token is not in its state folder). Moving the drained threads (S4) and CI runners
(S5) come later.

- `POST /api/fork/machine-drain/start` `{by, trigger?}` drains it. `trigger` is `owner` (the
  default) or `sleep`. The work gate closes as under the barrier, and the drain is kept in
  `runtime/machine-drain.json`. This machine's placement facts then say it is not available, the
  drain's reason first, so other machines' placement and the full-machine spill pass it over. A new
  `delegate_task` or `t3_thread_launch` here, or one a linked machine sends, is refused `slots_full`,
  so a worktree child goes to a linked machine with room and a sender tries the next machine. A
  message into a thread, `create_threads`, a scheduled run or a continuation waits at the gate.
  Draining again keeps the first drain, except that an owner's drain takes over a sleep's.
  `409` when some work does not go through the gate or the file cannot be written.
- `GET /api/fork/machine-drain` answers `{draining, drain, drained, startingWork, notPaused}`, read as
  the barrier's status: `drained` is true once nothing starts through the gate and every thread is at
  a safe point, so the machine may go.
- `POST /api/fork/machine-drain/end` `{onlyTrigger?}` undrains it: the file goes first, then the gate
  opens unless an update hold or the barrier still holds it, and work an update held starts. A wake
  sends `{"onlyTrigger": "sleep"}`, which leaves an owner's drain on (`state: "none"` with that
  drain). `409` when the file cannot be removed: the machine stays drained.

**Machine room** (`POST /api/fork/machine-room`, [#2855](https://github.com/scuttletoby/t3code/issues/2855)) lets a
linked machine do this for the [slot filler's make-room](../../fork-kit/slot-filler/README.md#make-room). Only a peer link
with full access may call it; everyone else gets a 404. `hold` drains as an owner's drain named `slot-filler make-room`,
`release` ends only a drain of that name, `status` lists the running threads, and `stop` ends one delegated child's turn
and process with upstream's force stop. An interrupt would not do: its effect waits at the gate the drain closed. `stop`
answers `kept` where a later message could not bring the work back. The filler asks its own T3
(`POST /api/fork/delegate/room`), which asks the linked one; there `continue` sends the stopped child its message as a
`t3_thread_send` of its parent.

**State.** A drain has no time limit. A restart boots drained, as long as the file is there:
continuations and held work start at the undrain. A file that cannot be read boots drained too,
since one was written only for a drain. A machine that drops while drained stays drained when it
comes back. Its parents get the machine-lost notice as before (P10).

## Machine facts on `t3_environment_read`

Placement design row P3 ("facts out"). `t3_environment_read` returns two optional fields beside
upstream's, for this machine and for a linked one (the read is forwarded there as before):

- `hostResources`: CPU load, cores, memory and disk space, the snapshot the app's load balancing already
  samples. This is the result field of upstream PR #34293, which was closed upstream without
  merging; the fork carries the field (same name and schema) from its own file,
  `apps/server/src/fork/environmentFacts.ts`. Not carried as it was: its export in
  `McpHttpServer.ts`, its test lines in upstream's test files and its new tool description, since
  the fork adds no lines to those files (its tests are in fork test files instead), and the tool's
  dependency on the sampler (the fork's file finds it, and the slot gate, without one, so no
  upstream test needs a new mock).
- `placement`: `labels` (that machine's `placement.labels`, then each line its `factsCommand`
  printed, trimmed, lower-cased and without repeats), `available` and `reason`, and, from the
  agent slot gate's own status read (the one `wait_list` shows):
  `runningAgents` (running, starting or holding a slot), `slotsFree` (`null`: no machine limit),
  `memoryFloorMb` (`agentSlots.minFreeMemoryMb`, `null`: none) and `freeMemoryMb`. `hostKey` is
  the same on every server of one host, so placement counts that host's room once
  ([placement](placement.md#when-this-machine-is-full)). `factsAt` is when they were read. `available` is `false` when every machine slot is in use or free memory is
  below the floor, or when the machine's own word is no: its `factsCommand` said not available
  (row P4; a non-zero exit, no answer within 5 seconds, or no process runner on that server), or
  its `placement` setting is not valid there (then `labels` is empty too). Each "no" keeps its
  reason, the slot gate's first; the counts stay. With `agentSlots` off it is `true`, with a
  reason and no counts: the machine sets no limit and does not count its agents. With no
  `factsCommand` set, only the slots decide.
- `usage` (fork issue 1146): this machine's provider accounts for the fleet's Usage tab, below.
  Left out on a server without a provider registry or usage hubs. Placement never reads it: a
  `usage` it cannot decode never refuses a machine.
- `agentCostMb` (#882 S8): this machine's learned memory cost per agent start, by capacity kind
  (`agent-writer`, `agent-light`), from its host kit's `heavy facts --kind K` (`memory.costMb`).
  The slot gate reads the kit in the background at most once a minute and the read takes its last
  answer, so a slow kit never slows the read. Left out with no kit, or before its first answer.
  Placement never reads it either; the slot filler gets it through the memory route above.
- `fileCacheMb` (#2855): on Linux, the part of its available memory that holds file cache. Windows counts a WSL
  distro's cache as used, so the slot filler needs it to judge a start there. Left out elsewhere.
- `capacityTier` (#2459): the tier of this machine's capacity gate, from the same `heavy facts`
  answers: `full`, `machine` or `macos` (t3-capacity can say OK; `macos`: the kit installed per user
  on a Mac, fork-kit/heavy/README.md "macOS, per user"), `windows` (no capacity kit exists for
  Windows, by design; constant, so also the first read after a restart gives it), `basic` (it never
  says OK), `none` (the kit is missing on a system that has one: a fault), `unknown` (no answer yet,
  or none names a tier). The slot filler sends a writer, or an item with `capacityMb`, only where it
  is `full`, `machine` or `macos`, or `windows` with a fresh memory reading: there free memory alone
  decides, by the filler's own check and then this server's slot rule. Elsewhere its tests would wait
  on a gate that never opens.

When the slot gate cannot be read (its count read fails or takes longer than its own limit, the
gate is not running, or the settings cannot be read), `placement` says `available: false` with a
reason and gives no count, so an agent never sees a guessed "slots free". A linked machine on an
older T3 leaves both fields out, which means "no facts", never a failed read. The host sample has its
own limit (2 seconds), and it and the slot count are read at the same time. With agent slots off, a
slow sampler leaves out `hostResources` without delaying `placement`. With them on, the gate's own
count reads the same sample for its memory floor, so a hung sampler also gives `placement` "not
available" (the gate could not count) after 6 seconds, the same answer the gate gives at launch. Facts are never stored: each read measures again, except a `factsCommand` answer, which is kept
in memory for 15 seconds (a restart forgets it, and a run every reader stopped waiting for is
stopped and kept by none). `factsAt` is the time of the read, so a cached `factsCommand` answer
in it can be up to about 15 seconds older. A slow `factsCommand` delays the read by up to its 5
seconds, or about 6 for a program that ignores the stop (it is killed one second after it); it
runs beside the slot and host reads. Its answer is read when its output closes, so a program that
leaves a background child holding the output reads "did not answer within 5 seconds".
The gate's status read does its own clean-up first (it drops used-up slot holds of waits, the same
step `wait_list` runs); the facts read gives that status read at most 6 seconds (the gate's own
count limit plus one), so a read can take that long on a busy machine, and it changes nothing but
those spent holds. `available` and `slotsFree` count the
machine limit and the memory floor only: the per-account limits of `agentSlots` are not in them, so
a machine with free slots can still refuse a task for one account; the later placement rows check
the account at launch (the gate does). The fields are part of the tool's result, not of the tool
list an agent loads, so the tool context budget is unchanged.

When placement reads a linked machine's answer (`factsFromAnswer` in the same file), it decodes it
with these schemas: no answer (the machine did not answer) or neither field is "no facts", as
above; an answer they refuse is "facts not
valid", and the machine is refused, even when it is named. This machine with no CPU and memory
sample (no sampler, or one that cannot measure CPU) is still a place for work when every other
rule passes, ranked last; a linked machine without them is not. Its weight still counts (`manual`
or an unknown word keeps it out), and so does upstream's 5 % free-memory limit when memory was
measured. With agent slots on, its gate checks again at launch; with them off, nothing checks,
as in upstream's own launch on this machine.

## Usage across linked machines

Fork issue 1146. While the server the app is connected to has a linked machine (Linked
environments in Settings → Labs, and at least one link), the Usage tab's limits start with
**Across linked machines**: every provider account of that server and of every linked machine,
once each. Without a linked machine nothing is added and the tab is upstream's.

- **Read where they live.** Each machine reports its own accounts in its `t3_environment_read`
  answer (`usage`, above): its providers with limits (as its own Limits show them) and the
  accounts of its usage hubs. The server the app is connected to asks each linked machine for that
  read over the existing link, the read placement makes: no new tool, credential or token. Sources
  are one list in `apps/server/src/fork/fleetUsage/usageSnapshot.ts`; a new kind of usage (such as
  the Antigravity usage command) joins it as one more entry.
- **Once each, without the id.** An account is matched across machines by a hash of its stable id
  (the provider's e-mail or credential fingerprint, with the workspace, as upstream's Limits key
  it); no e-mail, fingerprint or instance id leaves the machine. It is named as the provider shows
  it (the instance's name and the plan). A machine that reports the login without its workspace
  (Codex reads it only with its limits) counts as the same account when that login has one known
  workspace, as upstream's Limits match it; with two it is shown per machine (also from a machine
  on an older version, which sends no hash without the workspace). An account with no
  stable id is shown per machine, never merged. The hash is not salted (every machine must compute the same one), so it hides the id
  from a casual reader, not from someone who already guesses the e-mail.
- **Fresh or unknown.** The shown reading is the freshest one from a machine that answered now; its
  age counts on that machine's own clock, so machines with different clocks are not mixed. A
  reading older than 30 minutes, an account the provider gives no limits for, and an account only
  on a machine that did not answer are grey "unknown" with why, never 0 or 100. A machine that
  does not answer within 10 seconds, or whose version does not report usage, is unknown with why;
  its accounts from its last answer stay listed, unknown. When the server the app is connected to
  stops answering, the tab keeps its last answer but ages it on the app's own clock, which ticks
  every minute: past 30 minutes an account is unknown, never its old numbers, and from a missed
  refresh on the machine lines say how long they have not been refreshed. A machine relinked while a round runs is
  unknown until the next round (at most a minute).
- **Cost.** Nothing runs while nobody looks. One round asks every linked machine at once and serves
  every reader for a minute; the tab asks once a minute while it shows. Nothing is stored: the
  last answers live in memory until the server stops.

## Using the fork

### First start

On the Welcome page, choose **Set up** next to one provider and sign in with your own account.
To look around first, choose **Start without an agent** and set one up later in **Settings → Providers**.
Choose **New thread** to see project sources and existing projects. Choose **Local folder**
to work in a folder on your computer. Shift-click **New thread** to stay in the current project.
One computer and a provider account are enough. GitHub is optional.

Choose a provider and model for each thread. Before sending, open **Supervised** under the message
box to choose what the agent may do. Supervised asks before commands and file changes.
Full access allows both without prompting. Change the default for future threads in
**Settings → Threads → New threads → Permissions**. The [permission modes guide](../user/permission-modes.md)
describes each mode and lists the upstream default.

New sessions suggest delegating reviews and re-checks. To ask agents to work alone unless you
request help, turn off **Settings → Fork → Let agents delegate without asking**. This changes
the instructions for new sessions. Automatic review rules stay off. [Agent waits](settings/server.waitFor.md)
start on and can wake a thread when work finishes. The permanent Assistant starts off.
If enabled, the Assistant
waits for a usable Claude or Codex account and uses the same server permission setting when
created. It prefers Claude, keeps its model and sends no prompt on creation. Check the model
before sending your first message. The provider's built-in tools remain available.

- The [local activity check](settings/server.activityProbe.md) starts off. Enabling it lets local
  programs read active thread titles and command descriptions without signing in.
- [Review tools](settings/server.reviewRules.md) start off. After setting up GitHub, choose
  **Use recommended review rules** in **Settings → Fork** and check the reviewer models.
- Long ordinary and role threads keep recent messages and state across a [handoff](settings/server.handoff.md).
  **Settings → Fork → Advanced → Who writes the handoff note** starts at **No one**.
  **Agent (paid turn)** spends an extra model turn, even while idle. Select **No one** to stop.
  The Assistant skips the writing turn.
- [Agent limits](settings/server.agentSlots.md) still apply and can delay scheduled work or refuse
  new agents. You still choose when to restart the desktop app.

An [upgrade](updates.md#state-runs-again-stops-half-way-old-or-empty-state) keeps earlier defaults
and explicit choices. Check permissions before sending a message in an existing installation.

### Updates

New desktop installations offer every new release and let you choose when to restart.
To limit offers to one in 24 hours, turn on
[**Settings → Fork → Offer app updates once a day**](settings/client.desktopUpdatesOncePerDay.md).
**Settings → About → Check for Updates** always checks immediately. To disable desktop checks,
launch with `T3CODE_DISABLE_AUTO_UPDATE=true` in the app's environment.
**Settings → Fork → Automatic updates** controls a separate background service. On new installations
it updates when idle unless another program handles updates. Existing installations keep their choices.
To opt out of product analytics, set `T3CODE_TELEMETRY_ENABLED=false` before launch.

### Command line and services

For the standalone server, check the `-linux-x64.tar.gz` or `-win32-x64.zip` against **SHA256SUMS**
and extract the whole archive. Open a terminal in the folder containing the executable. Run
`./t3 serve` on Linux or `.\t3.exe serve` in PowerShell. Keep pairing details private.
Press **Ctrl+C** to stop the server. On either platform, use `--base-dir` with a new absolute
folder to keep your trial data separate.

For example, open two PowerShell windows in the folder containing `t3.exe`. Leave the first
command running while you run the second in the other window.

```powershell
# First terminal
.\t3.exe serve --base-dir "$env:LOCALAPPDATA\T3 Trial"
# Second terminal
.\t3.exe pair --base-dir "$env:LOCALAPPDATA\T3 Trial"
```

This link works only on this computer. For a phone, stop the trial server and follow the
[network steps](#reach-a-server-from-other-devices). Keep the same `--base-dir` on `serve --lan`,
`pair` and, if you install a service, `up --lan`. Without it, `pair` can find a different server
or none at all.

If Linux warns that browser previews are blocked, see [browser setup](../user/remote-access.md).
For a machine that already runs a boot service, use the [switch and rollback guide](go-live.md).

### Reach a server from other devices

[Pair a phone](#pair-a-phone) or another computer directly. LAN and Tailscale work without an
account, even when the relay is down. Keep the host awake and set up your provider there.

Desktop and standalone releases also offer [T3 Connect](../user/remote-access.md). It is off by
default. Sign in separately in the fork, even if you used the stock app. You can publish agent
activity for phone alerts, open a managed tunnel for remote access, or both. The tunnel carries
your app traffic through Cloudflare. For alerts alone, keep your direct pairing and follow the
steps below.

Use the CLI that came with the running server. To use Connect independently in both stock and
fork builds, give them separate, fresh homes. A shared or copied home has the same environment
ID, so signing into the same account lets either build revoke that account’s relay record.

1. On a **trusted private network**, run `./t3 serve --lan` on Linux or `.\t3.exe serve --lan`
   on Windows from the extracted folder. Leave it running. This opens a network listener. Keep it
   behind a firewall and don't forward its port from the internet.
2. In a second terminal in that folder, run `./t3 pair` or `.\t3.exe pair`. In the Mac app, choose
   **Settings → Environments → Add environment → Remote link**. Paste the entire **Pairing URL**
   into **Host** to fill both fields. If entering them separately, keep the address prefix
   (including `http://` when shown) and port. A bare host and port can make the app try HTTPS
   on an HTTP server. Choose **Add environment** and check for **Connected** in **List**.
   Keep the URL private. Use a fresh code for each device. The default code gives broad access,
   including terminal and file access, and expires in five minutes.
3. For an [unattended host](../user/background-service.md#platform-support), stop the foreground
   server first. From the same folder use `./t3 up --lan` or `.\t3.exe up --lan`. Linux needs
   systemd user services and lingering to stay up after logout. On Windows, `up --lan` sets up
   a scheduled task for your account. It starts at sign-in and checks every minute to restart
   a stopped server. To run while signed out, follow the [Windows Server walkthrough](windows-server.md).

Pairing lets **you** use the server's projects and threads. Only if **agents** on one machine
should reach another, use [Settings → Environments → Linked environments → Link](../user/remote-access.md#link-another-environment)
on the source machine. Start with read-only access. Links are one-way unless you also link back.
Each machine keeps its own data folder and provider logins.

**From source.** Same as upstream's [development setup](../operations/00_development.md#first-checkout),
with this repository:

```sh
git clone https://github.com/scuttletoby/t3code
cd t3code && vp i && vp run build:desktop
node apps/server/dist/bin.mjs
```

A build made this way does not know it is the fork: its `t3 update` and `t3 service install` would
fetch upstream's releases. Do not use them on it; update it with `git pull` and a rebuild.

### Pair a phone

Use the regular T3 Code app from the [App Store](https://apps.apple.com/us/app/t3-code-remote-claude-more/id6787819824)
or [Google Play](https://play.google.com/store/apps/details?id=com.t3tools.t3code).
There is no fork download for iPhone. The separate [Android build workflow](phone-build.md) is for maintainers.

1. Join the same trusted Wi-Fi as the computer. In the desktop app, turn on **Settings → Sharing & access → Network access**.
   After the restart, return there, choose **Create link** and select the local network address for the QR code.
   For a standalone server, use the [network and pairing commands](#reach-a-server-from-other-devices) to show its QR code.
2. On the phone, tap **Connect locally instead** and allow local network access if asked.
   Scan the QR code in the app or enter the computer's address and code. Then tap the checkmark.
   Keep the code private. A loopback address points to the phone itself.
3. For each additional computer, go to **Settings → Environments → Add environment** on the phone
   and use a fresh link from that computer. Linking computers for agents does not pair your phone.
   To revoke access, remove the phone under **Sharing & access** on that computer.

Away from home, join the phone and computer to your own [Tailscale network](../user/remote-access.md#tailscale-https).
With MagicDNS and HTTPS certificates enabled, turn on **Tailscale HTTPS** under **Sharing & access**
and choose that address when creating the link.
On a running standalone server, use `./t3 pair --tailscale` or `.\t3.exe pair --tailscale`.
This sets up Tailscale Serve, which stays on after pairing. No router port forwarding is needed.

**Optional [background alerts](../user/mobile-notifications.md) with direct chats**

1. On desktop, choose **Sign in to T3 Connect** at the bottom of Settings. In setup, turn off
   **Publish this environment**, leave **Publish agent activity** on and choose **Continue**.
   You can also change these under **Sharing & access**. On a standalone host, run
   `./t3 connect link --publish-only` (Windows `.\t3.exe connect link --publish-only`), sign in,
   then start or restart the server.
2. Sign in to the same account in the store app. Enable **Settings → Notifications → Device
   Notifications** and allow system alerts. Keep your LAN or Tailscale route for chats.

Clerk handles sign-in. T3’s relay gets the host identity and connection details, device and push
registration, notification preferences, project and thread titles, IDs, model, status, time and a
link to the thread. Activity updates omit chat messages and files. Titles can still reveal private
information. To stop sharing, turn off both switches before signing out or run `./t3 connect logout`
on a CLI host. Signing out of a client alone leaves the host link in place.

The store apps show the host's threads without the fork's custom assistant face, calm view or
thread role controls.

## Other fork pages

Each page in this folder ([docs/fork/](.)) covers one topic, which its title names; a pull request that
adds a page adds no line here. Outside it: [`.github/fork-fleet.md`](../../.github/fork-fleet.md) (the
fleet runners and `CI_RUNNERS`), [`fork-ci/README.md`](../../fork-ci/README.md) and
[`fork-kit/README.md`](../../fork-kit/README.md) (CI actions and host kits).
