# merge-conveyor: the merge conveyor's fast lane, which merges every green ready pull request at once

`merge-fast.sh` is the fast lane of the merge conveyor: each run merges every green pull request labelled ready,
re-runs a red one once and merges it with the owner bypass when every failure is unrelated to the change. Its rules
are written at the top of [`merge-fast.sh`](merge-fast.sh). [`merge-hold-lib.sh`](merge-hold-lib.sh) is the hold
check it shares with the train; [`newest-checks.jq`](newest-checks.jq) reads the newest run of each check.

Tests: `bash fork-kit/merge-conveyor/tests/merge-fast.test.sh` and `tests/merge-hold.test.sh` (a fake `gh`; nothing
real is read, labelled or merged).
