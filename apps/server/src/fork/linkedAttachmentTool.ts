import { MessageId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ChatAttachmentId } from "@t3tools/contracts/chatAttachment";
import { OrchestrationV2RunStatus } from "@t3tools/contracts/orchestrationV2";
import {
  OrchestratorMcpClientRequestId,
  OrchestratorMcpEnvironmentTarget,
  OrchestratorMcpFailure,
} from "@t3tools/contracts/orchestratorMcp";
import * as Digest from "effect/crypto/Digest";
import * as FileSystem from "effect/FileSystem";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as Schema from "effect/Schema";

import * as PendingUploadOwners from "../assets/PendingUploadOwners.ts";
import * as ServerConfig from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { McpAttachmentInput } from "../mcp/toolkits/attachment/input.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as DocumentText from "../provider/DocumentText.ts";

export const target = { environmentId: OrchestratorMcpEnvironmentTarget };

export const receiveOptions = {
  description: "Check a linked send before upload, then commit it with the uploaded ids.",
  parameters: Schema.Struct({
    threadId: ThreadId,
    clientRequestId: Schema.optional(OrchestratorMcpClientRequestId),
    message: Schema.optional(Schema.String.check(Schema.isMaxLength(120000))),
    // Source ids identify the retry. Only the receiver's upload ids may be claimed here.
    files: Schema.Array(McpAttachmentInput).check(Schema.isMinLength(1), Schema.isMaxLength(8)),
    uploadIds: Schema.optional(Schema.Array(ChatAttachmentId).check(Schema.isMaxLength(8))),
  }),
  success: Schema.Union([
    Schema.Struct({
      threadId: ThreadId,
      messageId: MessageId,
      runId: RunId,
      status: OrchestrationV2RunStatus,
    }),
    Schema.Struct({ ready: Schema.Literal(true) }),
  ]),
  failure: OrchestratorMcpFailure,
  failureMode: "return" as const,
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagement.ThreadManagementService,
    PendingUploadOwners.PendingUploadOwners,
    ServerConfig.ServerConfig,
    FileSystem.FileSystem,
    SecureRandom.SecureRandom,
    DocumentText.DocumentText,
    Digest.Digest,
  ],
};
