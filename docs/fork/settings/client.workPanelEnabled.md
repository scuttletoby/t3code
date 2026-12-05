# `client.workPanelEnabled`

Default: `false`, which leaves the machine as upstream's. Decided in [#1136](https://github.com/scuttletoby/t3code/issues/1136).

Turns on the work panel on this device
([#1136](https://github.com/scuttletoby/t3code/issues/1136)): in a thread's side panel, right
after its sub-agents, a CI part. It has one queue line per repository (workflow runs queued and
running, and the oldest queued run's age and link; a re-run is dated by its own start), then each
pull request linked to the thread or a thread under it: queued, running, failed and passed runs on
its head (its watched commit, else the runs GitHub ties to it or its branch in its own repository),
the oldest queued wait and a link to the run. These numbers come from one shared read per server
(`fork.workPanel`, `apps/server/src/fork/workPanel`), kept only in memory. The server asks GitHub
(with its `gh` login) at most once a minute in all, for every viewer and every repository, counted
from each call's start; a viewer who leaves mid-call does not free the minute. The minute goes to
the read that has waited longest among every repository any viewer asked for in the last five
minutes, so two panels on different repositories share it. A call that takes over 45 seconds counts
as no answer. Each repository is read three ways in turn: its latest 100 runs, and every queued and
every running run, which also finds a re-run of an older run (GitHub's `queued` list leaves out a
re-run that is `waiting` for an approval, `requested` or `pending`; outside the latest page, those
are missed). So one panel's three repositories (those of the thread and its
sub-agents with the most pull requests) are each read fully every nine minutes; with more
repositories in view at once, a line goes unknown for part of each cycle. It waits for the budget's
reset when less than a fifth of the rate limit is left or GitHub refuses a read for it, and 2, 4, 8
and then 15 minutes when GitHub does not answer. Counts older than 10 minutes are not shown. A pull
request the read has no runs for falls back to what the pull request watch saw (failed and passed
checks, and whether checks are pending), then to its last sync. A part with no answer says unknown
and why, never 0: also a machine that answered before and then fails, or whose last answer arrived
more than three minutes ago; the ages count on from when the answer arrived. Only github.com
repositories are read.

**Fleet activity** ([#1533](https://github.com/scuttletoby/t3code/issues/1533)). In the side panel
of a project orchestrator or a sub-orchestrator ([`server.threadRoles`](server.threadRoles.md)), a
Fleet activity part takes the place of the lineage list (side chats stay; it follows the "lineage"
item of the side panel's menu). One line of counts first: sub-orchestrators, threads running and
items queued. Then each sub-orchestrator (opens with one click) and how many run under it, then
one row per online machine that opens to its running threads, grouped by the orchestrator or
sub-orchestrator they work under (the nearest one up a thread's parents or the thread that
delegated it, on any machine), and the slot filler's items queued for them that have not started,
each with the filler's own line for why it waits. An offline machine is named once. The queue is
read with the capacity read (`fork.workPanel` without a thread): the server reads the slot filler's
config (`$SLOT_FILLER_CONFIG`, else `~/.config/slot-filler/config.json`), its `queueDir` and
`backlogDir` items and `stateDir/notes.json` (fork-kit/slot-filler); a machine without that config
sends no queue. It only reads. A linked item file is read as what it points to, as the filler
does. Each read takes at most 500 item files per folder (by name), skips an item file over 64 KB and
a `notes.json` over 1 MB; the machine's row then says what was left out, as it does for items past
the list's 100. A sub-orchestrator's panel shows only what works under it.
An orchestrator's panel also shows its project's gardener thread ([#1548](https://github.com/scuttletoby/t3code/issues/1548))
as its own row: the thread (one click opens it), the gardener project's name, its last run's result
(ok, the number of findings, or failed with why) and age, and a link to the report issue once that
run's report is written. The
capacity read sends each gardener project of that machine (the machine file's `gardener` section and
each project's `state.json`, fork-kit/gardener); the row takes the project whose `thread` key names
the gardener thread. Failed: the state file cannot be read or does not say whether the report
issue was written, the report issue was not written yet (a failed write with tries left) or not at
all (the gardener gave up after its tries), or no run for over two days. While the run writes its
report issue the row shows the run's result without a link. It only reads; the gardener runs as before.

Above the CI part, the capacity bar: one bar for the fleet's agent sessions in use of those allowed
(each machine's slot gate, as placement reads it on `t3_environment_read`), split per machine on
hover or under **Per machine**, and the memory free of the total (the host sampler). Every machine
the device knows is asked with the same `fork.workPanel` read, without a thread (the thread's CI is
a separate read, so neither waits on the other). A machine that is not connected, does not answer
(also after an earlier answer), answers more than three minutes late, or runs a version without the
capacity read is grey and unknown, with why. Agents above a lowered limit read against the gate's
own limit. **Per machine** also gives the host kit's line (#882 D8, see `server.agentSlots`): not
installed, never run (a path others could change, with why), installed but not asked (agent slots
not in `"enforce"`), or asked, with its last answer since the server started (free, busy with the
kit's reason, or no answer with why), aged by the server's clock. A machine that looks for no kit
(not Linux), or an older server, has no line. Finding the kit runs nothing. CI runners: busy is the running runs of this thread's repositories (the queue lines),
and free is always unknown, since GitHub does not report the hosted runners' cap and the fleet
starts a runner per job (#13). Under it, each provider account (by its label, no e-mail): session
and weekly room left (the tightest window of each), from the provider status T3 already reads. A
window it does not report, a window whose reset has passed since it was read, and limits read more
than 30 minutes ago are unknown. Off (the default): upstream's side panel. A client settings
file without it reads as off.
