# `projectOverride.waitChecks`

Default: not set, which leaves the machine as upstream's. Decided in [#84](https://github.com/scuttletoby/t3code/issues/84).

A project's own list of wait checks. It replaces the server's list for that project as a whole (a
project lists every check it uses). Not set: the project uses the server's checks.

Set: **Settings → Fork**, choose the project at the top, then **Custom wait checks**.
