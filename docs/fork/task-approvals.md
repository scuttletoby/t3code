# Task approvals: what an orchestrator may answer

An orchestrator may decline or cancel an approval that its own delegated task waits on
(`t3_pending_request`, `respond` with a `decision`). The rules are in
`apps/server/src/fork/childPromptAnswer.ts`; the tool is `apps/server/src/fork/pendingRequestDecision.ts`.
Every rule fails closed: when something cannot be read or proven, the owner answers.

## Who may answer

- Only the thread that delegated the task, only while the task is open (no result, not ended,
  cancelled or let go).
- Only in a run the delegation itself started:
  - Here: a run marked with the task whose first message came from the parent thread's agent. Upstream
    also marks with a new task of the parent a run that the owner, another agent or a server wake
    started after the task's result; that run is not the task's.
  - On a linked machine: the thread's first run (the launch's own message), or a run started by a
    message the link sent for that same thread. A run started by a client with no thread (a local
    MCP credential, a link call that names no sender) is not the task's.
  - A server's restart or usage-limit continuation counts as the run it continues. A wake started by
    the server, or a manual "continue" by the owner, is not the task's.
- Accept is the owner's for now: no adapter yet says that only the task's mode asked and that an
  accept ends with this one request. `list` shows an agent only `decline` and `cancel`.

## Known limits (by design)

- **The owner's own Claude ask rule.** Claude's SDK does not tell the host when a plain ask rule
  (outside bypass mode) raised a prompt, so such an approval looks like any other. An orchestrator can
  decline it. A decline grants nothing, so nothing runs that the owner did not allow; but the owner
  never sees that prompt. A rule the SDK does report (`matchedAskRule`), a provider check, and every
  ask of a bypass-mode child stay the owner's, for decline too.
- **A decline that hit a passing error stays refused.** Each answer has one fixed command id per
  caller, request and answer, so a retry over a lost reply applies once. The Orchestrator keeps a
  rejection's receipt under that id, so the same answer after a passing error (for example "provider
  session not found") gets the same rejection, and the tool says it is final. Giving a retry a new id
  would also let a lost reply's retry apply twice, so it stays this way: the orchestrator may still
  give the other decision once (`cancel` after `decline`), and otherwise the owner answers.

## The state question

The rules read only the records at the time of the call; they keep no state of their own. A call
that runs again sends the same command id; one that stops half-way has sent nothing or one command;
an old task with no run marked owns only its original run; empty records refuse.
