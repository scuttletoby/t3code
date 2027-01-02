/**
 * Fork: messages into an idle thread that found no agent slot, kept in one file until this server sends them: the
 * slot filler's notifies and an outside client's `t3_thread_send` (it has no thread here to wait for a slot with).
 */
import {
  type CommandId,
  type MessageId,
  OrchestratorMcpFailure,
  OrchestratorMcpThreadSendHeld,
  type OrchestratorMcpThreadSendInput,
  OrchestratorMcpThreadSendResult,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2AppThread,
  ProviderInstanceId,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import { ServerConfig } from "../config.ts";
import { type McpInvocationScope, threadLinkFor } from "../mcp/McpInvocationContext.ts";
import { stableCommandId } from "../mcp/OrchestratorMcpService.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { WorkAdmission } from "../workAdmission.ts";
import { checkSendSlot, externalSendPlace, leaveLine } from "./agentSlotRoutes.ts";
import * as WorkerWakeSlots from "./workerWakeSlots.ts";

type MessageDispatch = Extract<OrchestrationV2ServerCommand, { readonly type: "message.dispatch" }>;

/** In the server's state folder. */
export const HELD_NOTIFIES_FILE = "fork-held-notifies.json";
/** More than this many held at once: a sender is told no instead. */
const HELD_MAX = 200;

export class HeldMessages extends Context.Service<
  HeldMessages,
  {
    /** Sends it through the slot gate now, or holds it until a slot frees. */
    readonly send: (command: MessageDispatch) => Effect.Effect<WorkerWakeSlots.SendOutcome>;
    readonly held: () => ReadonlyArray<MessageDispatch>;
    /** Whether T3 accepted a message under this id. */
    readonly alreadySent: (commandId: CommandId) => Effect.Effect<boolean>;
  }
>()("t3/fork/heldMessages") {}

/** The holder, given its gate (tests give a fake). Built once, in `forkLayers.layerRuntimeServices`. */
export const layerOver = Layer.effect(
  HeldMessages,
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const config = yield* ServerConfig;
    const path = yield* Path.Path;
    const held = yield* WorkerWakeSlots.makeWorkerWakeSlots({
      orchestrator: { dispatch: threads.dispatch },
      gate: yield* Effect.serviceOption(SlotGate.SlotGate),
      threadOf: (threadId) =>
        threads
          .getThreadShell(threadId)
          .pipe(
            Effect.map((shell) =>
              shell === null || shell.deletedAt !== null || shell.archivedAt !== null
                ? null
                : { instanceId: ProviderInstanceId.make(shell.providerInstanceId) },
            ),
          ),
      questionOpen: () => Effect.succeed(true),
      compactionDue: () => Effect.succeed(false),
      holds: () => true,
      kind: "notify message",
      refusesUnsaved: { max: HELD_MAX },
      store: yield* WorkerWakeSlots.fileStore(
        path.join(config.stateDir, HELD_NOTIFIES_FILE),
        "held notify messages",
      ),
    });
    // Once the server is active, and never in an update's trial that can still roll back.
    if (!(yield* WorkAdmission).heldFromBoot) yield* forkParked(held.keepRetrying);
    return { send: held.send, held: held.held, alreadySent: threads.hasAcceptedReceipt };
  }),
);

/** {@link layerOver} over the server's one gate (layers memoize by reference). */
export const layer = layerOver.pipe(Layer.provide(SlotGate.layer));

/**
 * Whether the server keeps this message when no slot is free. Only for a client outside T3: an agent
 * here waits with `wait_for`, and a linked machine's server may not know the answer. A message that
 * must join a running turn, start a fresh session or return data is the sender's own to retry; so is
 * one into a worktree, which the send itself may have to restore.
 */
const canHold = (
  scope: McpInvocationScope,
  input: OrchestratorMcpThreadSendInput,
  thread: Pick<OrchestrationV2AppThread, "worktreePath">,
) =>
  scope.thread === undefined &&
  scope.client?.linked !== true &&
  (input.mode === undefined || input.mode === "auto" || input.mode === "queue") &&
  input.freshContext !== true &&
  input.outputSchema === undefined &&
  thread.worktreePath === null;

