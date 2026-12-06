# `server.accountThreadRules`

Default: `{}`, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

The person's rule per thread for the account order, by thread id. A thread without an entry follows
the order (`follow`). `pin` keeps the thread on its own account: the order never moves it, so its
handoff's new session runs where it would with no order, and nothing hands off early because its
account is spent (the handoff message says so in its `Account order:` line). `pause` moves nothing
either; holding the thread's next tool call until its account has room comes with the clean pause
([#881](https://github.com/scuttletoby/t3code/issues/881)), and until then `pause` keeps the thread
on its account as `pin` does. The rule is about the order only: a handoff's own `modelSelection`
still names the new session's account.

The rule is read by the moves that take an existing thread off its account: the thread handoff
([handoff.md](../handoff.md#on-the-account-order)) and the usage-limit resume on the next account
([`server.accountOrder`](server.accountOrder.md)), which leaves a pinned or paused thread to upstream's
resume at the reset. New work (`delegate_task` children and the threads
an agent creates) starts on a new thread, so a parent's rule does not reach it.

Set in `settings.json`: `"accountThreadRules": { "<thread id>": "pin" }`; `null` in a save removes
a thread's rule. A save that sets a rule also drops the rules of deleted threads (archived ones keep
theirs). At most 500 rules are kept: a save that would add more is refused until old rules are
removed. On read, a `null` entry is dropped and any other value that is not a rule reads as
`pin` with a warning, so a typo never moves its thread; a save with such a value is refused. A
managed policy can lock it only as a whole value, not one thread's rule.

Set: **Settings → Fork**, section Plan usage pacing, "Per-thread account rules" (one server at a
time). It lists the pinned and paused threads by title (a thread this server no longer lists shows
as "Unknown thread" with its id, and can still be removed). **Add thread** offers the server's
threads that have no rule, newest first, without sub-agents, side chats, workflow steps or
archived threads; pick **Pin to its account** or **Pause instead of moving** and **Save rule**.
**Remove** gives the thread back to the order. Each save writes that one thread's entry, so two
people saving rules for different threads keep both. A pick from the thread's own menu is a later
part.
