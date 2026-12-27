import { AgentAttachmentCreateUploadUrlInput } from "@t3tools/contracts/assets";
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { ChatAttachmentId } from "@t3tools/contracts/chatAttachment";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as Layer from "effect/Layer";
import type * as Tool from "effect/ai/Tool";

import * as PendingUploadOwners from "../assets/PendingUploadOwners.ts";
import { resolveAttachmentPathById } from "../attachmentStore.ts";
import * as ServerConfig from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { WaitsToolkit } from "../mcp/toolkits/waits/tools.ts";
import { AttachmentToolkit } from "../mcp/toolkits/attachment/tools.ts";
import { attachmentIsPendingUpload } from "../orchestration-v2/AttachmentClaims.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerUpload from "./linkedAttachmentUpload.ts";

const { t3_thread_send_attachments: sendTool, t3_attachment_discard: discardTool } =
  AttachmentToolkit.tools;

const receiveTool = WaitsToolkit.tools.t3_thread_receive_attachments;
const decodeUpload = Schema.decodeUnknownEffect(AgentAttachmentCreateUploadUrlInput);
const invalid = (message: string) =>
  new OrchestratorMcpFailure({ code: "invalid_request", message });

const make = Effect.gen(function* () {
  const forwarding = yield* PeerForwarding.PeerForwarding;
  const upload = yield* PeerUpload.makeUpload;
  const owners = yield* PendingUploadOwners.PendingUploadOwners;
  const { attachmentsDir } = yield* ServerConfig.ServerConfig;

  const send = Effect.fn("PeerAttachments.send")(function* (
    scope: McpInvocationContext.McpInvocationScope,
    environmentId: EnvironmentId,
    input: Tool.Parameters<typeof sendTool>,
  ) {
    const { threadId, attachments, message, clientRequestId } = input;
    if (threadId === undefined) return yield* invalid("Pass threadId for the linked environment.");
    if (new Set(attachments.map((file) => file.id)).size !== attachments.length)
      return yield* invalid("Duplicate attachment ids are not allowed.");
    const request = { threadId, files: attachments, message, clientRequestId };
    const checked = yield* forwarding
      .call(scope, receiveTool, environmentId, request)
      .pipe(
        Effect.mapError((error) =>
          error.message.includes(`Tool '${receiveTool.name}' not found`)
            ? invalid("Update T3 Code on the linked environment to receive attachments.")
            : error,
        ),
      );
    if (!("ready" in checked)) return checked;

    const uploadIds: ChatAttachmentId[] = [];
    return yield* Effect.gen(function* () {
      for (const file of attachments) {
        if (!attachmentIsPendingUpload(file)) continue;
        if (!owners.owns(file.id, McpInvocationContext.pendingUploadOwner(scope)))
          return yield* invalid(
            "Only the caller that prepared an upload can send it to a linked environment.",
          );
        const path = resolveAttachmentPathById({ attachmentsDir, attachmentId: file.id });
        if (path === null)
          return yield* invalid("The pending upload was not found. Upload it again.");
        const metadata = yield* decodeUpload(file).pipe(
          Effect.mapError(() => invalid("Invalid attachment upload metadata.")),
        );
        yield* upload(forwarding.call, scope, environmentId, path, metadata, (id) =>
          Effect.sync(() => {
            uploadIds.push(ChatAttachmentId.make(id));
          }),
        );
      }
      const result = yield* forwarding.call(scope, receiveTool, environmentId, {
        ...request,
        uploadIds,
      });
      if ("ready" in result)
        return yield* invalid("The linked environment did not confirm the send.");
      return result;
    }).pipe(
      Effect.ensuring(
        Effect.suspend(() =>
          Effect.forEach(
            uploadIds,
            (attachmentId) =>
              forwarding
                .call(scope, discardTool, environmentId, { attachmentId })
                .pipe(Effect.ignore),
            { discard: true, concurrency: 2 },
          ),
        ).pipe(Effect.timeout("10 seconds"), Effect.ignore),
      ),
    );
  });

  const call: PeerForwarding.PeerForwarding["Service"]["call"] = Effect.fn("PeerAttachments.call")(
    (scope, tool, environmentId, params) =>
      tool.name === sendTool.name
        ? (send(scope, environmentId, params as Tool.Parameters<typeof sendTool>) as Effect.Effect<
            Tool.Success<typeof tool>,
            OrchestratorMcpFailure
          >)
        : forwarding.call(scope, tool, environmentId, params),
  );
  return PeerForwarding.PeerForwarding.of({ ...forwarding, call });
});

export const layer = Layer.effect(PeerForwarding.PeerForwarding, make).pipe(
  Layer.provideMerge(PendingUploadOwners.layer),
);