/** What `t3_thread_send` answers: upstream's, or that this server holds the message. */
export const SendAnswer = Schema.Union([
  OrchestratorMcpThreadSendResult,
  OrchestratorMcpThreadSendHeld,
]);

/** A send the slot gate refused, for {@link holdRefused}; `held` is its answer once the message is held. */
interface RefusedSend {
  readonly refused: OrchestratorMcpFailure;
  held?: OrchestratorMcpThreadSendHeld;
}
const RefusedSendRef = Context.Reference<RefusedSend | undefined>("t3/fork/refusedSend", {
  defaultValue: () => undefined,
});

/**
 * `t3_thread_send`'s slot check ({@link checkSendSlot}). Undefined with a slot: send it. An outside
 * client's refused message goes through `send` up to {@link holdRefused}, which holds it, lets it
 * through (it was sent before, or got a slot right now) or gives the refusal back.
 */
export const sendRefused = Effect.fn("HeldMessages.sendRefused")(function* <R>(
  scope: McpInvocationScope,
  input: OrchestratorMcpThreadSendInput,
  send: (
    scope: McpInvocationScope,
    input: OrchestratorMcpThreadSendInput,
  ) => Effect.Effect<OrchestratorMcpThreadSendResult, OrchestratorMcpFailure, R>,
) {
  const refused = yield* checkSendSlot(scope.thread?.threadId, input.threadId).pipe(
    Effect.as(undefined),
    Effect.catchIf(
      (failure) => scope.thread === undefined && failure.code === "slots_full",
      (failure) => Effect.succeed(failure),
    ),
  );
  if (refused === undefined) return undefined;
  const request: RefusedSend = { refused };
  return yield* send(scope, input).pipe(
    Effect.provideService(RefusedSendRef, request),
    Effect.catch((failure) =>
      request.held === undefined ? Effect.fail(failure) : Effect.succeed(request.held),
    ),
  );
});

/**
 * In the service's send, after its checks of the caller and the thread and before the message goes:
 * nothing for a send the gate let through. A refused one is held, or fails with its refusal; both
 * end the send here ({@link sendRefused} gives the held answer).
 */
export const holdRefused = Effect.fn("HeldMessages.holdRefused")(function* (
  scope: McpInvocationScope,
  input: OrchestratorMcpThreadSendInput,
  thread: Pick<OrchestrationV2AppThread, "title" | "worktreePath">,
  requestKey: string,
  messageId: MessageId,
): Effect.fn.Return<void, OrchestratorMcpFailure> {
  const request = yield* RefusedSendRef;
  if (request === undefined) return;
  const { refused } = request;
  const messages = yield* Effect.serviceOption(HeldMessages);
  if (Option.isNone(messages) || !canHold(scope, input, thread)) return yield* refused;
  const commandId = stableCommandId({ scope, requestKey, operation: "thread-send" });
  if (yield* messages.value.alreadySent(commandId)) return;
  const copy = messages.value.held().find((one) => one.commandId === commandId);
  if (copy !== undefined && copy.text !== input.message)
    return yield* new OrchestratorMcpFailure({
      code: "invalid_request",
      message: `clientRequestId ${input.clientRequestId} was already used for a different message, so this message was not sent. Use a new clientRequestId.`,
    });
  const outcome = yield* messages.value.send({
    type: "message.dispatch",
    commandId,
    messageId,
    threadId: input.threadId,
    text: input.message,
    attachments: [],
    // Also for "auto": its turn comes later, when another turn may run there.
    dispatchMode: { type: "queue_after_active" },
    ...(input.mode === "queue" ? { explicitQueue: true as const } : {}),
    createdBy: "agent",
    creationSource: "mcp",
  });
  if (outcome.type === "not_saved") return yield* refused;
  // It had a slot and may be stored: the send asks the receipt and says what went wrong.
  if (outcome.type === "send_failed") return;
  // The held copy has a place of its own: the one of a sender that retries would count it twice.
  yield* leaveLine(yield* Effect.serviceOption(SlotGate.SlotGate), [
    externalSendPlace(input.threadId).key,
  ]);
  if (outcome.type === "sent") return;
  request.held = {
    threadId: input.threadId,
    link: threadLinkFor(scope, input.threadId, thread.title),
    messageId,
    status: "queued",
    delivery: "held",
  };
  return yield* refused;
});
