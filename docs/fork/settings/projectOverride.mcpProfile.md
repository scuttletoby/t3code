# `projectOverride.mcpProfile`

Default: not set, which leaves the machine as upstream's. Decided in [#145](https://github.com/scuttletoby/t3code/issues/145).

A project's own default profile for its top-level threads. Not set (absent or `""`): the server's
`mcpProfile`. A project save that leaves this key out (an older client) keeps the stored value
(a blank one, from a hand edit, is dropped instead); only `""` clears it (the server then stores nothing, so the project inherits again). Upstream's
"reset to inherited" helper clears by leaving the key out, so it does not clear these two keys; a
screen resets them with the fork's `clearProjectSettingsOverridesWithForkKeys`
(`@t3tools/shared/forkSettingsPatch`), which sends `""`. The same holds for `mcpSubagentProfile`.
