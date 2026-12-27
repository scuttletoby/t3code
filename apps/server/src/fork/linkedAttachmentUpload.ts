import { type AgentAttachmentCreateUploadUrlInput } from "@t3tools/contracts/assets";
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as HttpBody from "effect/http/HttpBody";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { AttachmentToolkit } from "../mcp/toolkits/attachment/tools.ts";
import type * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";

const failed = (message: string) =>
  new OrchestratorMcpFailure({ code: "orchestration_error", message });

export const makeUpload = Effect.gen(function* () {
  const links = yield* PeerLinks.PeerLinks;
  const httpClient = yield* HttpClient.HttpClient;
  const fileSystem = yield* FileSystem.FileSystem;
  return Effect.fn("PeerUpload.upload")(function* <E>(
    call: PeerForwarding.PeerForwarding["Service"]["call"],
    scope: McpInvocationContext.McpInvocationScope,
    environmentId: EnvironmentId,
    path: string,
    upload: typeof AgentAttachmentCreateUploadUrlInput.Type,
    beforeSend: (attachmentId: string) => Effect.Effect<void, E>,
  ) {
    const prepared = yield* call(
      scope,
      AttachmentToolkit.tools.t3_attachment_prepare_upload,
      environmentId,
      { upload },
    );
    const resolved = yield* links
      .resolve(environmentId)
      .pipe(Effect.mapError((error) => failed(error.message)));
    const info = yield* fileSystem
      .stat(path)
      .pipe(Effect.mapError(() => failed("The upload could not be read.")));
    if (Number(info.size) !== upload.sizeBytes)
      return yield* failed("The stored file size does not match the upload.");
    yield* beforeSend(prepared.attachmentId);
    const response = yield* httpClient
      .execute(
        HttpClientRequest.post(`${resolved.url}${prepared.relativeUrl}`).pipe(
          HttpClientRequest.setBody(
            HttpBody.stream(fileSystem.stream(path), upload.mimeType, upload.sizeBytes),
          ),
        ),
      )
      .pipe(
        // The request error contains the signed upload URL.
        Effect.mapError(() => failed("The linked environment stopped answering mid-upload.")),
      );
    if (response.status === 404)
      return yield* failed("The linked environment has no upload route. Update T3 Code there.");
    if (response.status !== 204) {
      const detail = (yield* response.text.pipe(Effect.orElseSucceed(() => ""))).trim();
      return yield* failed(
        `The linked environment refused the upload (HTTP ${response.status})${detail === "" ? "." : `: ${detail.slice(0, 300)}`}`,
      );
    }
    return prepared.attachmentId;
  });
});
