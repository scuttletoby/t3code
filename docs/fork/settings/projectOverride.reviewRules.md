# `projectOverride.reviewRules`

Default: not set, which leaves the machine as upstream's. Decided in [#291](https://github.com/scuttletoby/t3code/issues/291).

A project's own review rules. It replaces the server's `reviewRules` for that project as a whole:
`{"preset": "off"}` turns review rules off for one project on a machine where they are on, and a
project with `recommended` does not take the server's fields written out. Not set: the server's. A
project value that is not valid reads as off for that project, never as the server's, and is kept
as written. A project save takes that kept text back only unchanged: a save that sends other
unreadable text, or text for a project whose stored value reads well (a client that has not reloaded
since the value was fixed elsewhere), is refused. A project save that leaves this key out (an older
client) keeps the stored value; only `null` clears it, as for `playtest`. A lens named like a
built-in object key (`constructor`) is not valid.

`repo` (only here, never in the server's `reviewRules`) names the GitHub repository, as
`owner/name`, that `lens_start`, `lens_report` and `lens_arm` act on when the project's workspace has
no GitHub remote: for example a notes or orchestration folder whose code lives in another repository.
Set it in the settings file, for example `"projectSettingsOverrides": {"<project id>": {"reviewRules":
{"preset": "recommended", "repo": "owner/name"}}}`. A workspace's GitHub remote always wins (a
different `repo` is logged and not used), so a project with a remote acts as before. With `repo`
in use, the workspace is not read as a checkout of that repository. A value that is not `owner/name`
(empty, a URL, no owner, `..`) is refused on save and reads as off when hand-edited. A renamed or
unreachable repository fails each read as GitHub answers it; nothing is posted elsewhere. Without
`repo` and without a remote, the tools refuse and say how to set it. A server-wide `repo` is not used.
