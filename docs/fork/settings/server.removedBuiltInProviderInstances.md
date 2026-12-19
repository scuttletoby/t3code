# `server.removedBuiltInProviderInstances`

Default: `[]`, which leaves the machine as upstream's. Decided in [#2264](https://github.com/scuttletoby/t3code/issues/2264).

Built-in default provider instances (`codex`, `claudeAgent`, ... : each driver's instance named after
the driver) that are removed, not only turned off. Upstream adds each of them back on every start when
the settings do not name it, so a default turned off still shows in the provider settings, the
pickers, `orchestrator_capabilities` and the usage views. A listed id is gone from all of them
(`forkRemovedProviderInstances.ts` in contracts):

- it is not added back on start, and reads as off, also where a project override turns it on, so
  nothing starts it;
- its stored entry under `providerInstances` is dropped when the file loads and on the next save, and
  a save that adds it back by that id is refused while it is listed;
- text generation that pointed at it falls back to the next enabled instance, as for a disabled one.

Threads and projects that still name a removed instance keep their history and show the provider as
unavailable, as for a deleted custom instance; pick another instance to go on.

Taking the id off the list brings the default back fresh, as upstream has it: its old stored
settings are not kept. Instances the person added themselves (`codex_2`, ...) are not built-in
defaults; delete those in the provider settings as before.

Saving the list needs the same provider scope as saving `providerInstances`. In the file, an entry
that is not an instance id, or a repeat, is ignored with a warning and a value that is not a list
reads as `[]`; a save with such a value is refused.
