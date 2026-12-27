/**
 * Fork: only the link session that launched a thread may name that thread's delegating thread as a
 * message's `linkedSender` (the linked machine's free-text `T3-Sender-Thread`), so another linked
 * machine cannot make its turn count as the delegation's (childPromptAnswer.ts).
 */
import type {
  OrchestrationV2LinkedSender,
  OrchestrationV2ServerCommand,
  OrchestrationV2ThreadShell,
} from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import {
  type OrchestratorV2,
  type OrchestratorV2Error,
  OrchestratorCommandRejectedError,
} from "../orchestration-v2/Orchestrator.ts";

/**
 * Why a link session may not name `sender` on a message to `thread`, or `undefined` when it may:
 * any sender but the thread's delegating thread, which only the session that launched it may name.
 */
export const linkedSenderProblem = (
  thread: Pick<OrchestrationV2ThreadShell, "linkOrigin" | "delegatedFrom">,
  sender: Pick<OrchestrationV2LinkedSender, "environmentId" | "threadId">,
  sessionId: string,
): string | undefined => {
  const from = thread.delegatedFrom;
  const namesDelegator =
    from != null &&
    from.environmentId === sender.environmentId &&
    from.threadId === sender.threadId;
  if (!namesDelegator || thread.linkOrigin?.sessionId === sessionId) return undefined;
  return "Only the link that delegated this thread may send to it for the thread it was delegated from; this link did not start it.";
};

type Orchestrator = Pick<OrchestratorV2["Service"], "getThreadRecords">;

/**
 * A linked client's `message.dispatch` that names a sender: refused when that sender is the target
 * thread's delegating thread and another link session launched the thread. A thread that cannot be
 * read fails the send with the read's error.
 */
export const check = Effect.fn("LinkedSenderOwner.check")(function* (
  command: OrchestrationV2ServerCommand,
  scope: McpInvocationContext.McpInvocationScope | undefined,
  orchestrator: Orchestrator,
): Effect.fn.Return<void, OrchestratorV2Error | OrchestratorCommandRejectedError> {
  if (command.type !== "message.dispatch" || command.linkedSender === undefined) return;
  const client = scope?.client;
  if (client?.linked !== true) return;
  const { thread } = yield* orchestrator.getThreadRecords(command.threadId, []);
  const problem = linkedSenderProblem(thread, command.linkedSender, client.sessionId);
  if (problem === undefined) return;
  return yield* new OrchestratorCommandRejectedError({
    commandId: command.commandId,
    commandType: command.type,
    cause: problem,
  });
});
