# `server.limitResumeChildMaxAge`

Default: `86400000`, which differs from upstream's. Decided in [#2542](https://github.com/scuttletoby/t3code/issues/2542).

At a usage reset, upstream sends "Continue where you left off." to every thread that stopped on the
limit, however long ago. A delegated child may have had its work done another way since. With this
setting (milliseconds, 24 hours by default), a delegated child whose last real work stopped longer
ago than this is not resumed by itself:

- Its parent gets one message: which task, when it stopped, what it was asked to do, and how to
  resume it (`t3_thread_send`) or cancel it (`task_cancel`). Nothing starts until the parent
  chooses. The child's own resume at the reset is then switched off, so a later reset, restart or
  tick does not ask again.
- The age counts from the last run that worked. An automatic resume that only met the limit again
  (no message, reasoning, command or edit) does not count as work.
- A parent that is archived, deleted or not on this machine (a task a linked machine delegated) is
  not asked: the child is not resumed and stays failed on its limit, where a person can resume it.
  A settled parent is asked like any other.
- Threads a person started, provider-native subagents, and a child whose resume a person switched
  on themselves resume as upstream.

Every resume, a person's threads too, also waits while its account's usage reading has a window at
100 % that resets later than now: the reset a stopped run names can be older than its account's
(the account ran out again on another thread). The thread stays failed on its limit and is resumed
once the reading shows room; this is logged once per resume (`usage-limit resume waits`). Without
it, a delegated child's resumed run waited unseen in "starting" until the account's later reset.

Switch off in `settings.json`: `"limitResumeChildMaxAge": 0` (every child resumes as upstream; the
usage check stays).
