# `projectOverride.accountOrder`

Default: not set, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

A project's own account order, for example `["claude_second", "claude_main"]`. It replaces the
server's `accountOrder` as a whole for the tasks delegated from that project's threads, not per
provider: a project order of only Claude accounts leaves that project's Codex tasks with no order
at all (the server's Codex order does not apply), so the gate may move them to any Codex account
with room. To keep the server's order for a provider, list its accounts in the project's too; `[]` says
that project's tasks never move by order, even when the server has one. With `usagePacingGate` on,
the pacing gate runs after it and moves a task only to an account in the project's order, first to
last, so a project's `[]` keeps its tasks where they are (they run at a lower effort or are held
instead). As with the server's order, one that names only other providers' accounts is no order
for a task of that provider; only an empty one keeps every task. A typo there is not "unset": a
value that is not a list, or a list of only bad entries, reads as `[]` (with a warning in the server
log), so with the gate on that
project's tasks are held or run at a lower effort, never moved; a well-formed id the server has no
account for is kept and moves nothing. An agent's `t3_thread_launch` reads it as `delegate_task`
does. `create_threads` reads it for its moves by order (the pacing gate does not run there). Remote
handoffs read no account order yet, neither the project's nor the server's. Not set: the server's. It
is read and saved as the server's is: a bad entry or a repeat is dropped on read, a value that is
not a list reads as empty (nothing moves by order there, never by the server's order), and a save with
either is refused. A project save that leaves this key out (an older client) keeps the stored
value; only `null` clears it, as for `playtest`.

Set: the project's screen in **Settings → Fork**, section Account order. Its reset gives the project
the server's order again.
