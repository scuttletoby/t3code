# Notice digest (shadow)

Fork only. Each notice T3 sends into a thread (a pull request watch, a delegated child's end, a
recovery note after a restart) can start a turn of its own, and each turn reads the whole context
again. A digest would hold routine notices and deliver them together, in one wake per decision.

For now the server only **counts** what a digest would do, beside what T3 does today. It holds and
delivers nothing, and there is no setting. Switching delivery to the digest is a later change, made
only after these counts show it saves wakes without delaying decisions.

## Which notices wait

| Lane      | Reason      | Notice                                                                                 |
| --------- | ----------- | -------------------------------------------------------------------------------------- |
| immediate | `input`     | A delegated child asks a question or a prompt (`delegated_task` notice).               |
| immediate | `blocker`   | An outcome of `failed`, `cancelled` or `unknown`, or a remote child's machine is lost. |
| immediate | `dependant` | The receiver's last open delegated child ended, or a pull request watch ended.         |
| immediate | `own-work`  | The thread's own background work, or a run that resumes its own turn after a restart.  |
| routine   | `watch`     | A pull request watch update.                                                           |
| routine   | `child`     | A delegated child ended while others of the same receiver still run.                   |
| routine   | `recovery`  | A system note (T3 restarted, background work stopped).                                 |

A person's message is never a notice. A wait's own wake (`wait_for`) is not counted either: the
thread asked for it.

## How a digest closes

Routine notices wait per receiver: the project's orchestrator role when the receiving thread holds
it (`threadRoles`), else the thread. In a receiver they are grouped by project, task (a pull
request, a delegated task, a thread) and revision (head commit, completion generation). A notice of
the same task and revision replaces the held one (`collapsed`); one of a newer revision drops the
older one (`superseded`).

A digest is delivered:

- with any wake that comes anyway: a person's message, an immediate notice, any run that is not a
  routine notice's own (`rodeAlong`);
- else 10 minutes after it opened, as one wake of its own (`flushes`).

Because the role is the receiver, a digest that is open when the orchestrator role passes to another
thread goes to the new thread, and keeps its age.

## The file

`<stateDir>/notice-digest-shadow.json` (the state folder is `~/.t3/userdata` unless `T3CODE_HOME` or
`--base-dir` moves it), written after each change. A missing file starts the counts; one that cannot
be read, or from another version, starts them again from `since` and logs a warning. Notices and runs
already seen are kept for seven days, so a replayed event after a restart counts once (`repeats`).
Open delegated children are read again from the live tasks at start, since a child can end or start
while the server is down; a completion also closes its own tasks. A failed write is tried again.

`compare` is the summary: `today` is the turns T3 started for notices, `digest` the turns the digest
would start (immediate ones plus `flushes`), `saved` the difference, and `oldestPendingAt` the opening
time of the oldest digest still open. `totals` has the rest: notices by lane and by reason,
`delivered`, and `addedDelayMs` and `maxAddedDelayMs`, the delay the digest would add to routine
notices.
