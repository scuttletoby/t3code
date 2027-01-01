# `server.limitResumesPerAccount`

Default: `3`, which differs from upstream's. Decided in [#3169](https://github.com/scuttletoby/t3code/issues/3169).

At a usage reset, upstream resumes every thread that stopped on the limit at once. Each reloads a long
session, so together they can empty the new window in minutes and all stop again. With this setting a
stopped thread resumes by itself only while fewer than this many agents are live on its account:

- **What counts**: every thread with an active run on the account, whoever started it. A parent that
  only waits for another thread does not count. Two provider instances with the same login are one
  account.
- **Order**: threads that are not delegated first, then delegated children; within each, the one that
  stopped first. T3 keeps no priority per thread, so none is used.
- **The next one** goes at the recovery worker's next tick (5 s) after a live agent ends, if the
  account still has room. A thread that stops on the limit again waits for its new reset and holds
  no place.
- **A person goes first**: a typed message, and a resume a person switched on for one thread
  ("Resume now", "Resume at reset"), do not wait for a turn. They do count as live.
- The early resume on the next account in the [account order](server.accountOrder.md) follows the
  same rule on that account.

Automatic messages and scheduled runs that waited for the same reset take turns under the same limit
([`agentSlots`](server.agentSlots.md), #3118).

A waiting thread shows "Waiting for its turn on" and the account. Nothing about the wait is stored:
the thread stays failed and armed, and the order comes from its own records, so a restart finds both
again. An agent slot ([`agentSlots`](server.agentSlots.md)) is asked for only once its turn has come.

Switch off in `settings.json`: `"limitResumesPerAccount": 0` (all resume at once, as upstream).
