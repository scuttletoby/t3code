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

The GitHub repository the lens tools act on is not part of this value: it is the project's own
[`reviewRulesRepo`](projectOverride.reviewRulesRepo.md), so naming it never replaces the server's
review rules. A `repo` field here is an unknown key: refused on save, and a hand-edited one reads as off.
