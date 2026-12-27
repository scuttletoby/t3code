/**
 * Fork (issue 2824): a settle no person sent waits while the agent's own background command or
 * monitor runs in the thread's live session, as settling closes that session and ends the command
 * without a message. Upstream holds only for one the agent marked awaited. A person's settle, and
 * the settle of an ordinary thread after idle days or its merged pull request, still end a dev server.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2ServerCommand } from "@t3tools/contracts/orchestrationV2";
import { isPullRequestWatchTask } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import * as Effect from "effect/Effect";
import * as Stream from "effect/Stream";

import type { OrchestratorV2 } from "../orchestration-v2/Orchestrator.ts";

type Orchestrator = OrchestratorV2["Service"];

/** Events that can report the command's end, or its session's. */
const MAY_END_COMMAND: ReadonlySet<string> = new Set([
  "provider-thread.updated",
  "provider-session.updated",
  "provider-session.detached",
  "turn-item.updated",
]);

/** The thread's session is live and still runs a command or monitor its agent started. */
const runsOwnCommand = Effect.fn("OwnCommandSettleHold.runsOwnCommand")(function* (
  orchestrator: Pick<Orchestrator, "getThreadShell" | "getThreadRecords">,
  threadId: ThreadId,
) {
  const shell = yield* orchestrator.getThreadShell(threadId);
  const running = (shell?.pendingBackgroundTasks ?? []).some(
    (task) => (task.kind === "command" || task.kind === "monitor") && !isPullRequestWatchTask(task),
  );
  if (!running) return false;
  // A task list can outlive its process, and with no live session there is nothing to keep.
  const { providerSessions } = yield* orchestrator.getThreadRecords(threadId, ["providerSessions"]);
  return providerSessions.some(({ status }) => status !== "stopped" && status !== "error");
});

/** Nobody is left to read the result of a local child whose parent is settled, archived or gone. */
const parentClosed = Effect.fn("OwnCommandSettleHold.parentClosed")(function* (
  orchestrator: Orchestrator,
  threadId: ThreadId,
) {
  const lineage = (yield* orchestrator.getThreadShell(threadId))?.lineage;
  if (lineage?.relationshipToParent !== "subagent" || lineage.parentThreadId === null) return false;
  const parent = yield* orchestrator.getThreadShell(lineage.parentThreadId);
  return (
    parent === null ||
    parent.deletedAt !== null ||
    parent.archivedAt !== null ||
    parent.settledOverride === "settled"
  );
});

/**
 * The settlement service's orchestrator: a sweep that would end such a command is skipped, and the
 * command's end starts the next one. Without `settledAt` the settle follows the turn's end at once
 * (a finished delegate or a quiet run); with it, idle days or a pull request decided.
 */
export const holdAutoSettle = (orchestrator: Orchestrator): Orchestrator => ({
  ...orchestrator,
  dispatch: (command: OrchestrationV2ServerCommand) =>
    command.type === "thread.auto-settle" && command.settledAt === undefined
      ? Effect.gen(function* () {
          if (
            (yield* runsOwnCommand(orchestrator, command.threadId)) &&
            !(yield* parentClosed(orchestrator, command.threadId))
          ) {
            return { sequence: 0, storedEvents: [] };
          }
          return yield* orchestrator.dispatch(command);
        })
      : orchestrator.dispatch(command),
});

/** An agent's settle of its own thread waits here at the turn's end until its command has ended. */
export const awaitOwnCommand = Effect.fn("OwnCommandSettleHold.awaitOwnCommand")(function* (
  orchestrator: Pick<
    Orchestrator,
    "getThreadShell" | "getThreadRecords" | "getThreadEventSequence" | "streamStoredEventsFrom"
  >,
  threadId: ThreadId,
) {
  const running = runsOwnCommand(orchestrator, threadId);
  if (!(yield* running)) return;
  // Read before the second look, so an end in between is replayed.
  const afterSequence = yield* orchestrator.getThreadEventSequence(threadId);
  if (!(yield* running)) return;
  yield* orchestrator.streamStoredEventsFrom({ threadId, afterSequence }).pipe(
    Stream.filter(({ event }) => MAY_END_COMMAND.has(event.type)),
    Stream.mapEffect(() => running),
    Stream.filter((still) => !still),
    Stream.runHead,
  );
});
