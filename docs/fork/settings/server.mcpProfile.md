# `server.mcpProfile`

Default: `"all"`, which leaves the machine as upstream's. Decided in [#145](https://github.com/scuttletoby/t3code/issues/145).

The profile a top-level thread gets when nobody picked one for it. `all` (the default) gives every
thread everything, as today. A name with no profile is refused when saved, and a thread that meets
one (for example after a hand edit) is refused instead of getting `all`.
