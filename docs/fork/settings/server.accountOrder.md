# `server.accountOrder`

Default: `[]`, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

The accounts a delegated task moves through when its own is at its limit, first to last. When a
task the agent named no instance for would start on an account that is spent (a window whose usage
is current is at or over 100 minus its `usagePacing` reserve, as the pacer releases it over the
window's last 12 hours), it starts on the first account in the order that has room and can run the
same model, options and runtime mode, and the reply says so in one line. An empty server list uses [automatic switching](server.accountFailover.md) when enabled. An explicit empty project list disables switching for that project.

- Only accounts of the same provider, never another instance of the same login (it shares the
  limits), and never one the project turned off.
- An account whose usage is not current (stale past the refresher's bound, its reset time passed
  with no reading since, never read) takes no work. An account marked `noLimits` counts as having
  room, so an API key listed last is a deliberate last stop.
- With no account in the order able to take it, the task starts as asked, with a note naming each
  account and why. Holding it is the pacing gate's call (`usagePacingGate`), which runs after the
  order on wherever the order left the task.
- With an order set (this one, or a project's own), the pacing gate moves a task only to an
  account in it, first to last, and never past it: with no room in the order it lowers the effort
  or holds the task. With no order anywhere it may move a task to any account of the same provider.
  An order that names no account of the task's provider (only Claude accounts, a Codex task) is no
  order for that task: the gate moves it as with none. An id the server does not have (an account
  removed from the provider list but left in the order) still counts as the order's, so it never
  moves a task past the order: with a Claude-only order with one removed Claude id, a Codex task
  ahead of its usage pace is held or lowered too (one on pace runs as asked). The hold or
  lower-effort reply names such ids.
- An instance the agent named itself is never moved.
- Settings that cannot be read move nothing, also when a candidate's check for the project's own
  switches is the read that fails: the task (or launch) starts as asked, and the pacing gate lets
  it through.
- A project may have its own order, which replaces this one for its tasks
  ([`projectOverride.accountOrder`](projectOverride.accountOrder.md)).
- A thread whose run stopped at its account's usage limit, with upstream's resume armed
  (`autoResumeLimitedThreads`, or the "Resume at reset" switch on the thread's banner) and not
  snoozed past now, resumes now on the first account in the order (the project's own, else this
  one) with room that lists its model, instead of waiting for the reset: "Continue where you left
  off." with one line naming the account it left, when that resets, and the account it moved to
  (`apps/server/src/fork/limitResumeAccount.ts`, checked once a minute). Upstream's provider switch
  carries the thread over, and its resume at the reset no longer applies (the thread's latest run
  is the new one). The move counts for "once per reset window" as a handoff's does, so a thread
  moved in this window waits for its reset instead. It takes an agent slot like upstream's resume;
  refused, it asks again next minute. A handoff thread is the handoff's
  ([handoff.md](../handoff.md#on-the-account-order)). Upstream's resume at the reset runs as before
  for a thread pinned or paused to its account
  ([`server.accountThreadRules`](server.accountThreadRules.md)), a delegated thread (only upstream's
  resume keeps its result going to the parent's task), a run that owes a structured result, and
  with no order, no account with room, a failed send, or a message the person sent since the stop.
  The account that counts as spent is the one the stopped run ran on.
- `delegate_task` on this server, the usage-limit resume and the thread handoff
  ([handoff.md](../handoff.md#on-the-account-order)) read an order.
- An agent's `t3_thread_launch` (from a thread on this server) that names no model follows the
  same order: on a spent account the thread starts on the first account in the order with room
  that lists the same model, takes the same options unchanged, is not turned off for the project
  and offers the runtime mode the thread starts at. The reply's `modelSelection` shows the account
  it got; the move, or why none was possible, goes to the server log. A launch that names its
  model, a retry of an accepted launch, the owner's own launches and those a linked machine sends
  keep their account. Under `modelPolicy` `enforce` a launch that names no model is refused before
  the order is read, so the order moves only launches under a policy that is off or `advise` (the
  moved launch keeps its driver, model and options, so the policy is not asked again). A model only
  the folder's own provider config adds is not looked for on another account: such a launch stays.
- `create_threads` follows the same order for each thread it creates, on that thread's own
  runtime mode. Its reply has no place for a note, so the move (or why none was possible) goes to
  the server log. The call names no folder, so a model only the folder's own provider config adds
  is not looked for there, and such a thread stays where it is. A retry of an accepted creation
  keeps the account it was created on.
- A new thread draft in the app (web and phone) whose default model is on a spent account starts on
  the first account in the order (the project's own, else this one) with room that lists the same
  model, is signed in, available and not turned off for the project; the composer's fallback banner
  names the account it left and when that resets ("Use default" goes back to it). The app reads
  the usage it already holds: a reading older than 30 minutes, or none, is not room, and the whole
  `usagePacing` reserve counts (the app has no pacer to release it near the reset). A model the
  person picked is never moved; with no account in the order able to take it, upstream's single
  `fallbackModelSelection` runs as before (`packages/shared/src/fork/accountOrderSelection.ts`).
- Remote handoffs read no account order yet, neither a project's nor the
  server's.

Set: **Settings → Fork**, section Plan usage pacing, "Account order", or in `settings.json`:
`"accountOrder": ["claude_main", "claude_second"]`. A bad entry or a repeat is dropped on read (no
work moves to it), a value that is not a list reads as empty; a save with either is refused.
