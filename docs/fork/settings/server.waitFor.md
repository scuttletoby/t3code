# `server.waitFor`

Default: `{"enabled":false}`, which leaves the machine as upstream's. Decided in [#3231](https://github.com/scuttletoby/t3code/issues/3231).

Waits: an agent calls `wait_for` to wait for a pull request (checks done or merged), a file (there or
gone), a system unit, a named check command (`waitChecks`) or a free agent slot, and its thread is
woken with the result. `wait_list` and `wait_cancel` list and end them. While off, waits are neither
judged nor delivered; listing and cancelling still work. Other fields set deadlines, limits per
thread and how often each kind is checked.

A unit wait on a unit systemd does not know when it is asked is refused (`invalid`): the unit has
not started yet, or it ended and systemd forgot it, and counting it as ended would wake the thread at
once every time (a parent asking before its child started the unit). `unit.missing: "ended"` asks
for the old answer: it counts as ended at once. A wait stored while systemd knew the unit (and one
stored before this rule) ends when systemd forgets it, as a transient unit's end. When every unit
check is busy for the few seconds a registration waits, systemd cannot be asked, so the wait is
refused (`too_many`, try again) and nothing is stored, rather than stored unjudged and ended by its
first sweep. `missing` is part of the wait's key only when it is `"ended"` (older waits keep their
key), so the same unit asked with and without it makes two separate waits.

The same switch turns on the delegated result reminder: when a `delegate_task` child ends and its
result has still not reached the idle parent a couple of minutes later (upstream's own wake did not
land), the parent gets one queued message naming those tasks. A result counts as unread while it is
owed, and also when it has no delivery state at all: an old row, or a `mode: "wait"` task whose
acknowledgement failed. Each task is reminded once, also across restarts and when another result
becomes owed later (the later message names only the new task); a message names at most ten tasks.
A message the thread refuses holds back only its own tasks (until the set changes); the other
messages of that check are still sent. Each refused message is logged once per server run, not on
each later check (also when another thread holds its id); after a restart a message still refused
is logged once more, so a refusal whose log line a stop cut off is still logged. A reminder sent
before per-task ids (one id for the whole set) is split into its tasks from its text, so after an
upgrade a task it named is not reminded again; only tasks past the first ten of such a message,
which it never named, may be reminded once more. Such a message whose text cannot be read is left
out alone: its tasks may be reminded once more, and the parent's other reminders still go. The check
at start and a check after an event never run at once for one parent. It never goes to a stopped or
archived thread, and never for results older than a day. A parent is busy, and waits for its own run
end, while a run of it goes or a question of it is open (an open question holds the reminder until
that run ends); background work it left running does not hold it. At start, every parent with a
result unread from the last day is checked once, also when upstream had reserved no wake for it.
Upstream's wake can land just before the reminder, so the message says the result _may_ not have
arrived.

The same switch turns on the supervisor (issue 1627). Every minute it judges the wait graph from the
server's records, and tells each event it sees on two ticks in a row once per level: first the thread
to wake (a task's parent, a wait's holder); when that thread's next turn ends and the event is still
there, or the thread is gone, stopped, dead or silent, the thread a person reads for it; then the
owner, as a step on "Waiting on you" and a line in `supervisor-alerts.json` that the heartbeat kit
(`fork-kit/heartbeat`) pushes through the machine's alert channel. An event is handled when it is gone
on a tick that read every source; its step then leaves the list, and marking the step done also ends
it. Each event is told once, also across restarts (`supervisor-ledger.json`); a send cut off by a stop
is sent again with the same ids, so it lands once. Its message about an undelivered report counts for
the reminder above, so the parent is not reminded of that task again. A message held for a free agent
slot waits, as the reminder's does. `wait_list` gives the number of events about the thread;
with `supervisor: true` it lists each one, the level it reached and the threads told.

The server makes a thread in a linked environment before it records the task here, so a server that
stops in between leaves a thread there that no task here follows. At start (a few minutes after,
and again every ten minutes while an environment does not answer fully or a parent cannot be read,
six scans at most), each linked environment's threads made before the start (with a minute's
tolerance for a clock that runs ahead) and changed in the last day are read. A parent that one
names as its `delegatedFrom` but no task of it follows gets a queued message naming them, with the
tools to read and stop them. Each such thread is named once: a machine that answers late, or a
later start, names only the ones not named yet. A busy parent (a question to a person included)
reads it after its current run. What is still unchecked after the last scan is logged by name and
scanned again at the next start. Off on a held start (`--hold-work`) and while Linked environments
is off. This scan stands in for an upstream gap: upstream's `delegate_task` also launches there
before it records here, and its fix (record before the launch) is not merged yet. When an upstream
sync brings that fix, slim the scan to threads lost before it, or drop it.

`task_list` (always there, read only) lists a thread's tasks with an unread result and how many of
its children run now per place, from their live status; a remote task whose stop there is still
owed is read there too. An environment that does not answer once is not asked again in the same
call. With `checkLinked`, it also lists such orphans, from each environment's newest 500 threads
(`next` names an environment with more, and one whose later page did not answer). Which slot view to trust: `task_list` for this
thread's own children (it reads each one's live status), `wait_list` for whether `delegate_task`
will be let through (it shows what the slot gate counts against `server.agentSlots`, every agent on
the machine or account).

Switch on: **Settings → Fork**, section Agent waits (shown while a server is connected), "Let agents wait for events", or in `settings.json`:
`"waitFor": { "enabled": true }`.
