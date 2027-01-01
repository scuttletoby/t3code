# `server.proactiveDelegation`

Default: `true`, which differs from upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

In **Settings → Fork → Agents & capacity**, **Let agents delegate without asking** is on for new installs. It suggests delegating reviews and re-checks. Turning it off tells agents to do the task themselves,
then stop. They may use another agent when explicitly asked. This changes instructions for new
sessions, not tool permissions. An explicitly assigned orchestrator or Assistant still delegates.
