# `server.placementNeeds`

Default: `[]`, which leaves the machine as upstream's. Decided in [#134](https://github.com/scuttletoby/t3code/issues/134).

Labels a machine must have to take a project's work, for each project without its own
(`projectOverride.placementNeeds`). Same label rules as `placement.labels`. Default `[]`: no needs.
A value that is not valid fails closed: that work goes to no machine ("this project's
placementNeeds setting is not valid: …; fix it in Settings"), never to any machine as `[]` would.
The reason is kept beside it and logged, and the person's text is written back unchanged by saves
of other settings until this key is saved, which replaces it. A managed policy can lock it as a
whole list; the lock also holds each project's own needs.
