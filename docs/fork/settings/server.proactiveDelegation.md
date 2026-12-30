# `server.proactiveDelegation`

Default: `false`, which leaves the machine as upstream's. Decided in [#3231](https://github.com/scuttletoby/t3code/issues/3231).

In **Settings → Fork → Agents & capacity**, **Let agents delegate without asking** brings back
the recommendation to delegate reviews and re-checks. Off tells agents to do the task themselves,
then stop. They may use another agent when explicitly asked. This changes instructions for new
sessions, not tool permissions. An explicitly assigned orchestrator or Assistant still delegates.
