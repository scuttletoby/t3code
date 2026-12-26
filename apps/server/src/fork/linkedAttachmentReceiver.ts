import { type CommandId, type MessageId, OrchestratorMcpFailure } from "@t3tools/contracts";
import type * as Digest from "effect/crypto/Digest";
import type * as SecureRandom from "effect/crypto/SecureRandom";
import * as Effect from "effect/Effect";
import type { Tool } from "effect/ai";

import type * as PendingUploadOwners from "../assets/PendingUploadOwners.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { isThreadManagementError, threadManagementFailure } from "../mcp/OrchestratorMcpService.ts";
import { assertSendableThread, dispatchFailure, readThread } from "../mcp/threadAccess.ts";
import type { resolveAttachmentReferences } from "../mcp/toolkits/attachment/handlers.ts";
import type { AttachmentToolkit } from "../mcp/toolkits/attachment/tools.ts";
import * as Claims from "../orchestration-v2/AttachmentClaims.ts";
import type * as ThreadMessageIntake from "../orchestration-v2/ThreadMessageIntake.ts";
import * as AgentSlotRoutes from "./agentSlotRoutes.ts";
import type { receiveTool } from "./linkedAttachmentTool.ts";

type SendIds = (
  scope: McpInvocationContext.McpInvocationScope,
  threadId: string,
  input: Tool.Parameters<typeof AttachmentToolkit.tools.t3_thread_send_attachments>,
) => Effect.Effect<
  { commandId: CommandId; messageId: MessageId },
  OrchestratorMcpFailure,
  Digest.Digest | SecureRandom.SecureRandom
>;

const invalid = (message: string) =>
  new OrchestratorMcpFailure({ code: "invalid_request", message });

export function linkedReceiver(
  send: Effect.Success<typeof ThreadMessageIntake.makeAttachmentSender>,
  owners: PendingUploadOwners.PendingUploadOwners["Service"],
  sendIds: SendIds,
  resolveReferences: typeof resolveAttachmentReferences,
) {
  const receive = Effect.fn("LinkedAttachmentReceiver.receive")(function* (
    input: Tool.Parameters<typeof receiveTool>,
  ) {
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
    const requested = yield* resolveReferences(
      files,
      projection.messages.flatMap((m) => m.attachments),
    );
    const { commandId, messageId } = yield* sendIds(scope, threadId, {
      threadId,
      clientRequestId,
      message,
      attachments: files,
    });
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
      (input: Tool.Parameters<typeof receiveTool>) => [input.threadId],
      receive,
    ),
  };
}
