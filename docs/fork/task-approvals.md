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
  - On a linked machine: the thread's first run, only when the launch's own message started it
    (`t3_thread_launch` gives that message the thread's id), or a run started by a message the link
    sent for that same thread. A run started by a client with no thread (a local MCP credential, a
    link call that names no sender) or by a wait's wake is not the task's, even as the first run of
    a thread launched with no message.
  - Only the link session that launched a thread may name its delegating thread as the sender of a
    message to it (`apps/server/src/fork/linkedSenderOwner.ts`, in the one fork step of
    `ThreadManagementService.dispatch`). The sender header is the linked machine's own word, so
    without this a second linked machine could make its turn count as the delegation's. A send naming
    it from any other session (also the same machine's, if its link now has a new session) is
    refused.
  - A server restart continuation counts as the run it continues, here and there. A usage-limit
    continuation does on a linked machine; here, while the task is open, upstream never marks that
    run with the task (it links one only through a follow-up after the task's result), so it is
    refused before that rule.
  - Refused although upstream marks them with the task (fail-closed; do not "fix" them back):
    - a run the child queues for itself (upstream: "a run the thread queues for itself continues
      the task of the run that sent it"; its message's sender is the child, not the parent);
    - a wake that continues a follow-up (upstream records a follow-up of the task for it; no
      parent's message started it);
    - a wake started by the server, and a manual "continue" by the owner.
- `list` offers `decline` and `cancel` only for an approval the caller may answer: in a run its own
  open task started. Any other approval (an owner-started run, a thread the caller did not delegate)
  is `ownerOnly`, with no decisions.
- Accept is the owner's for now: no adapter yet says that only the task's mode asked and that an
  accept ends with this one request. `list` never offers an agent `accept`.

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

## Cards for the owner

A card is for the owner only when work stops without them (issue 3377). One rule decides for a step
(`needs_you_step`) and for a command a guard refused
(`apps/server/src/fork/needsYou/ownerAsk.ts`), from the fields of the call, never from words in a
text:

- The agent says what stops (`blocks`: `this_task`, or `more` when other work needs it too, such as a
  sign-in), which work that is (`why`) and what would make the card unnecessary (`until`).
- `blocks: "nothing"`, or a caller whose task was cancelled, makes no card. The text goes to the thread
  that started the helper instead.
- **A refusal is no card.** The guard kit keeps the refused command in `guard-approvals/refused/`. It
  becomes a card when its own thread calls `needs_you_step` with `request` (the id in the refusal) and
  also `tried`. The request then goes to `requests/`, and the owner's yes works as before: once, for
  exactly that command.

The parent hears of each card once (`taskCards.ts`, `linkedCardsNote.ts`): as a line inside its
running turn, and in the helper's result. An idle parent is not woken. The card needs the owner, and a
wake makes the parent read its whole conversation again; its next turn gets the line within seconds. A
provider that cannot take a message between two steps hears it in the result. A linked helper's cards
come with `GET /api/fork/task-prompts`; a machine from before this says nothing of them, and its cards
still show to the owner.

## Cards nobody waits for

Provider approvals, questions and secrets end with their run. A guard card and a step outlive it, so
they need their own end (`guardApprovals/guardRequester.ts`, `openCards.ts`):

- A card leaves by itself only on proof: its task was cancelled, or its task ended and went on without
  it. An ended task alone is no proof: a helper told to "end your turn, T3 wakes you" has an ended task
  and still waits. It must have used a tool again after it read the answer to its ask (looking at the
  card or waiting does not count), and its last message must not name the card. After a compaction, a
  handoff or a fresh session the thread may have forgotten the card, so that proves nothing.
- That holds for a guard card and for a step with `blocks: "this_task"`. A step that other work needs
  too, and a step from before this rule, leaves only with Done, when its chat is archived or deleted,
  or when an agent takes it back.
- An agent may take back a card of its own thread or of a thread below it (helpers, and
  sub-orchestrators by their mark), never one of a fork or of a thread it only launched.
- Taking back and a person's tap use one lock, and the first one stands. Taking back only removes
  the request file, so no order of the two can let a command run without the person's yes.
- A take-back for a linked machine that is away is kept in `card-withdrawals.json` and sent once the
  machine answers, for up to 7 days. The agent is told that it waits.

An older guard kit still files a request for each refusal. The server shows such a request only once
its thread has stopped and nothing proves it went on. A newer kit with an older server shows no card
for a refusal; `needs_you_step` without `request` then makes a plain step card, without Allow.
