# Handoff instead of compaction

Fork only. When a long thread gets big, or sits idle while its prompt cache is about to run out, T3
starts a fresh session in the same thread and gives it a written handoff. The thread keeps its id,
its running child tasks, its watched pull requests and its waits: they all deliver into the new
session, because T3 sends them to the thread's active session, and the fresh start makes the new one
active. Upstream's compaction rewrites the old session's context instead.

On new installs, ordinary and role threads hand off without a paid writing turn. The setting is [`server.handoff`](settings/server.handoff.md), and a project can
have its own ([`projectOverride.handoff`](settings/projectOverride.handoff.md)). Only the person can
change it; agents cannot.

## When a thread hands off

The handoff service looks at a thread each time one of its runs completes. It reads the thread's
settings first. The mode decides when a thread hands off:

| Mode      | A fresh session starts                                                   |
| --------- | ------------------------------------------------------------------------ |
| `handoff` | early, at the sizes below                                                |
| `off`     | only [just before the context is full](#just-before-the-context-is-full) |
| `compact` | never; the provider compacts                                             |

With the mode `handoff`:

- **Size backstop.** At the end of a turn, a thread at `sizeTokens` (150,000) or more hands off.
- **Idle.** A thread at `idleTokens` (75,000; `0` never) or more hands off shortly before its prompt
  cache expires: 4 minutes before with the `agent` source (and with none), 2 minutes with `command`. The service
  sets one timer per thread; a newer run's turn end replaces it. When the timer fires and a newer
  run has finished since, that newer run decides instead. A late update of an older run (a child
  of an earlier run settling, say) does not lose the timer: the service takes over the latest
  completed run, as upstream's idle compaction does.
- **Growth after a handoff.** A fresh session starts at about 54,000 tokens (system prompt, tools,
  instructions and the handoff text). Its size and idle handoffs are due only once it is at least
  30,000 tokens past that start (`HANDOFF_MIN_GROWTH_TOKENS`), whatever the thresholds: below it,
  a handoff's own cost (the note turn and a fresh cache write) is not won back. The start is the
  handoff run's first reading in the active session; a thread never handed off has none.
- **Before the account runs out.** With an [account order](#on-the-account-order) set, at the end
  of a turn on an account that is at its limit, a thread hands off at any size from 20,000 when an
  account in the order has room for the new session.
- **After a run that stopped at the usage limit.** With an account order set, a run that failed
  at its account's usage limit (upstream's `usage_limit` failure) hands off at its end when an
  account in the order has room for the new session. See
  [A run that already stopped at the limit](#a-run-that-already-stopped-at-the-limit).
- Never after any other failed run or an interrupted one, after a `/compact`, or after a handoff
  run.
- Under 20,000 tokens never.

Token counts are the provider's own last reading for the active session. A provider that reports
none never hands off.

### Just before the context is full

With the mode `off`, a thread keeps its session for as long as it fits. At the end of a turn within
20,000 tokens of the point where its provider would compact it (`handoffFullLine`), it hands off in
place of that compaction. Everything else about the handoff is the same: the settle, the notes, the
queue, the restart rules, the notices and **Hand off now**.

- The compact point is Claude's reported one, else 33,000 under the model's context window. Claude
  and Codex report it. With none known, or one under 40,000, the provider's own compaction stays.
- The 20,000 is measured over 8 days of Claude sessions: a turn adds 5,000 tokens to a long thread
  in half the cases and up to 27,000 in nine out of ten. Further out, most threads end before they
  ever fill up, and a fresh session would be for nothing.
- The session's own wake goes first. When its background agent or command ends, what it says is held in
  that session alone, so a wake that is queued runs there before a handoff (any mode). That turn's end
  decides again.
- There is no idle handoff. Until the thread is that full, upstream's idle compaction works as it is
  set; from there on it skips the thread.
- It never hands off for its account alone. Upstream's resume moves such a thread, as before.
- A delegated child is left alone at its turn end: that turn hands its result to the parent, and
  most children never run again. Its one result stays the one its task's run gave.
- A turn end far from full costs two small reads (the runs, and the session's newest size).

### One long turn that fills the context

Most compactions come inside a turn, not between two. With the mode `off`, T3 also looks before each
tool call of a Claude turn, a delegated child's too. Within the same 20,000 tokens the turn moves
(`turnMove.ts`):

1. T3 queues the fresh session behind the running turn (message id `handoff:<thread>:<run>:turn:loud`).
   Its first text stands on its own and holds the request word for word.
2. Only then is the call refused, before it starts. The refusal says that T3 refuses it, at what size
   and where the session would compact (an agent that only reads "almost full" counts far less than
   its model's window and tries again), and asks the agent to end the turn with its notes as the
   reply. There is no extra notes turn. The kit's `bg-guard` lets such a reply through.
3. At the turn's end T3 puts the notes into the queued message and lets it start. The fresh session
   carries the same request on, and its last reply is the answer.

- **The size is stored at once** from the full line on (`nearCompaction`). Under it a working turn's
  size is stored every 10 seconds, and a fast turn passes the whole 20,000 in less.
- **Only the session's own calls are refused.** Claude's own subagents have a context of their own and
  work on. A turn with one in the background is not moved while it works: a fresh session would cut
  it off.
- **A parent gets one result.** A child with a queued run still works, so the notes are never taken
  for its result. The fresh session keeps the child's task and the result shape a program asked for.
  If a child's fresh session fails, that failure is the one result: T3 does not try it again.
- **It never strands a turn.** When the fresh session cannot be queued (a question is open, the session
  has background work running, which would end with it, or the send is refused), the call runs and the
  provider compacts. T3 tries again at a later call. `t3_submit_output` always runs.
- **Again, or after a restart,** the queued session is found by its id: the next call is only refused
  and no second session is made. If the restart cut the turn and nothing continued it, the queued
  session is taken out and the old one stays. The same when the person stops the turn, or it fails.
- A turn that ends without notes after a refused call still moves, with the recent conversation in
  their place. One that had no call refused was finished: its reply stands, and nothing is sent.
- A message sent meanwhile waits behind the fresh session and reaches it.
- A fresh session that fills up moves again, and still holds the first request.
- **Not covered:** Codex has no such check before a call here, so a long Codex turn still compacts.
  In 2 of 106 measured compactions one step jumped over
  the whole 20,000, so a rare one is left.

## Threads with a role

The assistant thread, each project's orchestrator, and the sub-orchestrators and gardener marked
under it (`server.threadRoles`, the calm sidebar's roles) can have their own mode: `roles` in the handoff settings, for example `handoff` while `mode`
stays `off`, so only the long-running role threads hand off early. A thread's own entry in `threads`
still wins, and a project's value replaces the server's whole, its `roles` too. A role pointer to an
archived or deleted thread changes nothing: that thread is not handed off anyway. A sub-orchestrator
or gardener whose orchestrator is no longer its project's orchestrator holds no role: `mode` decides.

The assistant (`threadRoles.assistant`) hands off by default: with no mode of its own and no
`roles`, its mode is `handoff`, whatever `mode` says. It runs for months, so its backstops are
small: `sizeTokens` at most 60,000 and `idleTokens` at most 30,000 (a lower value in the settings
stands, and `idleTokens` `0` still means never). It never runs the `agent` source, which costs a
write turn: with `source: agent` its handoff uses `none` (T3's state only); a `command` stands.
To stop it, set `roles` or the thread's own entry in `threads` to `compact`; `off` leaves only the
handoff just before the context is full.

Rolling back to a build without `roles` after setting it turns handoff off for every thread, not only
the role threads: an older build reads handoff settings with a field it does not know as off, and
its next settings save writes the default in their place. Clear `roles` ("Same as above") before
rolling back.

The new session runs on `modelSelection`, else the thread's current model, as for every thread, on
the account the order below picks. Then the model policy decides, as below.

A `modelSelection` on a provider that cannot run the thread's MCP profile is passed over, and the
new session stays on the thread's own model. That is the turn check's rule
(`mcpProfileDriverRefusal` in `fork/mcpProfile.ts`): a profile that leaves out outside servers runs
only on Claude or Codex, and `builtinTools: "none"` only on Claude. Without it, the assistant (its
built-in profile has no outside servers) moved to such a provider and then had every turn refused
(#879). The log says "handoff: the setting's model cannot run this thread's MCP profile" once per
thread and instance.

## The new session's model

The model policy ([`server.modelPolicy`](model-policy.md)) decides the new session's model, as it
decides an agent's pick for a new thread (`handoffModel.ts`):

- **Off** (the default): nothing changes.
- **Inside the rows:** the model and its options are kept as they are.
- **`enforce`, outside the rows:** an option the policy cannot check (one that picks an agent or a
  mode, such as OpenCode's `agent`, Kiro's `mode` or `_t3/session-mode`, or one the model list does
  not describe) is dropped first: when the same model without it is inside, the session stays on
  that model ("kept <model>, dropped agent: the policy cannot check it"). Otherwise the new session
  runs on the first row that runs on the same provider instance (its driver, a model the instance
  lists): a row for the same model first, then the rows in their order. A row with efforts runs at
  its `defaultEffort`, else its first effort (with ultracode off when the model turns it on by
  default and the effort is not ultracode); the same model keeps its other checkable options
  ("kept <model>, effort low -> high"), another model gets only the effort. The handoff message says
  which model it switched to ("Model policy: ..."), and the log has "handoff: the model policy picks
  the new session's model". The policy has no default model per role yet, so the rows' order is the
  choice: put the model long threads should run on first.
- **`enforce`, no row runs on that instance**, or a policy the settings file holds that cannot be
  read: the model is kept, and the message and the log say why. A handoff never moves to another
  provider for the policy; to change that, set `modelSelection` to a model in the rows.
- **`advise`:** the model is kept; the message says it is outside the rows.

The retry of a failed handoff run sends on that run's model, which the policy already decided.

## On the account order

A handoff follows the account order that applies to the thread's project
([`server.accountOrder`](settings/server.accountOrder.md), or the project's own), with the same rules
as a delegated task's: an account is at its limit when a window whose usage is current is at or
over 100 minus its `usagePacing` reserve. There is no setting of its own: with no order (the
default), a handoff runs as before.

- When the account the new session would run on (`modelSelection`'s, else the thread's) is at its
  limit, the new session starts on the first account in the order that has room and lists the
  same model, with the same options. Only accounts of the same provider, never another instance of
  the same login, never one the project turned off or the server no longer has.
- When the thread's own account is at its limit and the new session would start on another one
  with room, the end of a turn hands off now, below the size backstop too (the reason `account`).
  The old session writes its handoff on its own account first, as for every handoff; that write
  turn is short. The send reads the order again: when no account in it has room by then (its
  usage went stale or spent during the write turn), or the thread's own account has room again,
  nothing is sent unless the thread reached the size backstop meanwhile. The old session carries
  on and a later turn end decides again; a fresh session on the spent account is not started.
- An account whose usage is not current (stale, its reset passed, never read) is never moved to,
  and a thread whose own usage is not current is not handed off for its account.
- With no account in the order able to take it, a size or idle handoff starts where it would have,
  and nothing hands off for the account.
- The handoff message says in one line, `Account order: ...`, where the new session runs and
  why, naming each account it passed over.
- A thread the person pinned (or set to `pause`) in
  [`server.accountThreadRules`](README.md#serveraccountthreadrules) is never moved by the order and
  never handed off for its account; the `Account order:` line says so when an account is spent.
- A run that already failed at the limit moves the thread too: see below.

- A thread moves off an account once per reset window. When a sent handoff moved the new session
  off a spent account, T3 keeps that move (from, to, when, and when the spent account's full
  windows reset) in `handoff-account-moves.json` in the server's state folder. Until that reset
  (with no reset time: until the account it left has room again; never more than a week), the
  order moves the thread nowhere else: a spent account hands off nothing for it, and a size, idle
  or pressed handoff starts on the thread's own account. The message's `Account order:` line says
  so and when it may move again. A move by the model setting alone (no spent account) is not kept.
- The move is kept after the send. A file that cannot be read counts as no move, and one that
  cannot be written is logged: at worst the thread moves once more, never stays held on a spent
  account. A kept move older than a week is dropped at the next write.

- **Clean pause (Claude threads).** Before each tool call of a handoff thread (its sub-agents'
  calls too), T3 asks whether its account is at its limit and the order moves the thread now (the
  same plan a turn end would make). If so, the call is refused before it starts ("It did not
  run"), with the account it moves to and the ask to end the turn; every later call of that turn
  is refused the same way. The turn's end then hands off for the account as above, and the
  handoff message carries a `Clean pause: Paused before tool X; it did not run.` line naming the
  calls held, why, and where the thread runs now. The hold belongs to the turn under way, not a
  queued follow-up message. A call is held only when the turn's end would hand off (the turn end's
  own decision, as if the turn ended now): a thread under 20K tokens or with no size reading, one
  with a queued follow-up (that follow-up's own turn end decides, and its calls are checked
  afresh), or one its turn end would wait on (an active goal, background work, a pending
  request), runs its calls. With no order, no pacer, room on the thread's account,
  nowhere to move, or handoff off, every call runs; so does the handoff's own write turn. A held
  turn that ends with no handoff (stopped, failed, or its end no longer hands off) drops its hold,
  and the thread's later turns run unchecked until it next hands off. That mark is in memory
  too: it lasts until the thread's next sent handoff or a server restart, so a thread that never
  hands off again (handoff switched off, the order removed) runs its calls unchecked for the life
  of the process. A check that fails or takes over 10 seconds lets the call run, and keeps
  nothing. The hold is kept in memory: a restart drops only the message's line. Codex threads come
  later.
- **The thread's rule** (`accountThreadRules`). `pin`: no call is held for the account. `pause`:
  while the thread's account is at its limit, its next call is held the same way (with or without a
  handoff due: nothing moves), the refusal says the thread waits until that account has room (and
  when it resets), and the turn's end hands nothing off for the account. The thread then waits: T3 reads the account
  every 5 minutes and, once it reads open (or, with no current reading, once the reset it waited for
  has passed), starts the thread's next turn on the same account with the `Paused before tool X; it
  did not run.` line as its message. A turn that failed after its call was held (a full account refuses
  the request after it too) waits the same way, unless upstream's `autoResumeLimitedThreads` is armed
  for it: that resume goes instead. A thread switched to another account meanwhile resumes there once
  that one is not at its limit. A rule changed away from `pause` meanwhile resumes it at the
  next look. A snoozed thread resumes only once its snooze is over. The wait ends with no resume when
  the person stops the held turn or sends a message
  first (that turn's calls are read afresh, so it is held again while the account is spent), when
  any other newer turn starts (a background task's wake too), when a
  handoff of the held turn goes anyway (a person's press, or a size handoff, whose message carries
  the line), when the thread is archived, deleted or settled (auto-settled too), or after a week. A
  message that lands in the moment before the resume is sent runs first, and the resume after it. The wait is kept in `clean-pause-waits.json` in the server's state
  folder: a restart resumes it as before, a resume already sent is not sent again (the thread has a
  newer turn). A file that cannot be written keeps the wait in memory only, and one that cannot be
  read keeps none (both logged): after a restart that thread stays stopped until the person's next
  message.

Apart from the kept move, nothing is stored for it: each read of the thread (the turn end, the
settle, the send) reads the paces again, so a restart or a second trigger decides from the usage of
its own moment, and the handoff's per-run ids still send it at most once.

### A run that already stopped at the limit

When a turn fails because its account hit its usage limit, its end hands off when the order has an
account with room that lists the same model (the reason `limit`), at any size from 20,000:

- **Its account counts as spent**, whatever its usage reading says (stale, not read yet, or room
  left): the failure is newer. The `Account order:` line then says `its last run stopped at the
  usage limit` where it would name the spent windows.
- **Until the error's reset time.** When the limit error gives a reset time (`failure.resetAt`),
  the failure counts only until then: a turn end that waited past it, or a restart after it, finds
  the account with room again and hands off nothing for the failure. An error with no reset time
  counts as before.
- **The account that failed is remembered.** The move it causes is kept until the later of the
  error's reset time and the reading's (see the once-per-window rule above), so a later failure on
  the new account does not send the thread back to the failed one before it resets, even when the
  failed account's reading shows room. An error with no reset time and a reading with none keep
  the move only until that reading shows room, so the thread may then go back once.
- **No write turn.** It would run on the spent account and fail too, so with the `agent` source the
  message says the old session wrote none and carries parts 1, 3 and 4. The `command` source still
  runs (it uses no account).
- **Its request is not done**, and part 1 says so. What the new session does with it follows
  upstream's `autoResumeLimitedThreads`: on, the rules tell it to carry the request on; off (the
  default), it replies with one line saying the request is not done and waits for a person, as the
  thread would have waited for the reset.
- **It alerts.** The relay shows the run's failure, not a finish, so the handoff run is loud.
- **No room, another failure, an interrupted run, or no order:** nothing changes; upstream's limit
  recovery (a wait for the reset) goes on as before. After a handoff, that recovery no longer applies:
  the thread's latest run is the handoff run, not the failed one.
- **A restart before the send** reads the thread again at start (within the same lookback as the
  idle timer) and decides as the run's end would, with the same per-run ids, so at most one
  handoff is sent.
- **A restart between the send and its start:** upstream's recovery cancels the handoff or write
  turn as it does any server prompt. Where threads continue after an update
  (`continueThreadsAfterServerUpdate`), the start sends it once more (the handoff as its `:retry1`,
  the write turn as its `:resend`), never a third time, and the queue recovery held waits for that
  send. Only the event's command id tells recovery's cancel from a person's
  (`recoveryCancels.ts`). With the setting off, or when the send does not go, the queue resumes.

## Hand off now

A person can hand a thread off at once: **Hand off now** in the thread's menu (the sidebar's and the
chat header's). The item shows only for a thread on the app's own server with handoff on for it. It
is greyed out, naming what it waits on, while the thread is busy (a running turn, an approval or
question, a child's result not read yet, a fork or merge, background work, an active goal), and
hidden when a press would do nothing (just handed off or compacted, a newer turn running, under
20,000 tokens). A press decides as a turn end would, but skips the size backstop and the idle wait.
It settles first like any handoff and uses the same ids as the latest turn's own handoff, so a
second press, or a press while that turn's handoff is going, sends one handoff. A press on a busy
thread queues nothing: the toast says what it waits on, and the person may press again later. A
press that finds the thread busy again inside its settle ends unsent too; the turn end's own
decision goes on (its wait, then its idle handoff once the thread is quiet), as if no one had
pressed. The menu reads the item's state only when the settings this app holds may put handoff on
for the thread; off, the menu opens at once.

When a due handoff waits on a busy thread, a chip above the composer says "Handoff waiting on …"
and goes once it no longer waits.

A handoff shows in the thread as one gray line, not a page of text (#1529). The handoff's first
message shows "Context handed off" with its estimated token count and a fold chevron in place of
upstream's "New session" divider and the message's bubble; a click folds out the hidden items
(the write turn's request prompt, the old session's `[T3 handoff notes]` reply, and the handoff
message with its handoff number), and a second click folds them back. The `agent` source's write
turn prompt shows nothing, and its `[T3 handoff notes]` reply (with its meta bar) shows nothing
once the handoff's first message is in the thread (or one gray "Handoff notes" line before then),
and an identical `:retry1` handoff row collapses into the first handoff row so request + notes +
handoff message + retry are one gray line in total. The minimap's hover preview drops
the write turn, collapses an identical retry, and shows the short "Context handed off" label instead
of the raw handoff text.
The app knows the first message by its id (`handoff:<thread>:<run>`, with `:loud` or `:retry1`
after it), by the `[T3 handoff N]` header its text starts with and by its fresh session, the write
turn's prompt by its id (`handoff-write:<thread>:<run>`, with its marks) and the line that asks for
the `[T3 handoff notes]` marker, and the notes reply by its `[T3 handoff notes]` first line inside
a confirmed write turn (partial history without the run or write prompt stays visible). Any other message keeps upstream's look. Display only: the stored items keep their
full text, so `t3_thread_read`, the handoff itself and exports read it all (a thread reading itself
gets a line in place of the handoff message its own session started from, and the whole text with
that `itemId`); whether the line is
open is the row's own state and is not kept. Each fork element sits first in its upstream row and
hides its later siblings with CSS while marking them out of thread find; when thread find selects a
hidden request, notes, or identical `:retry1` row, the hidden row redirects the virtual list to the
visible fold owner (if offscreen) and the fold opens and highlights under the selected row id
(upstream server `ThreadFind.ts` stays untouched and still counts an identical retry record in its
total until a server seam is added)
(`apps/web/src/components/fork/handoff/handoffDivider.tsx`, `handoffNotes.tsx`). The calm sidebar
shows no message text, so it needs nothing.

The app reads `GET /api/fork/handoff/state?threadId=` (read access) and presses with `POST
/api/fork/handoff/now` and `{ "threadId": ... }` (operate access). A thread that cannot be read
answers as off.

## An agent's own handoff

An agent can ask for its own thread's handoff with the T3 tool `handoff_now` (no arguments; in the
`waits` tool group). It acts only on the calling thread, which the server knows from the agent's
MCP credential, and only where a person turned handoff on for that thread. The tool answers at once:

- `queued`: the request is made in the agent's running turn. When that turn completes, the thread
  hands off as a press of Hand off now does (no size backstop, no idle wait), with the turn's own
  ids. Unlike a press, a thread that is busy at the turn end (a question open, a child's result on
  its way in, background work) is waited for, and hands off once it is quiet; the "Handoff waiting
  on …" chip shows what it waits on. Calling it again in the same turn asks for the same handoff.
- `started`: no turn was running; the thread hands off once it is quiet.
- `already`: no turn was running and a handoff of the thread is under way (a person's press, or an
  earlier request); no second one starts. A press then waits out a busy thread as a request does,
  instead of ending, so the agent's request is not dropped.
- `off`: handoff is off for the thread, or its handoff model cannot run (see "A handoff that cannot
  run"); nothing happens.
- `skipped` with a reason: under 20,000 tokens (`too-small`), in or just after a handoff
  (`last-run-handoff`), or just compacted (`last-run-compact`); nothing happens.

A turn that fails or is interrupted drops the request. So does a newer run: a message from the
person or a child that starts a turn before the handoff is sent wins, and that turn's own end
decides as usual. The request lives in memory (see Limits).

## One owner per thread

With handoff on for a thread (mode `handoff`, from the server, its project or the thread's own
entry) and a handoff that can run, upstream's idle compaction skips that thread, so a compaction
and a handoff never both act on it. The handoff settings alone decide what happens when it sits
idle: `idleTokens` `0` means no idle action at all. The check happens at the moment compaction
would send, so a setting changed while compaction waited counts. With the mode `off` the handoff owns
the thread only once it is [almost full](#just-before-the-context-is-full); below that, and with
`compact`, upstream's idle compaction works as before. If the thread is missing, or the thread or the settings cannot be
read at that moment, compaction goes ahead. Nothing is remembered between two checks.

Three cases where neither acts for a while (each one idle spell; the next turn end decides again):

- **Handoff switched on while compaction waits.** The handoff service already decided "off" at the
  turn end, and compaction is now skipped at the send. Nothing acts on that idle spell; the handoff
  starts from the thread's next turn end.
- **The handoff's instance added back while compaction waits.** The same: the handoff service found
  it could not run at the turn end, and compaction now finds that it can (see below).
- **The handoff's instance turned off or removed after compaction skipped.** The mirror case. Both
  timers fire shortly before the cache expires, and the handoff also waits out the settle, so
  compaction's send can come first, find a handoff that can run, and skip. If the instance is then
  turned off or removed before the handoff's own read (after the idle sleep, or in the settle), the
  handoff stops too. The same goes for the mode switched from `handoff` to `off` after compaction
  skipped.

### A handoff that cannot run

A handoff runs on `modelSelection` from the setting, else the thread's current model. It can run
only when that provider instance is on for the thread's project (upstream's
`resolveProjectProviderInstanceEnabled`, the rule its idle compaction uses for its own instance) and
is registered (upstream's adapter lookup, which is where a send to a removed instance fails). When
it cannot run, handoff does not own the thread: the handoff service sends nothing, and upstream's
idle compaction works as it would with handoff off. Both read this through one function
(`threadHandoff` in `handoffOwner.ts`), so they never disagree. Each logs "handoff cannot run;
idle compaction covers this thread" with the instance and the reason (`instance-off` or
`instance-missing`); the thread itself shows nothing. The size backstop does nothing at such a turn
end; the provider's own compaction at its context limit still applies.

- **Removed.** A removed instance usually has no config left, so it already reads as off (only the
  built-in `codex` and `claudeAgent` are on without one). The registry lookup also covers an
  instance that has a config but is not running: a bad config, or secrets that cannot be read.
- **Turned off but still registered.** A turned-off instance stays in the registry, and upstream's
  orchestrator does not check "on" when a message starts at once. So before this rule, the handoff
  run started on the provider the person had turned off. Now the handoff counts it as cannot run.
- **Checked again at every step**: the turn end, after the idle sleep, after the settle, and before
  a retry of a failed handoff run. An instance turned off or removed meanwhile stops the handoff;
  compaction checks at its own send.
- **Added back or turned on again.** The next turn end (or the next check of a waiting compaction)
  sees it, and handoff owns the thread again. That one idle spell may have neither (above).
- **The retry of a failed handoff run** sends on the run's own model, which may differ from the
  one the setting names now. So it checks both: the setting's instance (as every step does) and the
  run's own (`handoffInstanceBlocked`, the same rule). If either is off or not registered, nothing
  is sent again, the text stays in the thread and the log says why. Nothing is stored for this: the
  run carries its model. Idle compaction already decided for that spell (upstream starts it only
  after a completed run), so the next turn end decides again.

To change what happens, fix `modelSelection` where it applies (the project's override, if it has
one, replaces the server's handoff settings whole), or set the mode to `compact`. A
thread's own entry wins over any mode, so if the thread has one, change that entry.

## Only at a quiet thread

A thread is quiet when none of these is true: a run is queued or running, a request (an approval or
a question) is pending, a child's result is on its way into the thread, a fork or merge is being
applied, the session itself still runs background agents or commands, or the session's goal is
active. Running T3 child tasks never count: their results arrive in the new session.

At the size backstop, a thread that is not quiet waits: the service reads it again each time the
thread changes, and hands off as soon as it is quiet (unless a newer run finished meanwhile). A
child's result on its way does not hold a size handoff: it arrives in the same thread. In the
idle window it does not wait: the next turn end starts over. Background work holds a size handoff only
for a time (see [Past the hard line](#past-the-hard-line) for the limits), and while it waits the
agent cannot start more.

The service decides from what it read, but something else can land before the handoff does. So it
checks twice more around the send:

- **Settle.** Once the thread is quiet and the handoff is due, the service waits up to 10 s and
  reads the thread again. The relay holds a "finished" alert for 5 s in case the run goes on, and longer
  while it shows more work: a running T3 child, an awaited PR watch, a monitor's wake, or a child's
  request. A handoff run that starts while the relay holds would drop the person's alert for their
  own turn. So during the settle the service reads the thread as upstream's relay shows it
  (`projectThreadAwarenessV2` on the thread's awareness shell, with a live child's request on it):
  at the start, every second, and on every request or run event. Only when every check showed
  "finished" is the handoff sent quietly; otherwise, or when a read fails, it is sent as one that
  alerts (see "No second relay alert"). The settle only earns that quiet, so it ends at the first
  check that does not show "finished": a thread with running children or queued messages hands off at
  once. Only the idle window's handoff, which nothing waits for, always takes the full time. Children
  never hold the handoff back. The 10 s is a fixed sleep, so a change of the wall clock does not cut
  it short. If the thread stops being quiet meanwhile, the settle starts over once it is quiet again;
  so does a late update that takes over a newer run. A repeated update of the run being handed off
  (its checkpoint, a child settling) does not: the loop that has it goes on.
  At the idle window, a reply from the person inside those 10 s wins: it runs in the old session,
  on its full context, and that turn's end decides again. A size, account or limit handoff does
  not lose its place (next point).
- **First and alone.** When a turn's end hands off for size, account or a limit, the thread's queue
  holds everything but the handoff's own sends until the fresh session has started: through the
  settle, the write turn (the old session's notes) and up to the handoff run's start. The
  orchestrator asks the handoff service (through `fork/threadQueueGate.ts`) under the thread's
  lock, at the first start after the run ended, before any queued run can start. A child's result,
  a PR watch's wake, a send or a person's message that lands meanwhile, also right after the write
  turn ends, queues in order and reaches the fresh session. The hold ends when the handoff run
  starts, or when the handoff is not sent (it decides anything else, such as waiting for the
  session's own background work, is refused for good, or the mode is turned off). It lives in
  memory only: after a restart, the first start decides again from the thread's records and arms
  the handoff, so no queue stays held. The idle window's handoff never holds the queue.
- **Right before.** The thread must still be quiet, and its latest run must still be the one the
  handoff was made from. Otherwise nothing is sent.
- **Right after.** If something landed in between, the orchestrator has queued the handoff behind
  it. The service cancels the queued handoff (upstream's own "remove a queued message"), which
  refuses a run that already started. It cancels only when another run is queued or under way:
  upstream also queues a send behind a source turn that completed but whose checkpoint capture
  has not committed yet (`holdRunAwaitingCapture`), and starts it once the capture commits. That
  handoff is kept, and watched until it starts: a run that queues on the thread first (a person's
  message, a child result) cancels it the same way, so the new session never acts on its notes
  before it reads a newer message. The watch follows the thread's run events on its own fiber,
  for an hour at most; a restart ends it, and upstream then starts the handoff as before.
- **Never silent.** A handoff (or write turn) that is dropped right before or cancelled right after
  logs a warning and writes a `system_notice` "Handoff not sent" on the thread (on the cancelled
  run, or on the thread's latest run for a drop), which the thread and `t3_thread_read` show. Its
  id is fixed per handoff message, so a repeat replaces it. A repeat of a handoff that already went
  out, and one whose thread was archived or deleted meanwhile, is only logged.
- **One at a time.** A thread's sends run one after the other, each from its check to its dispatch, so
  two triggers at once make one handoff, also after a refusal (each try then has a command id of its
  own). No wait between two tries holds the others up.

Without a write turn, a message from the person or a child result that lands first always wins, and
nothing of theirs is lost. The send and the cancel are one step that a late event or a shutdown cannot cut in half. One
narrow case remains: if that message's whole run ends between the send and the cancel, the handoff
runs after it. Nothing is lost then either, but the handoff's text does not include that
last turn; the new session can read it in the thread.

### A message during a handoff

With the `agent` source, a size handoff costs a whole write turn, and messages often come while it
runs. The chat shows “Starting a fresh session. Your message goes in next.” while the notes
are being written, while the fresh start waits in the queue and during startup. The queue controls
hide Send now in that window. A press from a stale client cannot send into the notes or move a
message ahead of the handoff while the gate is held.

- **Queued early.** Once the write turn runs at its provider, the service already queues the handoff
  behind it, as a fresh start with the handoff's usual ids. Not sooner: a stop would end the turn at once
  and start the handoff. Upstream runs a thread's queue in order and runs what is
  queued behind a fresh start in the new session. Each queued message keeps its text, attachments,
  sender and place. A message that queued just before the handoff is passed with upstream's reorder.
- **Filled in at the end.** When the write turn ends, the service edits the queued run
  (`queued-run.edit`): the notes, T3's state as it is now, and the model. If the queue is held (the
  write turn timed out or failed, or the server restarted), the service resumes it.
- **Started before the edit.** Upstream can start the queued run first. Its first text stands on its
  own: it tells the new session to read the notes in the thread's last reply, and what applies when
  there are none. The queue gate parks the queued handoff until its notes are in
  (`ThreadQueueGate.park`), so this is left for a restart, and for a send that has to wait for minutes
  (background work, a refusal). The service then counts the thread as handed off, keeps the account move and, if the
  messages behind it are held, resumes the queue.
- **The first provider step.** Part 1 lists senders only. When the fresh provider turn starts,
  the server offers typed messages from the notes and the gap alongside messages parked during
  startup, in queue order. The new session is asked to act on a delivered message first. Each
  promotion uses the existing command receipt and moves the original message into that turn
  under the thread lock. A second press or repeated provider update cannot promote it again.
- **When steering would stop work**, the original message waits for its own turn. The same
  applies to commands, “Wait until done” and automatic notices. If nothing arrives during
  the handoff turn, the agent can end it with one line so the queue can continue. If the
  provisional handoff starts before the edit, it asks the session to check `t3_queue`.
- **Recovery.** Until promotion commits, a failed or timed-out write, a retry and a restart
  all leave delivery with the saved queue. Stop keeps its holds. A fresh start checks the
  saved runs again, skipping held rows and missing messages. After promotion the usual
  unread-steer and restart rules apply. When the server cannot tell whether a provider read
  a message before a restart, it holds the follow-up for the person to decide.
- **Background work** that began in the write turn is not waited for any more: the service ends it and
  the message names it. If the decision already went past such work, nothing is queued early.
- **The old session stays** when the write turn was taken back: someone (not T3's own timeout) stopped
  it, or steered a message into it. A Stop after the write turn ended counts too, while the handoff
  waits for a slot, for background work or for its next try. Both are read from the stored turn, so a
  restart loses neither: at each change of the thread while the handoff waits, and right before each
  send, edit and resume of a handoff (`dispatchUnlessTakenBack`, the one place they all pass). It also
  stays when another run has already started in it. The service takes the handoff out of the queue, the
  messages stay (held, if a Stop held them), and the next turn end decides again.
- **What is left of that race.** Upstream has no "start only if" for a queued run. If the write turn
  ends between the service's last look and its send, or a stopped one ends before the service has taken
  the handoff out, the handoff can start with its first text. Upstream also keeps one stop per run: a
  person's Stop after T3's own timeout stopped the same write turn is not stored, so it is not seen.
- **A failed handoff run** is sent again before the messages that wait behind it; they follow the retry.

A restart loses nothing: the handoff and the messages are ordinary queued runs, which upstream keeps and
holds. The service picks the write turn up again and fills in the same queued run, so there is never a
second handoff. The queued handoff is removed if the thread has passed that write turn, if the turn was
taken back, or if handoff is now off or cannot run (its provider instance is off or missing): at the
restart (threads used in the last week), or at the next turn end.
A person's message sent while nothing runs starts at once in the old session; the handoff is then removed.

Two cases still cancel the handoff: a child result that queues in the moment between the write turn's
start and the early queueing (upstream does not let a reorder pass it), and a message that lands at the
write turn's end when the early queueing was refused, for example for want of an agent slot. Handoffs
for another reason than size are not queued early.

### Past the hard line

The hard line is `refuseMarginTokens` under Claude's auto-compact point. Past it, a turn whose end
hands off for size has its tool calls refused, so it ends before Claude compacts it. The exceptions go
by tool name, not by path: `Write`, `Edit`, `MultiEdit`, `NotebookEdit` and `TodoWrite` run on any
file, and so does a `Read` of a file up to 16 KB. They are meant for the agent's notes, but T3 does
not check that. If T3 cannot read the thread for this check, it refuses only where its last read of
the same session said the turn end hands off.

Background work of the session (its own agents, commands and monitors) ends with the session, so a
size handoff waits for it, from the size backstop on, but not forever: an orchestrator that hands all
its work to background agents always has some, and a wait without end let Claude compact the thread
before any handoff:

- An agent, or a command the agent said it waits for, gets 30 minutes. Any other command or monitor
  gets 10, as it is often a dev server. The time counts for each task from when the handoff first
  waited for it, also while more messages run in the old session, and a later turn does not
  restart it.
- Then T3 ends the old session with the work that is left and sends the handoff, which names that
  work. A provider whose one process serves several threads keeps its process.
- While the handoff waits for background work, from the size backstop on, a call that starts more
  is refused: an `Agent` (unless `run_in_background` is false and it is not remote), `Monitor`,
  `Workflow`, and a `Bash` or `PowerShell` command with `run_in_background`. `SendMessage` still
  runs, as a running agent may be waiting for a reply. The refusal says to start new work
  as a T3 child (`delegate_task`, `t3_thread_launch`), which runs on across the handoff. Other calls
  get the wrap-up note below the hard line.
- A Claude sub-agent compacting its own context is not reported as the thread compacting.

When the orchestrator refuses a send (the session can have work T3 has no row for, such as a wakeup
it set itself), the service tries again each minute. After 30 minutes a size handoff ends that work
too; one that is still refused leaves a "Handoff not sent" notice on the thread. An agent's
`handoff_now` on a thread at the size backstop is a size handoff here too. A read of the thread that
fails is tried again each minute as well, for 30 tries.

An input size refusal ends the attempt immediately. The queue continues and a notice explains
why automatic handoffs have paused for that session. A person can still use **Hand off now**.

## The message

T3 reserves 2,000 characters below the provider input limit and measures the message after
expanding assistant quotes. It drops recent conversation first, then shortens lists at entry
boundaries and names the tool that reads the rest. If the notes still cannot fit whole,
the new session reads the original reply with `t3_thread_read`.

The new session's first message has these parts:

1. **T3's state**, read when it is sent: the handoff's number, the thread, the run it was made from,
   the model and effort of the new session, the open child tasks (and which wait for an approval or
   an answer), its waits and scheduled tasks, open and watched pull requests with their state
   and checks, counts of other linked requests, and queued messages. An agent reads the same lists, but for the queue, at any
   time with the T3 tool `state_now` (no arguments, its own thread; in the `waits` group and the
   narrow `read` group).
   Both end with the output of each [`orchestratorState`](settings/server.orchestratorState.md)
   source under its name (none set: nothing). The sources may take 10 s, so a handoff queued behind its
   write turn reads them while the old session writes, and the message says when they were read.
2. **The old session's own handoff**, from the setting's `source`:
   - **`none`** (the default, and a handoff setting saved before the sources existed): no part 2
     but a line that no source is set. Nothing else runs.
   - **`command`:** T3 runs the program in `command` in the project folder, with the runner wait
     checks use (`makeSettingsProgramRunner` in `waits/WaitJudges.ts`): no shell, a 60-second
     timeout (the process is killed; what it printed so far is not used), a 32 KB cap on stdout
     and on stderr each (warnings count too), its stdin closed, and a short list of the server's
     environment plus the thread and project ids (`T3CODE_THREAD_ID`, `T3CODE_PROJECT_ID`). Its
     output, trimmed, is
     the handoff, fenced as the command's notes (see the `agent` source's fence below). It must only
     read and be safe to run twice: a second trigger for the same run may run it again. It runs
     once the settle is over, right before the send; a handoff waiting for an agent slot keeps its
     result, a failure too, and does not run it again. A stale state file is caught by part 1,
     which T3 reads fresh, and the notes' intro says they come from an outside program and may be
     out of date, so the new session checks each item before acting on it. A program that is
     missing or cannot be run reads as "its program could not start" (exit code 126 or 127, as
     `timeout` reports it on Linux).
   - **The environment** is only `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`,
     `LC_CTYPE`, `TZ`, `TMPDIR`, the `XDG_*` folders (those the server has) and the two ids, not
     the server's tokens and keys (`HANDOFF_COMMAND_ENV_KEYS` in `handoffCommand.ts`). T3 starts
     the command through `/usr/bin/env -i` with that list, as the runner it shares with wait checks
     always adds to the server's whole environment (upstream's `processRunner.ts`). A program that
     needs more sets it itself. On Windows there is no such program: the command gets the server's
     whole environment there. A program path with `=` in it fails, as `env` would read it as a
     setting.
   - Point `command` at a program outside the repository: one inside it (`./scripts/x`, or a
     script an interpreter is given) can be edited by an agent. A save that sets a new command
     checks the command's words against the disk (`fork/handoff/handoffCommandSaveCheck.ts`). It
     guards against mistakes, not against the person (the setting is theirs alone). It refuses:
     - a program that is not a full path on the server's OS, not a file, or inside a git checkout
       (a folder above it, or above the file a link points to, holds `.git`);
     - for a known interpreter (shells, `python`, `node`, `ruby`, `perl`, `php`, `lua`, `tclsh`,
       `pwsh`, `Rscript --vanilla`): its script (the first argument that is not an option,
       whatever its ending) by a relative path, missing, or inside a checkout, a folder Python
       would run (`__main__.py`) too; and a module found by name (`python -m x`, `node -r x`,
       `--import x`), as that is looked up from the project folder;
     - for any program: an argument ending in a script ending (`.py`, `.sh`, …) by a relative
       path, or by a full path that is missing; a full-path argument that is a file inside a
       checkout;
     - `env` running a program by name (found on the `PATH`), or with `-S` or `-C` however they
       are written (`-S'cmd'`, grouped as `-iS'cmd'`, `--split-string`, `--split=cmd`, `--chdir`);
       otherwise the program after `env`'s options (`-u NAME` and `-a NAME` skip their value) and
       settings is checked as above;
     - programs that run what a file in their working folder says: `make`, `just`, `rake`, `npm`,
       `npx`, `pnpm`, `yarn`, `cargo`, `go`, `gradle`, `mvn`, `ant`, `task`, `tox`, `nox`,
       `poetry`, `pipenv`, `uv`, `composer`; and `bun`, `bunx` and `deno`, whatever script they
       are given, as they read their config from it first (`bunfig.toml`'s `preload` runs project
       code, `deno.json`'s import map changes what a script imports); `R`, whatever it is given,
       and `Rscript` without `--vanilla` among its options (before its script or `-e`), as R
       sources `.Rprofile` and reads `.Renviron` from its working folder before the script.

     It does not catch: code given inline (`sh -c '…'`, `python -c '…'`, which may itself run
     project files); wrappers other than `env` (`nice`, `timeout`, `xargs`, …), whose program is
     not followed; interpreters and runners not named above, or under another name; an option
     that takes a value the check does not know, which can hide the script; a program that reads
     files or config from the project folder by itself (a script that imports a project file,
     `git`, which reads `.git/config`, which can name programs to run); a folder argument to a
     program that is not an interpreter; and anything changed on disk after the save. A command
     already stored at the same place is not checked again, so a file moved since, or a hand
     edit, blocks no other save; it then fails at the handoff as "its program could not start".

   - **`agent`:** once the settle is over, T3 sends the old session one normal turn, the write
     turn: the setting's `instructions` (empty: a built-in text that asks for the goal, decisions with
     their reasons, open promises and the next step), then the facts T3 adds itself (part 1), so the
     notes leave them out, then "start your reply with this line, alone: `[T3 handoff notes]`" and a
     size of 6 KB. In a session that began from a handoff it asks for that one's notes, updated: the new
     notes stand alone. The 6 KB is only asked for; a longer reply
     counts too, cut at 32 KB. It runs on the old session as it is (no
     model change, no fresh context), so its cache is still warm, with the same check before it as
     the handoff (a thread that moved on drops it) and an agent slot when the server has a gate.
     Its ids are fixed per source run (`server:handoff-write:<thread>:<run>`), so a second trigger
     does not send a second one. The reply, after the marker line, is the handoff, fenced as the
     old session's notes (every reply that starts with the marker, joined, as a stop hook can make the
     session add to its notes in a second one). Over 32 KB in UTF-8 they are cut, not dropped: the
     newest reply goes first, the cut is at a line's end, and a first line says so and that the
     thread has the rest. **The fence:** part 2 goes, as written, between a begin and an end line that carry
     a token of 128 random bits drawn for this message (`----- end handoff from the old session
     <token> -----`), after a line saying the notes end only at the end line with that token. The
     notes were written before the token was drawn, so no line of theirs (a copy of the end line,
     one with a guessed token, look-alike letters of any script, markup, odd line breaks) ends
     them early or fakes another part of the message; notes that happen to hold the token get a
     new one. A handoff sent again (a second trigger, a slot wait) draws a new token; a failed
     handoff's retry resends the same text.
     - **Part 3 leaves out** the write turn's prompt and its marked reply. A message the person
       steered into a write turn, and the answer to it, stay in later handoffs' part 3.
     - **No handoff at all** (the old session carries on with everything it had, and the next turn
       end decides again): the write turn was stopped by anyone but T3's timeout, also when it
       still completed, or another message joined it (steered in, so the old session answered it
       there). The handoff's check also drops it when anything ran after the write turn.
     - **A write turn that does not count**, which fails as below: it failed; it did not end within
       4 minutes of its request (the idle window it starts in), so T3 stops it (`run.interrupt`
       with T3's own reason, which tells it from a person's Stop) and waits up to a minute more
       for it to end; or its reply has no marker on the first line, is empty, or is only the
       marker.
     - **Bounded.** At the size backstop and for the account (the reason `account`), when the
       last write turn or handoff of the thread is a write turn T3 had to stop, the next handoff
       skips the write turn and sends parts 1, 3 and 4 at once, so a slow provider cannot keep a
       thread growing behind write turn after write turn, nor spend more of a spent account. At
       the idle trigger and at a person's press a write turn runs again.
     - **Not lost.** The write turn's handoff is sent by whichever loop finds it as the thread's
       latest run: a late update of an older run, or a restart while it runs, starts a new loop, and
       that loop carries the write turn on to its handoff, with the same ids. A write turn that did not stop even after T3's stop sends its handoff when it ends.
       A restart after the write turn ended but before its handoff went out (it waited for a slot or
       for background work, or was refused) is found at the start: a thread whose last run is still
       that write turn goes on to its handoff if the write turn ended within 24 hours. An older one, up
       to a week, gets one "Handoff not sent" notice instead. A thread that is archived, moved on to a
       newer run, or is settled and was last touched over an hour before the start is left alone. The
       handoff then does not name background work T3 ended just before the restart.
       A restart that cuts the write turn short ends it `cancelled`, and upstream continues it in a
       new run (`restartContinuationOfRunId`, with upstream's own "continue" prompt; a
       continuation that fails before it starts is continued again, up to 3 in a row). T3 takes
       that chain of runs as the one write turn: the handoff waits for its last run, judges the
       chain's replies in order without upstream's prompts, and sends with the same ids, once; no
       second write turn starts (`handoffWriteChain` in `handoffFacts.ts`). Each run of the chain
       gets the 4-minute timeout from its own request. A run of the chain that ended cut short
       with no continuation yet is judged only once upstream owes none: while upstream's
       `effect:restart-continuation:<run>` row is pending (written with the cancel at a restart, or
       due after upstream's retry delay for a continuation that failed before its prompt), or
       upstream's `continuationStartRetryDelayMs` says a retry is coming and its row is not written
       yet, the handoff waits for it: for a written row, until upstream's effect worker settles it,
       however late a busy restart makes that (the worker runs a few rows at a time); for a retry
       whose row is not written yet (upstream writes it right after the failure), up to a minute
       past the time it is due. A continuation that still does not come leaves the chain judged as
       it is (the log says so). A row that cannot be read counts as owed, never as "no row": the
       handoff reads it again every 5 seconds, with no time limit, and logs a warning each time, so
       it is never sent without its notes; an outbox that stays unreadable keeps that one handoff
       waiting (other threads go on). The row's id is upstream's own, which upstream does not export:
       `handoffContinuationRow.test.ts` runs upstream's restart writer and checks the handoff finds
       its row.
     - **Quiet.** A write turn that completes is marked quiet as the handoff run is (same rule,
       same `:loud` suffix when the settle saw the relay not show the person's finish), so its end
       does not alert. A write turn started where the fallback follows its failure (the size
       backstop, account order, or a person asking) has `:fallback` in its message id, before
       `:loud` (and `:account` before `:fallback` when the account order started it, so a restart
       still runs the send-time account guard); it is quiet
       when it fails too, as the fallback, with the reason, follows at once. At the idle trigger
       nothing follows a failed write turn, so it has no `:fallback` and its failure alerts as
       upstream's failed run, besides the server log's "handoff write turn did not count". Found
       after a restart, an `:account` write turn keeps the `account` reason and a `:fallback` write
       turn gets the fallback. One the person steered into
       alerts. Upstream's alerts for a failed run (the relay's in
       `packages/shared/src/agentAwareness.ts`, the browser's in
       `ThreadNotificationCoordinator.tsx`) honour the mark once their announced seam lines are in
       (`.github/fork-seams.json`); until then any failed write turn still alerts there. Those lines
       also quiet a failed run a person asked to stop, as a completed one already is. A failed
       handoff run is not marked: its retry, or its alert, follows.

   **If the source fails** (for `command`: an exit code other than 0, a timeout, empty output,
   output over the cap, a program that cannot start, a project that cannot be read; for `agent`: a
   write turn that does not count): at the idle trigger the handoff is skipped, and the next turn end
   decides again. At the size backstop T3 hands off with parts 1, 3 and 4 only, and the message
   says that the source failed and why. The server log says so in both cases ("handoff command
   failed", "handoff write turn did not count").

   The command is code that T3 runs, so only the person's settings set it: `handoff` is a
   person-only setting (no T3 tool's input may name it), and a repository's `t3.json` has no
   `handoff`.

3. **Recent conversation** uses upstream's selection with an 8,000-character budget when notes
   are missing, still being written, or a request stopped at a usage limit. With completed agent
   or command notes, only a separate exchange steered into a write turn can appear here.
   The full thread remains available through `t3_thread_read`.
4. **The rules**: historical material is context, not a request; do the notes' open items that need
   no outside event now; for each other one, name the wake that brings it back (a child task, wait,
   watched PR or scheduled task) and set one only where none covers it; a list part 1 says is
   unread is checked first (`wait_list`, `list_scheduled_tasks`); then reply with one line and
   stop; older history is in the thread (`t3_thread_read`). Part 1 always has a line for each of
   those four: the open child tasks, the open waits (`wait_for`; "off" where the server has waits
   off), the watched PRs and the thread's scheduled tasks (enabled ones whose runs come back to
   this thread; a one-time task whose run was read is over and left out, one that failed or still
   waits in the queue stays). A waits or scheduled-tasks list that cannot be read within 2 seconds, or at all,
   says "unread" and names the tool to check with, so the new session never sets a second wake
   because a list was missing.

The new session uses `modelSelection` from the setting, else the thread's current model, always
written out in full, as the model policy leaves it ([The new session's
model](#the-new-sessions-model)). The message says when no effort is set.

## After the handoff run

- **Read stays read.** If the person had seen the thread before the handoff, the handoff's own
  completion does not mark it unread.
- **One retry.** A handoff run that fails is sent once more with the same text. If that also fails,
  the text stays in the thread and the server log says so; the next turn end decides again. A
  handoff the person stopped stays stopped: an interrupted handoff run is never sent again.
- **No second alert.** The person's turn alerts once, in the browser and through the relay (phone
  and other devices). A completed handoff run then does not alert again: the thread shell shows it
  as upstream shows a stopped run (`latestRunStopRequested`), so the browser gives no notice and the
  phone's card for the thread is cleared, not shown as finished. It is quiet
  only when the settle saw the relay show the person's finish at every check, and the run was
  requested at least 5 s after the person's run finished, so their alert went out first. Otherwise
  the service sends it as one that alerts: its message id ends in `:loud`, and the run alerts when
  it finishes, as the turn's finish. The mark is the run's own message (its `handoff:` or `handoff-write:` id, sent by
  the server as an agent, with or without `:loud`) and the two runs' times, all stored, so a restart
  keeps it. A failed handoff run, its retry (the last alert said "failed"), a run the person
  steered a message into, and the next real turn alert as before. The rule is
  `fork/handoff/handoffShell.ts`, read in both of the shell's reads (JavaScript and SQL, one line
  each in `ProjectionStore.ts`), and every shell reader, the relay included, gets it from there.

## Limits

- Timers, waits and the settle live in memory. After a server restart, the next turn end, or a late update of
  an older run, decides again, with a fresh settle. At start the service sets the idle timer again for each
  active thread with handoff on whose last turn completed less than an hour before (no prompt cache lasts
  longer): as the idle timer, not as a turn end, so it sleeps to the window, hands off at a quiet thread
  while the cache is warm, and skips a cold one. A size backstop's handoff, or a wait on a busy thread, that
  a restart cut short waits for the next turn end, except past the hard line: that turn's end decides
  again at the start (the session's background work ended with the server). A thread with a loop by then (a turn end, a press,
  an agent's `handoff_now`) keeps it, and a press or a `handoff_now` after the start takes the re-set
  idle timer's place. A crash between the send and the cancel leaves a queued handoff queued; it runs
  after the newer run.
- A press of Hand off now lives in memory too: a restart before its settle ends forgets it, and
  the person presses again. So does an agent's `handoff_now`: a restart before its turn ends, or
  before the handoff is sent, forgets it, and the turn end decides as any other.
- The same run never hands off twice: the check before the send drops a second trigger, and every
  trigger for one run uses the same ids, so one that got past would replay the first. A cancelled
  handoff spends that run's ids; the next run's turn end decides. After a restart, a write turn
  that is still running, or ended less than its 4-minute timeout ago, is carried on to its handoff
  (the same ids, so at most once); one that ended longer ago is left, and nothing more is sent for
  that run.
- A browser that is offline from before the person's turn ends until after the quiet handoff run
  completes (asleep, network drop) gets no notice for that turn when it reconnects: it sees only the
  quiet run. The relay's alert for the turn (phone and other devices) still goes out.

## For developers

- Fork code: `apps/server/src/fork/handoff/` (`HandoffService.ts`, `handoffDispatch.ts`,
  `handoffFacts.ts`, `handoffMessage.ts`, `handoffCommand.ts`, `handoffAgent.ts`, `handoffDecision.ts`,
  `handoffAccount.ts` (the account order, read with `usage/accountOrder.ts`),
  `handoffQuiet.ts`, `handoffRuns.ts` (which runs of a long thread a handoff reads),
  `handoffNewer.ts` (the queued messages), `handoffShell.ts`, `handoffRelayView.ts`, `handoffRoutes.ts`). Settings and the routes' shapes:
  `packages/contracts/src/handoff.ts`. The app's parts: `apps/web/src/components/fork/handoff/`
  (the menu item and the chip), each joined to upstream's files by seam lines. The agent tool
  `handoff_now` is in the fork's own toolkit (`apps/server/src/mcp/toolkits/waits/handoffNow.ts`,
  registered in `layerForkTools`); it reads the service with `Effect.serviceOption`, so a server
  without it answers `off`.
- `Orchestrator.ts` stays upstream's (the fork check refuses edits to it). Every handoff send goes
  through `dispatchHandoff` (`handoffDispatch.ts`), and a test checks that. The service starts from
  `ForkLayers.layerRuntimeServices` (`apps/server/src/fork/forkLayers.ts`), which `server.ts`
  already wires.
- One owner per thread: `handoffOwner.ts` wraps upstream's orchestrator for the runtime's workers
  and skips only an idle compaction send to a thread with handoff on. `IdleCompactionService.ts`
  stays upstream's; `server.ts` gets one fork line,
  `Layer.provide(ForkLayers.handoffThreadsSkipIdleCompaction)`, first in the pipe of
  `layerRuntimeCoreDependenciesBase`, and a test checks it is there. `threadHandoff` (same file) is
  the one place that picks a thread's settings and decides whether its handoff can run, for both the
  wrapper and the service; its instance check, `handoffInstanceBlocked`, also checks a retry's own
  instance. One table of cases (`runnableCases` in `handoff.testkit.ts`) tests both.
- The message reuses upstream's handoff budget (`handoffBudget`) and transcript reading
  (`ContextHandoffService.ts`); nothing is copied.
