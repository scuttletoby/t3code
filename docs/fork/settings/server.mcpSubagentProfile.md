# `server.mcpSubagentProfile`

Default: `"inherit"`, which leaves the machine as upstream's. Decided in [#145](https://github.com/scuttletoby/t3code/issues/145).

The profile a delegated child gets when nobody picked one for it. `inherit` (the default) gives it
its parent's profile. A child never gets more than its parent, also a task delegated from another
machine (see `server.mcpProfiles`).

## A narrower profile picked by the starter (`delegate_task` `narrowMcpProfile`)

A thread that delegates may name a profile for its sub-agent (`narrowMcpProfile` on `delegate_task`,
[#875](https://github.com/scuttletoby/t3code/issues/875) PR 6, owner decision
[#102](https://github.com/scuttletoby/t3code/issues/102)) to give it fewer tools, never more. It is
checked last before the child is made: a name with no profile (or one this version cannot read) is
refused `invalid_request`, and a profile that keeps anything the sub-agent would not get without it
(this setting, cut to the parent's) is refused `capability_denied`, naming what it keeps. Nothing
starts on a refusal. A pick that passes is recorded for the child's thread in
`starter-mcp-profiles.json` in the server's state folder last before the child is made (after the
agent slot gate, so a `slots_full` refusal writes nothing), and a call that stops before its child
is made removes it again. Every read of the child's profile (its turns, its T3 tools, its own
sub-agents and its tasks on other machines) cuts the pick to what the child would get without it,
so a later change in Settings can never make it wider. The person's pick for the child
(`mcpThreadProfiles`) still wins over it. Calls with the same `clientRequestId` agree on one pick:
while one is starting the child, another that names a different pick (or none, against a pick) is
refused; once the child is made, a retry keeps the first pick, and one that names a different pick
is refused. A retry that names none drops a pick a stopped server left for a child it never made.
A child counts as made when the thread store has it or its command has a receipt; when neither
can be read, the call is refused and the record left as it is (a record only narrows). A task sent
to another machine carries the pick, checked within the parent's profile, instead of the parent's.
Per `clientRequestId` the first pick sent there stands, recorded once every check there passed: a
retry (or a call at the same time) that names another is refused, and one that names none sends the
first again.

A pick whose profile is later deleted or broken refuses the child's turn; it never falls back to the
wider default. While the file cannot be read (or a server has no state folder to read it from),
every `delegate_task` child (and its own sub-agents) is refused its turn, and a new pick is refused; deleting the file gives each sub-agent the profile
it would get without its starter's pick (never more than its parent's). Records stay after their
thread is gone (a few dozen bytes each). A server downgraded to a version from before this ignores
the file, so a running child with a pick gets the profile it would get without it, which is still
never more than its parent's. The thread menu in the app shows a child's profile without the pick
for now.
