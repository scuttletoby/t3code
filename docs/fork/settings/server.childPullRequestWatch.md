# `server.childPullRequestWatch`

Default: `false`, which leaves the machine as upstream's. Decided in [#851](https://github.com/scuttletoby/t3code/issues/851).

A pull request that a delegated child links is watched for its parent, with no `watch_pull_request`
call. A child cannot watch (upstream refuses a sub-agent's watch), so without this the parent has
to watch every pull request its children open, or it does not hear when CI ends or the PR merges.

- When: the child's link list changes and it holds a link the child made itself
  (`link_pull_request`, or a pull request it created). A person's link (`manual`) and stack links
  are not the child's. Links older than 10 minutes are left alone.
- How: the parent's watch is upstream's own `watch_pull_request` watch (`PullRequestWatchService`),
  with the same start read and wake-ups. A pull request that already merged or closed is not
  watched, as upstream does.
- The parent's own choice wins: a parent that already has the pull request on its list (watched,
  unwatched or dismissed) is left as it is.
- Once per child and pull request. A watch that fails (a host or store error) is tried again at the
  child's next list change. A parent that is itself a sub-agent cannot watch, so nothing is done.
- Only `delegate_task` children on this machine. A provider's own subagent shares its parent's
  turn. A child on a linked machine is not covered yet.
- The handled list lives in memory. After a restart only links of the last 10 minutes can be acted
  on again, and the parent's own list still wins.
- With this on or off, every watched pull request's head whose checks all ended (green, or red and
  which checks failed) goes into the head ledger, the loop check's history
  ([`server.armedSweep`](server.armedSweep.md)), so it exists with the sweep off. A head already
  there with the same result keeps its place.

Switch on in `settings.json`: `"childPullRequestWatch": true` (read at each list change, no
restart).
