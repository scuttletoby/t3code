# `projectOverride.handoff`

Default: not set, which leaves the machine as upstream's. Decided in [#215](https://github.com/scuttletoby/t3code/issues/215).

A project's own handoff settings. It replaces the server's `handoff` for that project as a whole.
Not set: the project uses the server's. A project value that is not valid reads as off for that
project, and the next save of the project writes it back as a full `off` value; it never falls back
to the server's value. A thread's own mode in the project's or the server's `threads` wins over
either `mode`, the project's entry first. A project save that leaves this key out (an
older client) keeps the stored value; only `null` clears it (also when written by hand, as for
`playtest`, including the change for old files).
