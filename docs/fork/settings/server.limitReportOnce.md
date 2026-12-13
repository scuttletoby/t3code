# `server.limitReportOnce`

Default: `false`, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

A delegated task that stops on a usage limit tells its parent about the account once per reset
window, not once per task. Without it, every task of a parent that runs out on the same account
repeats the same "out of usage" message to the parent.

- Every stop still wakes the parent as upstream does; only the task's result text changes, in its
  wake and in `task_status`. Nothing is marked delivered without a wake.
- The first task of a parent that stops on a usage limit of an account gets one more line after
  the account's message: the account is out of usage until its reset time, and later stops say so
  in one line. The parent's record for that account is kept until the reset time (with no usable
  reset time: for 60 minutes after the stop).
- A later task of the same parent that stops on the same account before then gets one line in
  place of the account's message: the account, the reset time and the task that reported it. Any
  message the task wrote before it stopped is kept below that line.
- The account is the login, not the instance: two instances signed in to one account share one
  report. An instance whose login is not known counts as its own account.
- A later reset time (say the weekly window ran out after the 5-hour one), another account, another
  parent, or an ended window reports again. A task that stops for any other reason keeps upstream's
  result.
- A result that already has the line (planned again after a restart, or a held wake) is not changed
  again. The reported task planned again gets the same report.
- The records are kept in `limit-reports.json` in the server's state folder. A broken file is
  replaced. A file that cannot be read or a newer version's file (kept as it is) leaves the result
  as upstream's and logs `limit-report.file-unreadable`; a write that fails leaves it as upstream's
  and logs `limit-report.result-as-upstream`. While such a file stays, the setting works as off:
  remove the file (or let the newer server it belongs to handle it) to use it again.
- Tasks an older build of this setting marked delivered without a wake stay as they are; their
  results are still listed by `task_status`.

Switch on in `settings.json`: `"limitReportOnce": true` (read at each stop, no restart).
