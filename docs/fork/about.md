# About this fork

Fork only. T3 Code gives every coding agent one fast interface. This fork is for the next step:
many agents, on several machines, on plans with limits, working while you are away. It adds an
assistant you talk to, threads that hand off instead of compacting, limits that protect your
machines and your subscriptions, and reviews agents start themselves.

This page is the one list of what the fork adds and why. A feature with no tag is merged on `main`;
_coming soon_ marks what is not, and [Coming soon](#coming-soon) lists the rest. Every setting with
its default is in [Fork settings](settings/README.md). Every change, one file each, is listed from
[FORK_CHANGES.md](../../FORK_CHANGES.md).

## What it is

This fork is [T3 Code](https://github.com/pingdotgg/t3code) with a thin set of changes on top, for
people who run many coding agents on their own machines and plan limits. Everything upstream ships
is here too: workflows, linked environments, the Environments map of your machines and the resume
after a usage limit are upstream's, and the fork builds on them.

- **It follows upstream.** Once a day, fork-follow rebases the fork's changes onto upstream's newest
  release tag, runs the tests, and releases only when they pass. On trouble it opens one issue
  instead.
- **Versions** are upstream's version plus `.fork.<n>`, for example
  `v0.1.12-nightly.20261121.5051.fork.1`: the first fork release built on that upstream release.
- **Defaults.** The Assistant, agent limits and several other features start on. See the
  [first start guide](README.md#first-start) and [individual defaults](settings/README.md).
- **Thin.** Fork code lives in its own files where it can, so following upstream stays cheap.

## Install and update

See [Install the fork today](README.md#install-the-fork-today) for desktop downloads, standalone
servers, signature warnings and how to go back. [Desktop updates](README.md#updates) and automatic
updates of a background service are separate.

## What it adds, and why

Most settings are on the app's **Settings → Fork** page, grouped by what you want to do. The top row,
**What the fork has on**, lists every feature with on or off. "Settings file only" means the setting
has no row yet: set it in `settings.json` ([where settings live](README.md#where-settings-live)).

### The assistant

- **One thread for everything.** The assistant is one long-lived thread, one click away in the
  corner of every page, that you talk to across all your projects. It reads your threads and starts and messages
  work in any project, so you ask in one place instead of hunting for the right thread. T3 keeps it by
  default, preferring Claude and falling back to Codex. See [Assistant settings](settings/server.assistant.md).
- **What it can do.** Its [profile](assistant.md) limits T3 tools to reading, starting and
  messaging work. It excludes outside MCP servers. The provider's built-in tools, including file
  and shell tools, remain available subject to the thread's permissions.
- **It finds your orchestrators.** With `t3_thread_roles` it lists each project's orchestrator and
  messages it, without guessing from thread titles. Always on (read only).
- **It reads like a chat.** In the assistant's thread, replies are bubbles with a small face, on web
  and phone, so it feels like texting one helper, not reading a work log. Settings → Fork →
  Assistant chat view (on by default; nothing changes until a thread is the assistant).
- **Mail and calendar** _(coming soon)_: simple tools for the assistant, read-only first
  ([#879](https://github.com/scuttletoby/t3code/issues/879)).

### Orchestrators and long threads

- **Handoff instead of compaction.** When a thread gets big, or sits idle while its prompt cache is
  about to run out, T3 starts a fresh session in the same thread with a written handoff. The thread
  keeps its id, its running sub-agents, its watched pull requests and its waits, so a long-running
  orchestrator stays small without losing track of its work. **Hand off now** in a thread's menu
  does it at once. Settings → Fork → Fresh session instead of
  compaction ([handoff.md](handoff.md)).
- **Thread roles.** Name one orchestrator per project from a thread's menu (**Role**); T3 sets the
  assistant when you switch it on. Roles are what the calm sidebar, the assistant and the badges in
  the thread header read, and an orchestrator can pass its role to another thread of its project
  (`role_pass`). The list is in Settings → Fork → Calm sidebar.
- **Lanes: sub-orchestrators.** A lane is a long-lived child thread under a project's orchestrator
  that owns one kind of work, such as the pull request queue, so one thread no longer does
  everything or spends every token. The settings, the lane store and the lane tools (`lane_start`,
  `lane_stop`, `lane_board`, `lane_claim`, `lane_release`) are merged; settings file only (`lanes`).
  Lanes that are switched out on a schedule are _coming soon_
  ([#1156](https://github.com/scuttletoby/t3code/issues/1156)).
- **A watch on your sub-agents' pull requests.** A pull request a delegated sub-agent links is
  watched for its parent, so the parent hears about its CI and merge without asking each time.
  Settings file only (`childPullRequestWatch`).
- **No result left unread.** `task_list` lists a thread's delegated tasks whose result it has not
  read, and its running sub-agents. Always on.

### A calm app

- **Calm sidebar.** Your orchestrators sit on top (the assistant has its own place); every other thread folds into
  **Other threads (N)** with a count of those waiting for you. You see the few threads you steer,
  and still never miss a question. Each device chooses, on web (Settings → Fork → Calm sidebar) and
  phone (Settings → General → Calm view).
- **Waiting on you.** The Issues entry lists the open owner questions of every project on every
  connected server, each with its recommendation and an answer box, each connected machine's
  signed-out provider with a button to its settings, each connected machine whose T3 server is
  behind this app or whose update failed, with an Update button (or the command to run there; the
  row stays until the versions match), and pairing steps that wait on you under **Pairing that needs
  you** (a machine where this device waits for approval, and a machine link that expired or ends
  soon), every open prompt of any thread (question, approval, secret or sign-in card, pairing card)
  with the thread that shows it, and the steps an agent says only you can take at its machine (an OS
  dialog, say), each with **Done**. Everything that waits on you is in one inbox.
- **Typed messages go in at once.** A message you type while an agent works reaches it at its next
  step, without stopping it; the agent first finishes a step that is unsafe to leave half done. For
  something that is not urgent, **Wait until done** (beside Send, or in the phone's send menu) keeps
  it for the next turn. Where a provider cannot take a message mid-turn, the message goes first in
  line and the composer says so. Automatic notices always wait. Settings → Follow-ups → Follow-up
  behavior picks the default.
- **Prompts where you read.** A prompt opened by a thread an orchestrator launched, its sub-agents
  or a linked machine's thread shows as a card in the thread you read for it (up the chain of who
  started what, else the project's orchestrator, then the assistant), answered there: approvals and
  secret, sign-in and pairing cards in the card, a question by opening its thread. A secret goes
  from this app straight to the machine that asked, never through an agent; no agent is woken for
  these cards. A card of a machine that went offline stays, marked that it cannot be answered now.
  **Post answer** posts the comment "Owner decision: ..." as the account the server signs in with
  and takes the label `status:needs-owner-decision` off. On by default; Settings → Fork → Issues
  page turns it off for upstream's Issues page. On the phone: _coming soon_
  ([#887](https://github.com/scuttletoby/t3code/issues/887)).
- **A sub-agent's question reaches you.** A delegated task wakes its parent once for each approval,
  secret card or pairing card it waits on, here and on linked machines, so a blocked sub-agent no
  longer sits unseen. Always on. Showing every such prompt in the thread you read is _coming soon_
  ([#808](https://github.com/scuttletoby/t3code/issues/808)).
- **Memory in the sidebar.** Right-click the sidebar and tick Memory: its foot shows the memory in
  use on each of your machines and in total, so you see how full the setup is before you start more
  work. Off until you turn it on, per device.

### All your machines

Linked environments are upstream's (Settings → Labs). The fork makes work across them dependable.

- **Delegated work that is not lost.** A task delegated to another linked machine is still followed
  if the call is cut off, and reports what its thread there waits on. Always on.
- **Usage across machines.** The Usage tab lists every provider account across your linked machines,
  once each, with the room left and when it was read: one place to see how much of every plan is
  left. On with a linked machine.
- **Machine facts.** `t3_environment_read` also returns a machine's CPU, cores and memory, so an
  agent choosing where to run work can see which machine has room. Always on.
- **Placement.** Label what each machine has and what a project's work needs; T3 then says where a
  delegated task would run (`advise`) or sends it there (`enforce`). Work lands on a machine that
  has what it needs, and never where it must not run. Settings file only (`placement`,
  `placementNeeds`). More rules are _coming soon_
  ([#883](https://github.com/scuttletoby/t3code/issues/883)).
- **File links across machines.** A file link in chat opens in the files viewer or an editor, or
  downloads, also when the file lives on another linked machine. Always on.
- **Host tools** _(coming soon)_: agents read files and run named commands on your other computers
  without reaching secrets ([#885](https://github.com/scuttletoby/t3code/issues/885)). The settings
  and the policy core are merged; no host tool exists yet.

### Machines that are never overloaded

- **Agent slots.** A new agent is refused above a number of running agents per machine or account,
  or below a free-memory floor, and can wait for a free slot. Too many agents at once can take a
  small machine down; this stops them at the door. In `enforce` mode a capacity rule decides from
  live memory, with each agent kind's cost learned from its last runs. Settings → Fork → Limit on
  running agents.
- **Slot filler.** A host kit that starts queued agent tasks as slots free up, each on the machine
  with the most memory left. Free capacity is filled by code, not by an orchestrator remembering to
  hand out work ([`fork-kit/slot-filler`](../../fork-kit/slot-filler/README.md); Linux).
- **Capacity guard.** Host kits run builds and tests in a capped slice after asking the machine's
  capacity rule ([`heavy`](../../fork-kit/heavy/README.md)), and a hook stops an agent from hiding a
  "not OK" capacity check behind a pipe ([`agent-guards`](../../fork-kit/agent-guards/README.md)).
  A heavy test run waits its turn instead of starving the agents beside it. Linux.
- **Stop finished sub-agents.** A delegated sub-agent's process stops once its task is over and it
  has been idle a short while, and resumes on the next message. A finished sub-agent no longer
  holds memory and a slot. Settings → Fork → Stop finished sub-agents.

### Plans that last

- **Plan usage pacing.** Keeps a share of each plan's usage window free for you and paces agents
  evenly across the rest, so agents do not use up a subscription before you need it. Settings →
  Fork → Plan usage pacing.
- **Pacing gate.** A delegated task on an account that is ahead of pace is moved, has its effort
  lowered, or is held (or you are only told). Delegated work follows the pace without each agent
  having to check. Same section.
- **Account order.** When an account is spent, delegated work moves to the next account in your
  order that has room, without the agent picking one. With handoff on, a thread hands off to an
  account with room before its own runs out; a Claude thread leaves a spent account between two
  tool calls, so no call runs twice or half-way. Settings → Fork → Plan usage pacing, "Account
  order". One thread can be pinned to its account while the rest follow the order (the thread's
  menu, "Account rule", or the "Per-thread account rules" row there).
- **Resume after a limit, without a stampede.** Upstream resumes each thread that failed on a usage
  limit when the limit resets. In the fork each resume waits for a free agent slot, so a reset does
  not start every thread at once. On with agent slots.
- **Usage history.** The server records each account's usage-limit readings and reads them every 10
  minutes while no app is open, so pacing has current numbers on a machine nobody is looking at. On
  by default (read only); settings file only (`headlessUsageRefreshInterval`).
- **Antigravity limits.** A Google account Antigravity instance shows its plan limits from the
  CLI's own `/usage` report, read with that instance's own sign-in. On by default (read only);
  settings file only (`antigravityUsageLimits`).

### Agents that wait instead of polling

- **Agent waits.** An agent waits for a pull request, a file, a system unit, a custom check or a
  free agent slot, ends its turn, and is woken once when it happens. An agent no longer polls or
  sleeps while it waits. Settings → Fork → Agent waits.
- **Custom wait checks.** Named commands an agent can wait on, per machine or per project, so
  agents can wait on anything you can script. Settings → Fork → Custom wait checks.

### Your rules for models, tools and reviews

- **Models agents may use.** Say which models and efforts agents may pick, as advice or enforced,
  so each kind of work runs on the model you chose for it. Settings → Fork → Models agents may use
  ([model-policy.md](model-policy.md)).
- **Tool profiles.** Named sets of outside tool servers (MCP) and T3 tool groups, with one for new
  threads, one for sub-agents, and a pick per thread. Fewer tools per thread saves tokens and keeps
  agents away from tools they should not use. Settings → Fork → Tool profiles.
- **Review rules and lenses.** A lens is one independent review of a pull request from one angle.
  The repository says which lenses a pull request needs and CI enforces it; review rules say how
  this machine runs them, and the Recommended preset turns the fork's defaults on. While on, agents
  start the lenses a pull request still needs (`lens_start`), and each lens posts its result
  (`lens_report`). Settings → Fork → Review rules.

### Playtesting

- **Playtest sessions.** An agent claims a test place, pushes its build there in steps, and
  releases it, using commands only you set. You try unfinished work round after round, with no pull
  request per round, and a chip above the composer ends the session. Settings → Fork → Playtest
  sessions ([playtest.md](playtest.md)).

### Updates that take care of themselves

- **Fork releases.** The server, CLI and desktop app look for updates in the fork's releases, so a
  fork build never "updates" to an upstream build and loses the fork's changes. Always on.
- **Automatic updates.** A server that starts with the computer updates itself once no thread is
  working, after an optional "is it quiet?" program agrees: updates with nobody watching, and
  without cutting off running work. Settings → Fork → Automatic updates ([updates.md](updates.md)).
- **A phone app of its own.** A workflow builds the phone app as an Android APK that installs next
  to the stock app, with the calm view and the assistant's chat look
  ([phone-build.md](phone-build.md)). Run by hand.

### Also in the box

- `t3 serve --hold-work`: try a build on a copy of a T3 home with all agent work held.
- Fork report: `t3 __fork-report --base-dir <home>` prints which fork features are on, and where,
  without changing anything; `--activity` says whether T3 is busy.
- Tell local programs what is running: a local read-only "is T3 busy?" answer. Settings file only (`activityProbe`).
- Run records: one line per finished agent run (model, effort, times, tokens) and a weekly summary
  ([run-records.md](run-records.md)). Always on.
- Delegate prepare: a script merges the base, installs and runs the baseline tests of the touched
  files before a delegated agent starts, by the project's `.t3code/prepare.json`
  ([delegate-prepare.md](delegate-prepare.md)). The `t3-prepare` host kit command, run by hand or as
  a project's worktree setup script.
- A project's repositories for issues: a committed `.t3code/issues.json` with
  `{ "repositories": ["owner/repo"] }` narrows the repositories T3 guesses from git remotes (which,
  in a fork checkout, include its upstream) to the named ones: only they are listed and writable.
  The file only narrows: a name no git remote of the project names is ignored, so a file that came
  with a clone can never add a repository to write to (an issue link there still opens read-only).
  Without the file, T3 guesses as upstream does. A file that cannot be read lists no git-host
  repository, never the guess; only a regular file of at most 64 KiB is read, so a symbolic link,
  a FIFO, a device or a larger file counts as one that cannot be read. The server log says what is wrong, once per version of the file.
  The rule is per project: another project on the same repository without the file (a clone, an
  older branch) still lists and writes upstream, from that project only, so commit the file on the
  branch every checkout uses.

### Repository, CI and releases (for people who build the fork)

- fork-follow and the fork release workflow: the daily rebase and `.fork.<n>` releases.
- Fleet runners: one-job CI runners started on demand on your own machines, each behind walls.
- fork-ci: CI actions any repository can pin, a pull request queue, and a head gate posted by a
  GitHub App ([`fork-ci/README.md`](../../fork-ci/README.md)).
- Host kits: GitHub App tokens for agents, capped build slices, the go-live kit, opt-in PC updates,
  agent guard hooks, a model guard, a disk cleaner, on-time scheduled workflows, an update and
  security baseline policy, and a review skill ([`fork-kit/README.md`](../../fork-kit/README.md)).
- Guards: checks that keep fork lines inside agreed places in upstream files, refuse schema changes,
  scan for secrets and keep outside pull requests from running anything.

## Coming soon

Not merged yet. From the fork's open issues, grouped. Each is one line; the issue has the detail.

**Plan usage and machine load**

- Account failover: what is left after the account order above, such as a thread menu pick to pin
  or pause a thread ([#881](https://github.com/scuttletoby/t3code/issues/881)).
- Dynamic agent slots: slot counts come from the machine, not from instructions
  ([#882](https://github.com/scuttletoby/t3code/issues/882)); one source for counting them
  ([#849](https://github.com/scuttletoby/t3code/issues/849)).
- Placement: rules decide which machine runs work
  ([#883](https://github.com/scuttletoby/t3code/issues/883), what blocks turning it on:
  [#902](https://github.com/scuttletoby/t3code/issues/902)).
- Machine loss: drain a machine, tell the parent, move threads
  ([#884](https://github.com/scuttletoby/t3code/issues/884)).
- Hard budgets and a loop detector, so unattended work stops itself
  ([#860](https://github.com/scuttletoby/t3code/issues/860)).
- Waste report: usage, CI minutes and idle memory made visible
  ([#871](https://github.com/scuttletoby/t3code/issues/871)).

**Models, tools and reviews**

- Models agents may use: the server-side backstop, sub-agents and handover
  ([#876](https://github.com/scuttletoby/t3code/issues/876)).
- Tool profiles: the remaining T3 tool groups, Codex and optional narrowing
  ([#875](https://github.com/scuttletoby/t3code/issues/875)).
- Review rules: the rest of the review runner
  ([#888](https://github.com/scuttletoby/t3code/issues/888)).
- Check a sub-agent's final report against the real pull request and CI
  ([#810](https://github.com/scuttletoby/t3code/issues/810)).

**Threads and the app**

- Handoff: an agent-written note, a thread menu entry and more
  ([#877](https://github.com/scuttletoby/t3code/issues/877)).
- Calm sidebar: what is left, such as dragging a role row
  ([#878](https://github.com/scuttletoby/t3code/issues/878)).
- Assistant: mail (read-only first), drafts and calendar
  ([#879](https://github.com/scuttletoby/t3code/issues/879)).
- Lanes: sub-orchestrators switched out on a schedule
  ([#1156](https://github.com/scuttletoby/t3code/issues/1156)).
- Playtest: what blocks turning it on
  ([#901](https://github.com/scuttletoby/t3code/issues/901)).
- Waiting on you on the phone, and a fork-ci action that lists and labels owner questions
  ([#887](https://github.com/scuttletoby/t3code/issues/887)).
- Every question, approval or sign-in from any machine shows up in the thread you read
  ([#808](https://github.com/scuttletoby/t3code/issues/808)).
- Open and download files that live on another linked machine
  ([#1046](https://github.com/scuttletoby/t3code/issues/1046)).
- Guaranteed wake-ups from one mechanism ([#852](https://github.com/scuttletoby/t3code/issues/852));
  a red or conflicted auto-merge pull request wakes its thread
  ([#880](https://github.com/scuttletoby/t3code/issues/880)).
- Orchestrator state and logic as fork features, not instructions
  ([#851](https://github.com/scuttletoby/t3code/issues/851),
  [#870](https://github.com/scuttletoby/t3code/issues/870)).
- `delegate_task` runs the prepare itself and puts its result in the child's prompt
  ([#991](https://github.com/scuttletoby/t3code/issues/991)).

**Updates, machines and safety**

- Updates in each machine's own hours, only when quiet, and a view of machines that are behind
  ([#886](https://github.com/scuttletoby/t3code/issues/886)).
- The rest of the security baseline on every machine: automatic updates, exposure and hardening checks
  ([#1045](https://github.com/scuttletoby/t3code/issues/1045)).
- Host tools: agents use your other computers safely
  ([#885](https://github.com/scuttletoby/t3code/issues/885)).
- One general way to run, list and restart services and on-demand jobs
  ([#994](https://github.com/scuttletoby/t3code/issues/994)).

**CI and repository tooling**

- The roadmap of every known gap, grouped by goal
  ([#873](https://github.com/scuttletoby/t3code/issues/873)); general tooling moves into the fork
  ([#834](https://github.com/scuttletoby/t3code/issues/834)).
- One merge queue and merge command ([#848](https://github.com/scuttletoby/t3code/issues/848));
  batched merges and shared build caches ([#862](https://github.com/scuttletoby/t3code/issues/862)).
- Runners: one routing, one sandbox ([#853](https://github.com/scuttletoby/t3code/issues/853)); a
  general test-lane pool ([#890](https://github.com/scuttletoby/t3code/issues/890)).
- A required check a pull request cannot rewrite
  ([#34](https://github.com/scuttletoby/t3code/issues/34)).
- Upstream sync for any fork, from config ([#854](https://github.com/scuttletoby/t3code/issues/854));
  starting a new project without hand work ([#850](https://github.com/scuttletoby/t3code/issues/850)).
- General flows for deploy and release with rollback
  ([#856](https://github.com/scuttletoby/t3code/issues/856)), cleanup
  ([#855](https://github.com/scuttletoby/t3code/issues/855)), and leases, scheduled jobs and backups
  ([#857](https://github.com/scuttletoby/t3code/issues/857)).
- Watch every workflow and alert when one is switched off
  ([#867](https://github.com/scuttletoby/t3code/issues/867)); one keeper for the interaction limit
  ([#858](https://github.com/scuttletoby/t3code/issues/858)).
- Root-cause fixes enforced by a check ([#864](https://github.com/scuttletoby/t3code/issues/864)),
  evidence for big recommendations ([#868](https://github.com/scuttletoby/t3code/issues/868)), a
  scheduled blind-spot audit ([#869](https://github.com/scuttletoby/t3code/issues/869)) and a tooling
  check when a project starts ([#859](https://github.com/scuttletoby/t3code/issues/859)).
