# `server.accountThreadRules`

Default: `{}`, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

The person's rule per thread for the account order, by thread id. A thread without an entry follows
the order (`follow`). `pin` keeps the thread on its own account: the order never moves it, so its
handoff's new session runs where it would with no order, and nothing hands off early because its
account is spent (the handoff message says so in its `Account order:` line). `pause` moves nothing
either: on a Claude handoff thread the clean pause holds its next tool call while its account is at
its limit, and starts the thread again on that account once it has room
([handoff.md](../handoff.md#on-the-account-order)); elsewhere it keeps the thread on its account as
`pin` does. The rule is about the order only: a handoff's own `modelSelection`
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
people saving rules for different threads keep both.

Or from the thread itself: its menu (in the sidebar, or on the thread's title) has **Account rule**
with **Follow the order**, **Pin to its account** and **Pause instead of moving**, the thread's rule
checked. A pick saves that one thread's entry as the Settings list does (**Follow the order** removes
it). The entry shows for the threads the list offers, and for an archived thread only while it has
a rule. When the server already keeps 500 rules, Pin and Pause are greyed out for a thread without
one.
