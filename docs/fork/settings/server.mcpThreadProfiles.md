# `server.mcpThreadProfiles`

Default: `{}`, which leaves the machine as upstream's. Decided in [#145](https://github.com/scuttletoby/t3code/issues/145).

The person's pick of profile per thread, by thread id. A pick wins over every default. At most 500
picks are kept: a save that would add more is refused until old picks are removed. No pick is ever
dropped to make room.
