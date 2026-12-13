# `server.limitReportOnce`

Default: `false`, which leaves the machine as upstream's. Decided in [#881](https://github.com/scuttletoby/t3code/issues/881).

A delegated task that stops on a usage limit wakes its parent once per account and reset window,
not once per task. Without it, every task of a parent that runs out on the same account wakes the
parent with the same "out of usage" news.

- The first task of a parent that stops on a usage limit of an account wakes the parent as upstream
  does. The parent's record for that account is kept until the account's reset time (with no
  usable reset time: for 60 minutes after the stop).
- A later task of the same parent that stops on the same account before then, while another task
  of that parent still runs, is marked delivered and does not wake the parent (the running task's
  end will). With no other task of the parent still running it wakes the parent as upstream does,
  so a parent that waits for its tasks is never left waiting. Its result is still there: `task_status` and a blocking `wait`
  list it as before. A blocking `wait` that is still waiting gets it as upstream gives it.
- The account is the login, not the instance: two instances signed in to one account share one
  report. An instance whose login is not known counts as its own account.
- A later reset time (say the weekly window ran out after the 5-hour one), another account, another
  parent, or an ended window wakes the parent again. A task that stops for any other reason is
  delivered as upstream delivers it.
- The records are kept in `limit-reports.json` in the server's state folder. A record counts only
  once the reported task's delivery is stored, so a delivery that failed or a restart before it
  never keeps the next stop quiet. A broken file is replaced. A file that cannot be read, a newer
  version's file (kept as it is), or a write that fails reports the stop as upstream would.

Switch on in `settings.json`: `"limitReportOnce": true` (read at each stop, no restart).
