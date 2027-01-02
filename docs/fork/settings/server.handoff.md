# `server.handoff`

Default: `{"mode":"handoff","roles":"handoff","source":"none"}`, which differs from upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

Handoff instead of compaction: when a long thread gets big, or sits idle while its prompt cache is
about to run out, T3 starts a fresh session in the same thread with a written handoff, so the
thread's children, watched pull requests and waits keep working. How and when:
[handoff.md](../handoff.md).

Only the person can change it; agents cannot. `mode` is `off` (a fresh
session only [just before the context is full](../handoff.md#just-before-the-context-is-full); until then
upstream's compaction settings apply), `handoff` (the default, where idle compaction skips the thread so
only the handoff acts on it), or `compact` (never a fresh session, so one thread can opt
out). `threads` maps a thread id to a mode and wins over `mode` (at most
500). `roles` (`handoff` on fresh installs; omitted on a saved profile falls back to `mode`) is the
mode of a thread that holds a role in
[`server.threadRoles`](server.threadRoles.md): the assistant, its own project's orchestrator, or a
sub-orchestrator or gardener under that orchestrator. It wins over `mode`; a thread's own entry in
`threads` wins over it. `source` says who writes the handoff:
`none` (the default, using T3 state and the recent conversation), `agent` (the old
session spends one extra model turn, possibly while idle, using the built-in prompt or `instructions`) or `command` (a program given as
`command`, run without a shell in the project folder; it must only read and be safe to run twice;
its output is the handoff). Saved profiles without `source` still read as `none`, so existing
configurations start no write turns until `agent` is chosen. Upgrades keep the previous writer and mode, including when a previous save omitted them. To change it, go to **Settings → Fork → Advanced → Who writes
the handoff note**. Choose **Agent (paid turn)** to enable it or **No one** to stop.
The Assistant always skips the paid turn.
`sizeTokens` (150,000) is the size backstop, `idleTokens` (75,000; `0` never) the
smallest idle thread handed off before its cache expires, and `modelSelection` the new session's
model (not set: the thread's current one). `refuseMarginTokens` (not set: 12,000; `0` never) is how
far under Claude's auto-compact point a turn past `sizeTokens` has its tool calls refused, so it ends
and hands off (file-writing tools and small reads still run, on any path:
[past the hard line](../handoff.md#past-the-hard-line)); a T3 from before this field reads a `handoff` that holds it as off. A save with a bad value, a field T3 does not know (a
typo), or `source: command` without a command, is refused; a hand-edited value that is not valid reads as off (with a warning in the
server log), never as `handoff`. The server also refuses a save that sets a new `command` (here or
in a project's `handoff`) whose program is not a full path to a file on the server, or lies inside a
git checkout an agent could edit; the script it hands a known interpreter, a module by name, a
program `env` finds on the `PATH`, and runners such as `make` or `npm` are refused too. It guards
against mistakes, not attacks: [handoff.md](../handoff.md) lists what it does not catch. A command
already stored is not checked again. The command gets a short list of the server's environment.

In the app: **Settings → Fork**, section Fresh session instead of compaction: the mode, the role threads' mode, each thread's own mode (added by thread
id, shown with its title where this client knows the thread), and under Advanced the sizes, who
writes the handoff (with its command) and the instructions. `modelSelection` has no row yet; a save
there keeps it as stored.

```json
{ "handoff": { "mode": "handoff", "threads": { "<thread id>": "compact" } } }
```
