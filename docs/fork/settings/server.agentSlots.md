# `server.agentSlots`

Default: `{"enabled":true,"mode":"observe","maxPerMachine":10,"minFreeMemoryMb":1024}`, which differs from upstream's. Decided in [#1556](https://github.com/scuttletoby/t3code/issues/1556).

Limits on running agents: a new agent is refused above `maxPerMachine` agents on this server,
above `maxPerAccount` per provider account, or below `minFreeMemoryMb` of free memory. With
`waitFor` on, an agent can wait for a slot instead of retrying.

These routes start a new agent run and go through the same gate, with the same count
(`apps/server/src/fork/agentSlotRoutes.ts`):

- `delegate_task`, `create_threads` and `t3_thread_launch` are refused with `slots_full`. A
  `delegate_task` worktree child that names no machine goes to a linked machine with room first
  ([placement](../placement.md#when-this-machine-is-full)). A thread
  made without a prompt (or a launch without a message or attachment) starts no agent and is not
  gated. A retry of an accepted call (same `clientRequestId`) that already started its run is let
  through; one that stopped before its run is counted again. `create_threads` checks the whole
  batch first: when the threads with a prompt need more free slots than there are, none is created.
  If a slot is still taken between two threads, the refusal names the threads already created.
- A scheduled task's run on its schedule (interval, once, fixed time) that is refused stays due: it
  is tried again on each poll (every 5 s) and starts, once, when a slot is free. Its history shows
  one note, `Waiting for an agent slot: ` and the current reason, until it runs (the note goes when
  the task is paused or moved to a later time); its run count does not
  move, and it is one run however long it waited. A fixed-time run that waits is not dropped as
  missed while the server runs (its due time follows it); if the server is down more than 10
  minutes while it waits, upstream's missed-run rule applies. "Run now" fails with
  `Not run, no agent slot: ` and the reason and changes nothing; over MCP `run_scheduled_task_now`
  answers `slots_full`. A webhook delivery waits the same way and starts once when a slot is free;
  it ends without a run only if its task is paused, deleted, replaced or its trigger changed while
  it waits. A save while it waits that changes what a run uses (prompt, title, project, thread,
  mode, model, workspace, schedule; a save in the same millisecond too) is seen at its next retry,
  and so is a save between the stored-delivery worker's read of the task and the run's own read,
  wait or not: it is not run on the task or prompt from before the save, and not dropped. It stays
  stored, and the stored-delivery worker reads the task again, renders the prompt again and waits
  again if no slot is free ([#719](https://github.com/scuttletoby/t3code/issues/719),
  [#750](https://github.com/scuttletoby/t3code/issues/750)). A write that changes none of that (a
  new webhook token, a pause undone before the next retry) does not hand it back, and a retry that
  cannot read the task asks again at the next one. The first such retry logs a warning (again only
  after a good read); a delivery whose task stays unreadable for 60 retries in a row (5 minutes,
  counted in retries so a sleeping host does not end it early) ends without a run, saying why and
  logging the last cause, so later deliveries of the task do not wait behind it
  ([#756](https://github.com/scuttletoby/t3code/issues/756),
  [#763](https://github.com/scuttletoby/t3code/issues/763)). Not covered: a save in the instant
  between the last check and the start, or between a direct delivery's read (no coalescing window)
  and its first try for a slot: upstream's read-then-run window, as for any run. Closing the direct
  one needs no new upstream line: it would change the existing fork seam line on upstream's
  direct-delivery call (`runSlots.directDelivery(...)` in `ScheduledTaskService.ts`) and its entry
  in `.github/fork-seams.json`, to pass in the template the delivery was rendered from. It is left,
  as the window is milliseconds wide. Every waiting delivery is in the store, so a restart keeps it
  and it runs once: a direct one is moved there when it is first refused. If that store fails, the
  delivery waits in memory; a save then stores it, and if the store fails again it ends without a
  run, saying why. A scheduled run or a webhook takes a slot only when no agent that waits for one
  holds it. A run on its schedule and a webhook delivery that wait keep a place in the gate's one
  line (below), a run at its due time and a delivery at the time it was stored, so a waiter that
  joins later never passes them. The place goes when the run starts, when the delivery is given up
  (task paused, deleted, replaced or retriggered) or handed back to the stored-delivery worker
  (which asks again at the row's due time), and within 5 s of its task being paused, deleted or no
  longer due (moved to a later time). "Run now" asks once, from the back of the line.
- A task bound to a thread whose run is active only queues its prompt there: no new run, so no slot
  and no wait. A bound thread that is idle starts a run and is gated, counted on the thread's
  current provider.
- An agent's message into an existing thread, `t3_thread_send` or `t3_thread_send_attachments`
  ([#711](https://github.com/scuttletoby/t3code/issues/711)): into a thread that shows no run it
  starts one, so it takes a slot like `delegate_task`; refused, it answers `slots_full` with
  `delegate_task`'s wording ("This call sent nothing to thread …" and, with `waitFor` on, the
  `wait_for` call to make before ending the turn) and nothing is sent. Into a thread that shows a run it only
  queues: no slot, also when full. A receiver that is gone, deleted or archived is left to the
  send, which refuses it with its own error; one that cannot be read is refused
  (`orchestration_error`, nothing sent). The check is the last step before the send, after
  upstream's own checks of access and the thread; a send that still fails after an allowed check
  holds its slot until the start grace ends (it fails safe: never an agent without a slot). A
  retry with the same `clientRequestId` into a thread that has gone idle, on a full host, is
  refused although upstream would answer it as the earlier send: this call sends nothing, and the
  earlier call's message stays sent (the refusal says "this call", not that nothing was ever sent).
  An external sender without a local thread (including the CLI) cannot register a slot wait.
  A refusal keeps one place per receiver in the same line for six minutes. The first free slot
  offer lasts 15 seconds. If the sender retries while still in line, the offer can last until
  six minutes after its last attempt so a five-minute retry can use it.
- A `t3_thread_send` from a client outside T3 (the `t3` CLI, an MCP client; not a linked machine) is
  held when it is refused for a slot: the answer has `delivery: "held"` and no `runId`, and the
  server sends the message itself. It asks every 5 s in the message's own place in the line, keeps
  one agent's room from every newer start, and keeps the message over a restart
  (`fork-held-notifies.json`, shared with the slot filler's notify messages, at most 200). A repeat
  with the same `clientRequestId` is the same message. Not held, so refused as before and the
  sender's to retry: `steer` and `restart`, `freshContext`, `outputSchema`, attachments, a thread in
  a worktree, and a message that could not be saved. Local agents can use their own slot hold to send to an idle thread.
  A `mode: "restart"` send into a thread whose run waits in `t3_thread_wait` is let through as a
  message into a running thread (that run is not counted while it waits), so the run it starts can
  go one over the limit until it ends.
- A wait's message (`wait_for` result, a child that finished, a lost-wait notice) that would wake
  a thread that shows no run takes a slot the same way. Refused, nothing is sent and the wake-up
  waits for a slot however long it takes: it is never marked late and never dropped, also long
  past its deadline. A wait's message is asked again every 5 s (logged once); a lost-wait notice
  every 60 s, as its other retries are. The wait stays `delivering` in the wait store with its
  message id and command id, so a restart keeps it: the new server sends that same message at
  once if a slot is free (it asks the gate again), and the message's found-check and command
  receipt keep it from ever being sent twice. A `delivering` wait cannot be cancelled
  (`wait_cancel` stops `waiting` waits only), so a wake-up that waits for a slot is sent once a
  slot frees. A wake-up keeps the thread's own held slot (from a `slot` wait) for the agent it
  wakes up to start, and every other thread's held slot whose wake-up is still to come counts that
  wake-up as an agent of its own, so slot waits met in one sweep are each woken. That held slot
  lives in the gate's memory only: a wake-up that itself waits for a slot keeps it for
  `reserveSeconds` at most, and a restart drops it, so that wake-up then asks like any other start
  (late, never over the limit). A receiver found stopped frees its held slot at once.
  A slot sweep defers a timed reservation when the count shows the receiver still running.
  The wait keeps its place. An immediate answer to the current run needs no wake and can still
  grant a slot. If the wake is delayed past the hold (or a restart drops the in-memory hold
  before delivery), the delivered wake says the hold ended and writes no `reservedUntil`. While
  the hold is live, the holder's next `delegate_task` or `t3_thread_send` honors that hold past
  fixed count limits (still bounded by `minFreeMemoryMb`, the `enforce` capacity rule, the host
  kit, and any account limit the hold does not cover), and consumes the hold once.
  In `enforce` the memory of a held slot is kept for its thread from every start on the machine
  until it is used or ends. On Linux the gate writes it as the host kit's own dated reservation
  (`~/.config/t3-capacity/reserve.d/t3-slots-<server>.conf`), so a job in `heavy`'s queue cannot take
  it either, and asks the kit once more before it says "free". The wait's wake-up is booked with it.
  A start that was promised its memory is not refused because free memory moved by less than that
  start's own cost since; pressure, ceilings, the memory floor and a budget that is overdrawn
  without it still refuse. On macOS and Windows no job queue runs beside the gate, so there is
  nothing to book and the gate's own count is enough.
- The fork's delegated-result reminder and its orphan scan (a parent that is idle and still owed a
  child's result is sent one reminder) take a slot the same way. Refused, nothing is sent: the
  reminder is asked again every 5 s, however long it takes, and a refusal is not counted as a
  failed try (logged once). Its message and command ids are fixed per result, so a restart's
  startup scan finds the result still owed, waits again and sends it once. An orphan scan parent
  that cannot be read is asked again every 10 minutes, logged once, at most as many times in a row
  as the scan's own attempts, then left to the next start. Once a waiting parent's reminder goes,
  its linked threads are listed again, so an orphan that showed meanwhile is named too.
- Upstream's pull request watch wake-ups (checks passed or failed, a review, merged or closed,
  "stopped watching") into a thread that shows no run take a slot the same way
  (`apps/server/src/fork/pullRequestWatchSlot.ts`). Refused, the update fails and nothing is
  stored or sent: upstream's watch reactor reads the pull request again on its next sweep (every
  2 minutes), finds the same news against the stored watch and sends it then, once. A restart
  finds it again from the stored watch. A watch that ends because its pull request cannot be read
  keeps its "stopped watching" wake-up the same way, and is not ended without it. Into a thread
  that shows a run a wake-up only queues: no slot. While a wake-up waits, upstream's reactor logs a
  warning and reads the pull request in full (its details and activity) on every sweep, so a host
  kept full with several watched pull requests spends GitHub API calls and log lines every 2
  minutes per watch until a slot frees. A watch that no refusal renews for 10 minutes (removed, or
  its thread gone) is forgotten by the gate's wrapper.
- Upstream's usage-limit resume ("Continue where you left off." into each thread that failed on a
  limit, at its reset) takes a slot the same way (`apps/server/src/fork/limitResumeSlot.ts`), so a
  reset does not start every failed thread at once. Refused, nothing is sent: the thread stays
  failed and armed, and upstream's recovery worker asks again on its next tick (every 5 s; logged
  once per resume). An armed resume has no time limit, a restart finds it from the stored thread,
  and its id is fixed per failed run and reset, so it is sent once. Before it asks, a resume may be
  held by [`limitResumeChildMaxAge`](server.limitResumeChildMaxAge.md) (an old delegated child, or
  an account that still reads spent), which takes no slot. The fork's early resume on the next
  account in the account order ([`accountOrder`](server.accountOrder.md)) takes a slot on that
  account the same way, asked again once a minute.
- An automatic start first asks for its account's usage
  ([#3118](https://github.com/scuttletoby/t3code/issues/3118), `fork/spentAccountHold.ts`; also with
  the limits here off). This covers every start that asks again while refused: a wait's message, a
  child's result, a PR-watch wake-up, a scheduled run, a webhook delivery. While the
  account's last usage reading shows a window used up that has a reset time, for the thread's model,
  it is refused with no place in the line, so nothing starts that the provider would refuse, and its
  asker keeps it as for a full machine. After the reset the ones that waited go a few at a time, and
  one at least every 2 minutes on an account that stays busy
  ([`limitResumesPerAccount`](server.limitResumesPerAccount.md)). An earlier reset, a fresh reading
  with room or a thread moved to another account lets it go at its next ask. A scheduled run's
  history says `Waiting for its account: ` and the reason; an open thread shows a chip with the
  account and the time. Not held: a typed message, "Run now", a launch or delegated task (asked
  once), a message another machine sends here, a handoff (it moves on to the next account itself), and a
  message into a thread that shows a run (it only queues). After a restart each asker asks again; only the turns after a reset are forgotten.
- One line, oldest first ([#738](https://github.com/scuttletoby/t3code/issues/738)): every
  wake-up that asks again while refused keeps a place in the gate's line from its first ask (the
  PR-watch wake-up, the usage-limit resume, a wait's message, a waiting scheduled run or webhook
  delivery, and the four below), and so does every slot wait, at its own age. A slot that frees
  goes to the oldest waiter that can use it: a start without a place (`delegate_task`, a local agent send,
  "run now") and every younger waiter count the waiters ahead of them as starts. A thread with two
  places (a question wake and a continuation) counts from its oldest. A waiter whose own account is
  full (the account of its last ask: its thread may have moved) holds nothing from the others, a
  thread that shows a run only queues, and a thread with a held slot starts on it. A free slot is kept for the oldest waiter for 15 s (a slot wait: 2
  sweeps) without it asking; if it does not come back by then, the waiters behind it go first until
  it asks again, still in its place. So a waiter on the default offer that asks seldom (the PR-watch wake-up, at
  upstream's 2-minute sweep) or that died leaves a slot idle 15 s at most; the PR-watch wake-up
  gets a slot only when one is free as it asks, as before the line. The fork could hold a refused
  PR-watch wake-up and ask every 5 s itself (as it does for idle compaction); it does not, because
  upstream's reactor waits for that dispatch, so holding it would delay the other watches' news,
  and a retry of its own would race upstream's next sync for the thread. A waiter leaves the line
  when it is let through, when its wake is no longer owed (its thread gone, its question answered, a
  handoff that is no longer due), or when it has not asked again for 30 s (a PR-watch wake-up: 5
  minutes; a slot wait: 3 sweeps); places that stopped asking are dropped at the next ask, under
  any limit. A refusal names the waiters in line ahead apart from the running agents ("2 agents
  are running on this machine and 1 start is waiting in line ahead of this one"), since
  `wait_list` shows only what runs, starts or is held. The line is memory only: after a restart
  each waiter joins again at its next ask. Held question wakes ask at once, in their file's order,
  but at the time of that ask (the file keeps no age): a slot wait made before the restart, or a
  scheduled run due before it, comes first.
- The bound-thread and message routes decide "running or idle" from the gate's own count in the
  same step that takes the slot. When the thread's run ends between that check and the send, the
  queued message starts the next run: the call then holds a slot until that run shows, for the
  start grace (`startGraceSeconds`) at most, so no start ever goes past the gate.
- A call that asks another machine to start an agent (`delegate_task`, `t3_thread_launch` or
  `t3_thread_send` with an `environmentId`) is decided by that machine's gate, the one that would
  run the agent; this machine's gate is not asked. A machine on a build without this gate starts
  it as before. A `delegate_task` child is first paced there by that machine's
  `usagePacingGate`, so a held task takes no slot.

Only an agent caller is told it can wait for a slot (`wait_for`) and end its turn. A start with no
caller here (another machine's call, a scheduled run) is told plainly what happened: the machine
has no free slot, or could not count its agents.

These are not gated, on purpose:

- A message a person sends from the composer (or any client of the owner's that is not an agent
  tool): the person decides, and a person is never refused for slots.
- `t3_thread_transfer`: a fork copies context into a new thread and runs no turn; merge_back
  leaves the context for the target's next run. The first message into the fork is a
  `t3_thread_send`, gated as above.
- A delegated task's result into an idle parent goes through the same continuation slot gate
  (below), so it waits in line when full instead of starting past the limit or another thread's
  held slot. If the finished local child freed a slot and nobody older waits, it starts at once.
- Restart recovery resumes runs that were running when the server stopped.
  `t3_worktree_handoff` continues the same agent's work after its own turn.

These start a run in an idle thread on their own, and take a slot the same way
([#724](https://github.com/scuttletoby/t3code/issues/724)). Into a thread that shows a run each
only queues: no slot.

- The fork's context handoff, and its one resend of a failed handoff run
  (`apps/server/src/fork/handoff/handoffDispatch.ts`, after its busy check). Refused, nothing is
  sent: it asks again every 5 s or at the thread's next event (logged once), deciding again each
  time without a new settle, and a thread that moved on drops it. Its text (a read of the last
  runs' turns) is built only once it has a slot. Like every handoff timer it is
  memory only: a restart drops a waiting handoff, and the thread's next turn end decides again. A
  waiting resend of a failed handoff run is dropped too, with no log: the failed run's text stays
  in the thread, and the next turn end decides again.
- Upstream's provider continuation ("Background task completed": an agent that ended its turn
  while its own background work ran starts again when that work ends;
  `apps/server/src/fork/continuationSlot.ts`). The slot is asked off upstream's queue, each
  request in a fiber of its own, never inside an adapter's `dispatchIfCurrent`, which holds the
  adapter's own lock: a slow count read delays only that request, never upstream's queue. Refused,
  it is asked again every 5 s (logged once); the adapter offers no second one meanwhile. A granted
  slot is held until upstream's dispatch of that request ends (it may wait behind its own thread's
  earlier dispatch), then counts until its run shows, for the start grace at most; a request
  upstream never dispatches holds it 10 minutes at most. The provider continuation waits in memory.
  A restart loses it because the provider session ends and takes its buffered output with it.
- A delegated task result into an idle parent uses the same line and retry interval. The
  continuation worker acquires a slot just before dispatch (after coalescing and retry delays)
  and holds the slot through dispatch; into a running parent it only queues. The existing
  delegated completion record survives a restart.
- A delegated task's question to its idle parent (upstream's question reactor;
  `apps/server/src/fork/workerWakeSlots.ts`). Refused, nothing is sent: the wake is kept in
  `fork-held-wakes.json` in the server's state folder and asked again every 5 s (logged once). It
  leaves the file once sent, or when the question is answered, its task ends or the parent is
  archived or deleted. A restart reads the file and sends it once; upstream's fixed command id
  keeps a send cut off before the file write from making a second message. Saves run one at a
  time, each writing what is held then, synced to disk before the rename and the folder after it.
  A file that does not decode is moved to `fork-held-wakes.json.corrupt-<ms>` beside it and
  logged, so the next save does not write over it (when that move fails, the file is handled as
  one that cannot be read, below: kept as it is, nothing written over it); an entry that does not decode is logged and
  left out. A file that cannot be checked or read (an I/O error, not "missing") is logged once and
  never written over: new holds stay in memory, and every 5 s it is read again, its wakes then
  going first. A held wake whose parent or question cannot be read waits, logged once.
- Upstream's idle compaction (same file), after the handoff owner's check. Refused, it is held in
  upstream's own timer and asked again every 5 s in its place in line (logged once), while the
  fork reads again that the thread is still idle at that run and at least a minute of its prompt
  cache window is left (upstream's `idleCompactionWindow`; half the 2-minute lead upstream sends
  it with). Once not, it is skipped (logged): a late compaction costs a full uncached read. A
  check that cannot be read skips it too, logged with its cause. A newer completed run replaces it, as upstream's timer does; a
  restart drops it (upstream).

The calling thread is left out of fixed count limits when it delegates (`delegate_task`, waiting
on its child); `t3_thread_send` into another idle thread counts the running sender, and `enforce`
mode always counts every running agent on the machine in its memory budget and ceiling. A start no
thread on this machine asks for (a scheduled run, the owner's client, a call from another machine)
has no caller, so nothing is left out. An allowed start counts at once: until its run shows, for at
most `startGraceSeconds` (default 30 s) once its thread is known. A start that fails before its
thread is known gives its slot back at once; one that never ends holds it 10 minutes at most.

A running agent is a thread whose shell shows an active run (settled or archived threads too), as
upstream's own shell read decides (`apps/server/src/slots/ActiveRunShells.ts`); a test checks that
for every run status. The fork's part of that read names no index, so a renamed, dropped or partial
index only makes it slower (a test checks that SQLite still uses upstream's index). Upstream's own
shell read does name the index. When the running agents cannot be counted (that read fails, crashes
or takes longer than 5 s), a delegation that needs the count is refused with `slots_full` and a
message saying the thread list could not be read and nothing was started; the caller can try again
in a moment. An empty thread list is a good read, not a failure. A slot wait is never woken while
the count cannot be read. A refused call writes nothing of its own; it may still clear, in the wait
store, a held slot that an earlier allowed call used up. At most one count read runs at a time: a
caller that needs the count while a read runs joins that read, so a slow store never piles up reads.
An answer that comes more than 5 s after its read started is not used, so no count is older than
that. While a read never ends, delegations that need the count are refused even if other database
readers are free, until it ends or the server restarts. Delegations go through the gate one at a
time, so with a stuck store queued callers wait about 5 s each in turn (the third one about 15 s)
and are then refused.

Programs on this machine read the same count from `agent-slots.json` beside the home's
`server-runtime.json` (`apps/server/src/fork/agentSlotsCountFile.ts`): `{"version": 1, "pid",
"writtenAt", "slots": {"used", "max"}}`, the machine line of `wait_list`, written at start and every
20 s. `slots` is `null` while slots are off or the count cannot be read; `max` is `null` with no
machine limit. A reader counts it only for the pid in `server-runtime.json` and while it is fresh.
Both `agent-slots` hooks read it through one reader (`fork-kit/common/t3_slot_count.py`), instead
of counting processes: from this machine's T3 home (`$T3CODE_HOME`, else `~/.t3`) unless their
setting (fork-kit/agent-guards' `t3ServerState`, fork-kit/heavy's `t3_server_state`) names another.

Switch on: **Settings → Fork**, section Limit on running agents, "Limit running agents", or in `settings.json`:
`"agentSlots": { "enabled": true, "maxPerMachine": 4 }`. With `enabled` and no limits set, nothing is
refused.

`mode` says how the gate decides. `"fixed"`: by the numbers above, nothing else. `"observe"`: by the
same numbers, and the capacity part of `"enforce"` (below: the rule in `packages/shared/src/capacity/`
with the same level, fallback, OOM kills, learned costs and host kit, stepped every 30 seconds as in
`"enforce"`, #2523) runs beside each decision on live memory readings and only records what it would
have answered (`kit` when the rule lets a start through and the host kit says busy): one log line per decision, the same
line with its kind in `logs/slot-observe.ndjson` (beside the server trace, which rotates in about
half an hour; this one keeps about a day at a busy rate and never takes more than 12 MB), and the
last result with counts under `slotRule` in `wait_list`. It never changes or delays a decision; a
reading that fails or takes over 2 seconds counts as "unreadable". While switched off the gate keeps
no records of new agents, so the rule counts each agent allowed in the last `startGraceSeconds` as
starting. `"enforce"`: the capacity rule decides. Every agent still starting owes its full cost
(two starts in one second both count, and a held slot owes a writer's), costs come from the rule
file (light 384 MB, writer 768 MB), and an agent's kind comes from its task `role` (`research`,
`review` and `design` are light, anything else or no role is a writer). A light (read-only) start is
not held by "elevated" alone, in `"observe"` and `"enforce"` alike: it starts while available memory
and free swap are both at least 1024 MB and its light cost fits the budget; "severe", a ceiling,
unreadable readings and no swap still hold it, as before. A role can be wrong: a
running agent that uses more than a light cost counts as a writer, and so does one whose memory
cannot be read, whatever its role (it is taken to use a light cost already, so it is never counted
twice). So where agent memory cannot be read, every agent counts as a writer (768 MB, of which 384
are taken as in use): on macOS, Windows and Linux without systemd, and for Codex threads, which
share one scope, that caps writers at about 2 to 4 on a small machine. It is the strict side, by
design. The floors (2 agents, 1 job) always start, whatever the readings, unless real readings say
"severe". The margin is the rule's narrow one (10 % of the memory the agents may use) where every agent
runs in its own scope under a cap below the machine's memory (T3's agents slice, or a capped account
above it), as the host kit's full tier; anywhere else the wide one (x 1.5, #2523). The agent ceiling is 3 per core, at most 64, only on Linux with cgroup v2, agents in their
own scopes and the kernel's OOM counter; anywhere else it stays at 10 agents and 4 jobs. After an
OOM kill (`oom_kill` in `/proc/vmstat` rises) or, where the machine has no memory PSI, with swap
under 10% free and filling, the gate falls back to at most 10 agents and 4 jobs. With PSI read, swap
that refills after a swapped-out process ended is no pressure (real pressure shows in the PSI). A kill
at the own cap of a cgroup beside the agents' path (a container at its `memory.max`: its
`memory.events` counts the `oom` and the kill) trips nothing; a kill on the path (the agents' slice, a
capped account above it) or one that cannot be told apart still does (#2523). Swap is "filling" when its free MB fell by more than the
rule's `swapFillingMb` since the reading it compares with: that reading is kept, and replaced by a
newer one only once it is at least 25 seconds old, so a burst of asks a second apart never hides
slow filling. Only the kernel's own OOM kills count: a killer that runs as a program (earlyoom,
systemd-oomd) moves no counter, so its kills trip nothing and raise nothing (the next readings still
see the memory it freed). A kill inside an agents' slice also raises each agent cost by 25% (a kill
elsewhere, such as a build box at its own cap, does not; where the slices cannot be read, at most 2
raises). Ten minutes of calm, whole readings lift the fallback and keep the raises (so kills about
11 minutes apart keep their raise); each further calm spell takes off one. The gate reads the
machine every 30 seconds as well as at each ask. A restarted server starts in the fallback and at
"elevated", which lifts after about a minute of calm readings (no stall, memory above the margin,
swap not filling: swap that is full of old pages does not count). Readings that fail count as
"elevated": the floors still start, and after 2 minutes without a whole reading agents are counted
against the fixed 10 until one comes back. A reading that fails, or one with a part that cannot be
read (a box's pressure file), after the level was "ok" lifts again like a start (memory above the
margin, not 150 % of it), so it never keeps the gate "elevated" for good; while the level is up from
pressure seen, such a reading keeps the 150 % bar. A reading of the 30-second timer that fails or
crashes is logged and the timer goes on. Settings that cannot be read give the fixed 10 too (with a
warning), never no limit.

**The host kit (#882 D8).** On Linux with the host kit installed (`fork-kit/heavy`: its release in use
has `/usr/local/libexec/heavy/current/bin/heavy`), `"enforce"` asks it too, last, for a start the
rule above lets through: `heavy facts --kind <kind> --mb <its cost> --pending <kind>=<n>,...`, from
`/`, within 5 seconds. The kit counts what the server does not see (heavy's jobs and their
reservations, other users' work and reservations, the CPU brake); `--pending` tells it what the
server counts that the kit cannot see yet (the starts before it that show no run yet, the held slots
and the rest of a batch, by kind), and the kit charges each at its own kind's price (#2523). A kit
before #2523 does not know `--pending`: until an answer of the kit says it does (`"accepts":
["pending"]`), the gate passes this start and those pending ones as one sum in `--mb`, at the kit's
learned costs; a kit that refuses `--pending` (an older one put back) is asked again at once that way.
A start that shows its run leaves the pending ones at that reading and counts as running from then on.
Where the kit answers `heavy facts --kind <kind>` with a learned cost (`memory.costMb`), the gate's own
rule prices that kind of agent at it, not at the server's own learned cost (#2523: the server reads an
agent's memory only at its readings and misses its peaks; the kit reads every scope at every ask). It
reads them in the background at most once a minute, never waiting for them; a cost more than 5
minutes old, a kind the kit gives none for, or no kit: the server's own learned cost, as before. The
cost raises after an OOM kill apply to either. The same background read takes over the kit's one growth
amount for all agents while its `heavy.capacity.mode` is `real` (#2850, `agentGrowth`): the gate's own
rule then holds that amount in place of room for each agent, so it does not refuse what the kit would
allow. With it comes what the kit measured while agents started (`byStarting`, #2523): new agents then share the
amount too, up to the number the kit measured. An older kit, another mode, no amount measured yet, or an answer more than 5 minutes old: the
gate's rule as before. The gate still counts only its own agents: heavy's
jobs, other agents and reservations stay counted in the kit alone. The kit counts pending starts in
the cost of one piece of `--kind`, so a count ceiling for that kind in the kit's rule sees one piece
where the gate has several pending; the gate's own count ceiling still covers its own starts. A busy answer refuses the start (`slots_full`, with the kit's reason). A kit
that gives no answer (a timeout, a broken answer, a path some other user could change, which is
never run) leaves the gate's own rule to decide, with one warning in the log until it answers
again, and is not asked again for 30 seconds. A start the rule refuses, `"observe"` and `"fixed"`
never ask the kit. Asked under the gate's lock: a kit that hangs delays one decision by up to
5 seconds, then the 30 seconds without asks keep the starts after it at full speed. Answers are free/v1 (`fork-kit/common/FREE.md`), read by
`apps/server/src/slots/freeAnswer.ts`, which passes the kit's own fixtures.

On fresh installs (when `agentSlots` is absent from `settings.json`), it defaults to
`enabled: true`, `mode: "observe"`, `maxPerMachine: 10`, and `minFreeMemoryMb: 1024`: those typed
limits refuse new starts when reached, while the capacity rule only observes without refusing.
Typed limits (`maxPerMachine`, ...) still apply while `enabled`. On a saved `agentSlots` block
without `mode`, a switched-on gate stays `"fixed"` with `0` for omitted limits (a file from an
older build decides exactly as before) and a switched-off one stays `"enforce"`; a mode this build
does not know (from a newer build) is `"fixed"`. `"mode": "fixed"` turns the rule off and stops the
memory reads at each `delegate_task`.
