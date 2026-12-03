# `projectOverride.placementNeeds`

Default: not set, which leaves the machine as upstream's. Decided in [#134](https://github.com/scuttletoby/t3code/issues/134).

A project's own needs, for example `["gpu"]`. It replaces the server's `placementNeeds` for that
project as a whole; `[]` says the project needs nothing. Not set: the server's. A project value that
is not valid fails closed as the server's does: that project's work goes to no machine (never the
server's needs, never none), and its text is kept. A project save that leaves this key out (an older
client) keeps the stored value, and one that sends back the kept text unchanged keeps it too (other
text is refused); only `null` clears it, as for `playtest`.
