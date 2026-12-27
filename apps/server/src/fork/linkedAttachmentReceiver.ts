import { MessageId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { stableStringify } from "@t3tools/shared/relaySigning";
import * as Digest from "effect/crypto/Digest";
import * as Effect from "effect/Effect";
import * as Hex from "effect/encoding/Hex";

import * as PendingUploadOwners from "../assets/PendingUploadOwners.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import {
  isThreadManagementError,
  stableCommandId,
  threadManagementFailure,
} from "../mcp/OrchestratorMcpService.ts";
import {
  assertSendableThread,
  dispatchFailure,
  newCommandId,
  readThread,
  unavailable,
} from "../mcp/threadAccess.ts";
import { resolveAttachmentReferences } from "../mcp/toolkits/attachment/handlers.ts";
import * as Claims from "../orchestration-v2/AttachmentClaims.ts";
import * as ThreadMessageIntake from "../orchestration-v2/ThreadMessageIntake.ts";
import * as AgentSlotRoutes from "./agentSlotRoutes.ts";
import type { receiveOptions } from "./linkedAttachmentTool.ts";

type Input = typeof receiveOptions.parameters.Type;

// Match attachmentSendIds on the original request, before the peer replaces pending upload ids.
const receiveIds = Effect.fn("LinkedAttachmentReceiver.receiveIds")(function* (
  scope: McpInvocationContext.McpInvocationScope,
  { threadId, clientRequestId, message, files }: Input,
) {
  if (clientRequestId === undefined) {
    const commandId = yield* newCommandId();
    return { commandId, messageId: MessageId.make(commandId) };
  }
  const commandId = stableCommandId({
    scope,
    requestKey: clientRequestId,
    operation: "thread-send-attachments",
  });
  const crypto = yield* Digest.Digest;
  const bytes = new TextEncoder().encode(
    stableStringify([commandId, threadId, message ?? "", files]),
  );
  const digest = yield* crypto.digest(Digest.sha256, bytes).pipe(Effect.mapError(unavailable));
  return { commandId, messageId: MessageId.make(`message:mcp:attachments:${Hex.encode(digest)}`) };
});

const invalid = (message: string) =>
  new OrchestratorMcpFailure({ code: "invalid_request", message });

export const make = Effect.gen(function* () {
  const send = yield* ThreadMessageIntake.makeAttachmentSender;
  const receive = Effect.fn("LinkedAttachmentReceiver.receive")(function* (input: Input) {
    const { threadId, files, uploadIds, clientRequestId, message } = input;
    const { scope, projection, threads } = yield* readThread(
      threadId,
      ["messages"],
      files.every(Claims.attachmentIsPendingUpload) ? { messageIds: [] } : undefined,
    );
    if (scope.client?.linked !== true)
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: "Only a linked environment can deliver attachments.",
      });
    yield* assertSendableThread(projection.thread, undefined);
    if (projection.thread.archivedAt !== null)
      return yield* invalid("Unarchive the target thread before sending attachments.");
    const requested = yield* resolveAttachmentReferences(
      files,
      projection.messages.flatMap((m) => m.attachments),
    );
    const { commandId, messageId } = yield* receiveIds(scope, input);
    const projectId = projection.thread.projectId;
    if (uploadIds === undefined) {
      // A retry can outlive the sender's pending file. Check its receipt before asking for bytes.
      if (clientRequestId !== undefined && (yield* threads.hasAcceptedReceipt(commandId))) {
        const { runs } = yield* threads
          .getProjectThreadRecords({ threadId, projectId }, ["runs"], {
            runForMessageId: messageId,
          })
          .pipe(Effect.mapError(threadManagementFailure));
        const run = runs[0];
        if (!run)
          return yield* invalid(
            "This clientRequestId was already used for another send. Use a new key for a new message.",
          );
        return { threadId, messageId, runId: run.id, status: run.status };
      }
      yield* Claims.validateAttachmentLimits(requested).pipe(
        Effect.mapError((error) => invalid(error.message)),
      );
      return { ready: true as const };
    }
    const owners = yield* PendingUploadOwners.PendingUploadOwners;
    const owner = McpInvocationContext.pendingUploadOwner(scope);
    if (
      requested.filter(Claims.attachmentIsPendingUpload).length !== uploadIds.length ||
      uploadIds.some((id) => !owners.owns(id, owner))
    ) {
      return yield* invalid("Send only the pending uploads prepared by this link.");
    }
    let index = 0;
    const attachments = requested.map((file) =>
      Claims.attachmentIsPendingUpload(file) ? { ...file, id: uploadIds[index++]! } : file,
    );
    yield* AgentSlotRoutes.checkSendSlot(undefined, threadId);
    const { run } = yield* send({
      retryable: clientRequestId !== undefined,
      threadId,
      projectId,
      commandId,
      messageId,
      ...(scope.client.senderThread === undefined
        ? {}
        : { linkedSender: scope.client.senderThread }),
      text: message ?? "",
      attachments,
      mode: "auto",
      createdBy: "agent",
      creationSource: "mcp",
    }).pipe(
      Effect.mapError((error) => {
        if (error._tag === "AttachmentSendConflictError") return invalid(error.message);
        if (error._tag === "AttachmentClaimError")
          return new OrchestratorMcpFailure({
            code: "orchestration_error",
            message: error.message,
          });
        return isThreadManagementError(error)
          ? threadManagementFailure(error)
          : dispatchFailure(error);
      }),
    );
    return { threadId, messageId, runId: run.id, status: run.status };
  });
  return {
    t3_thread_receive_attachments: McpToolAccess.writesThreads(
      (input: Input) => [input.threadId],
      receive,
    ),
  };
});
