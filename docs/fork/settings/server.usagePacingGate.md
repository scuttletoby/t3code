# `server.usagePacingGate`

Default: `"off"`, which leaves the machine as upstream's. Decided in [#73](https://github.com/scuttletoby/t3code/issues/73).

What happens when an agent starts a task with `delegate_task`. `"off"`: nothing, as upstream.
`"advise"`: the task starts as asked and the reply carries a note about the pace. `"enforce"`: a task
on an account that is ahead of its pace moves to another account of the same provider, runs at a
lower effort (`usagePacingLowerEffort`), or is refused for now and the agent asks again later.
With an account order set ([`accountOrder`](server.accountOrder.md), or the project's own), it moves
only to an account in that order, the first one with room; with none, to the one with most room.
An order that names only other providers' accounts (Claude accounts, a Codex task) counts as no
order for that task. An agent that named its instance hears only of accounts in the order with room
(the reply says so), though it may still name one outside it.

A `delegate_task` child that a linked machine sends here runs on this machine's accounts, so this
machine's own setting decides it, before its agent slot, as for a task started here: the
`usagePacingLowerEffort` step applies here, once, and the child starts at the lowered effort (an
effort this machine's `modelPolicy` does not allow keeps the checked one). It never moves to another account: the reply does not offer one, as this machine cannot tell whether
the project there allows it. A refusal has the code `usage_pacing_hold`, which the sending machine
gets back as it is; the owner's own launches from a linked machine are not paced.

Lens reviewers of an open pull request and queue items for a labelled issue can be let through while
ahead of pace: [`usagePacingExempt`](server.usagePacingExempt.md).

Switch on: **Settings → Fork**, section Plan usage pacing, "Pace agents by plan usage", or in `settings.json`:
`"usagePacingGate": "advise"` (try `advise` before `enforce`).
