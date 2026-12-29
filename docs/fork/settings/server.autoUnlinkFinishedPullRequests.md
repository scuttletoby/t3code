# `server.autoUnlinkFinishedPullRequests`

Default: `true`, which differs from upstream's. Decided in [#3168](https://github.com/scuttletoby/t3code/issues/3168).

T3 removes links to merged and closed pull requests by default. Change **Remove finished PRs
from threads** under **Settings → Fork → Interface** to keep future links as history. This
setting applies to the whole server. Turning it off leaves previously removed links hidden.

An open PR, a PR without a known state, and an active watch stay visible. A final watch
notification can wait behind other work. T3 leaves its link visible until the notification
starts its turn. The original link and its last known state still count for automatic
settlement. Nothing changes on the Git host.

After the server is ready, it checks old links in batches of 32 threads, including settled
and archived threads. A restart picks up any that still need cleanup. It skips work already
done and leaves the original events intact.

Handoffs summarize finished links even when removal is off.
