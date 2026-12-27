import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { type AuthMcpClientAccess } from "@t3tools/contracts/auth";
import { EventId, MessageId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { PROVIDER_SEND_TURN_MAX_FILE_BYTES } from "@t3tools/contracts/chatAttachment";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Context from "effect/Context";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as Layer from "effect/Layer";
import * as Ref from "effect/Ref";
import * as Stream from "effect/Stream";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";
import * as Toolkit from "effect/ai/Toolkit";

import * as McpToolkitSupport from "../../testkit/McpToolkitSupport.ts";
import * as AssetSigner from "../assets/AssetSigner.ts";
import {
  ATTACHMENT_UPLOAD_ROUTE_PREFIX,
  issueAttachmentUploadUrl,
  storeAttachmentUpload,
  validateAttachmentUploadToken,
} from "../assets/AttachmentUpload.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ServerHttp from "../http.ts";
import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { WaitsToolkit } from "../mcp/toolkits/waits/tools.ts";
import { idleThreadProjection, liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import {
  descriptorOf,
  layerLinkingEnvironment,
  linkTo,
  servePeer,
} from "../peer/PeerLinks.testkit.ts";
import * as DocumentText from "../provider/DocumentText.ts";
import * as LinkedAttachmentReceiver from "./linkedAttachmentReceiver.ts";
import * as PeerAttachments from "./linkedAttachmentForwarding.ts";

const laptop = descriptorOf("source", "Source");
const box = descriptorOf("destination", "Destination");
const inbox = ThreadId.make("thread:inbox");
const sender = "thread:sender";
const receiver = Toolkit.make(WaitsToolkit.tools.t3_thread_receive_attachments);
const tools = Layer.mergeAll(
  McpHttpServer.toolkitRegistration(
    receiver,
    McpToolAccess.toLayer(receiver, LinkedAttachmentReceiver.make),
  ),
  McpHttpServer.layerAttachmentToolkit,
  McpHttpServer.layerOrchestratorToolkit,
  McpHttpServer.layerThreadToolkit,
);
const seeded = (...shells: ReturnType<typeof liveThreadShell>[]) =>
  Layer.effectDiscard(
    Effect.gen(function* () {
      const eventSink = yield* EventSink.EventSinkV2;
      const events: ReadonlyArray<OrchestrationV2DomainEvent> = shells.flatMap((shell, index) => {
        const threadEvent: OrchestrationV2DomainEvent = {
          id: EventId.make(`seed:linked:thread:${index}`),
          type: "thread.created",
          threadId: shell.id,
          occurredAt: shell.createdAt,
          payload: idleThreadProjection(shell).thread,
        };
        if (shell.activeRunId === null) return [threadEvent];
        const runId = RunId.make(`run:${shell.id}`);
        const runEvent: OrchestrationV2DomainEvent = {
          id: EventId.make(`seed:linked:run:${index}`),
          type: "run.created",
          threadId: shell.id,
          runId,
          occurredAt: shell.createdAt,
          payload: {
            id: runId,
            threadId: shell.id,
            ordinal: 1,
            providerInstanceId: shell.providerInstanceId,
            modelSelection: shell.modelSelection,
            providerThreadId: null,
            userMessageId: MessageId.make(`msg:core:${index}`),
            rootNodeId: null,
            activeAttemptId: null,
            status: "running",
            requestedAt: shell.createdAt,
            startedAt: null,
            completedAt: null,
            checkpointId: null,
            contextHandoffId: null,
          },
        };
        return [threadEvent, runEvent];
      });
      yield* eventSink.write({ events });
    }),
  );

const serveBox = Effect.gen(function* () {
  const base = McpToolkitSupport.makeMcpTestBaseLayer({
    environmentDescriptor: box,
    adapterRegistry: ProviderAdapterRegistry.layerSingle(
      McpToolkitSupport.makeScriptedProviderAdapter({
        instanceId: ProviderInstanceId.make("codex"),
        driver: ProviderDriverKind.make("codex"),
        model: "gpt-5",
        cwd: process.cwd(),
        capabilities: CodexProviderCapabilities,
        turns: [],
      }),
    ),
  });
  const uploads = yield* Layer.merge(AssetSigner.layer, DocumentText.layer).pipe(
    Layer.provide(base),
    Layer.build,
  );
  const registered = tools.pipe(
    Layer.provide(Layer.succeedContext(uploads)),
    Layer.provide(seeded(liveThreadShell(inbox, { runtimeMode: "auto", activeRunId: null }))),
    Layer.provide(FetchHttpClient.layer),
    Layer.provide(base),
  );
  // The HTTP request's config takes precedence over the registration's config.
  const directory = yield* Ref.make("");
  const routes = Layer.merge(
    ServerHttp.layerAttachmentUploadRoute,
    Layer.effectDiscard(
      Effect.flatMap(ServerConfig.ServerConfig, (config) =>
        Ref.set(directory, config.attachmentsDir),
      ),
    ),
  );
  const peer = yield* servePeer(box, registered, routes).pipe(
    Effect.provide(Layer.succeedContext(uploads)),
  );
  return { ...peer, attachmentsDir: yield* Ref.get(directory) };
});

const mcpClient = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "peer-forwarding-test", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "peer-forwarding-test", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const makeLaptop = Effect.gen(function* () {
  const linking = yield* Layer.build(layerLinkingEnvironment(laptop));
  const here = yield* tools.pipe(
    Layer.provide(PeerAttachments.layer),
    Layer.provide(PeerForwarding.layer),
    Layer.provide(AssetSigner.layer),
    Layer.provide(DocumentText.layer),
    Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
    Layer.provide(
      seeded(
        liveThreadShell(ThreadId.make(sender)),
        liveThreadShell(ThreadId.make("thread:other")),
        liveThreadShell(ThreadId.make("thread:supervised"), { runtimeMode: "approval-required" }),
        liveThreadShell(ThreadId.make("thread:plan"), { interactionMode: "plan" }),
      ),
    ),
    Layer.provide(FetchHttpClient.layer),
    Layer.provide(Layer.succeedContext(linking)),
    Layer.provideMerge(McpToolkitSupport.makeMcpTestBaseLayer({ environmentDescriptor: laptop })),
    Layer.fresh,
    Layer.build,
  );
  const server = Context.get(here, McpServer.McpServer);
  const scopeOf = (
    caller: string,
    capabilities: ReadonlySet<McpInvocationContext.McpCapability> = new Set(["orchestration"]),
  ): McpInvocationContext.McpInvocationScope => ({
    environmentId: laptop.environmentId,
    requestNamespace: `provider-session:${caller}`,
    thread: {
      threadId: ThreadId.make(caller),
      providerSessionId: `provider-session:${caller}`,
      providerInstanceId: ProviderInstanceId.make("codex"),
    },
    client: undefined,
    capabilities,
    issuedAt: 1,
  });
  const call = (
    caller: string,
    name: string,
    args: Record<string, unknown>,
    capabilities?: ReadonlySet<McpInvocationContext.McpCapability>,
  ) =>
    server
      .callTool({ name, arguments: args })
      .pipe(
        Effect.provideService(
          McpInvocationContext.McpInvocationContext,
          scopeOf(caller, capabilities),
        ),
        Effect.provideService(McpSchema.McpServerClient, mcpClient),
      );
  return {
    links: Context.get(linking, PeerLinks.PeerLinks),
    call,
    attachmentsDir: Context.get(here, ServerConfig.ServerConfig).attachmentsDir,
  };
});

const setupLinked = (access: AuthMcpClientAccess = "full-access") =>
  Effect.gen(function* () {
    const b = yield* serveBox;
    const a = yield* makeLaptop;
    yield* linkTo(a.links, b, access);
    return { a, b };
  });

const failureOf = (result: McpSchema.CallToolResult) => {
  const text = result.content[0];
  return result.isError === true && text?.type === "text" ? JSON.parse(text.text) : undefined;
};

const stage = (a: Effect.Success<typeof makeLaptop>, caller = sender, sizeBytes = 4) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const upload = {
      type: "file",
      name: "work.bundle",
      mimeType: "application/octet-stream",
      sizeBytes,
    };
    const prepared = yield* a.call(caller, "t3_attachment_prepare_upload", { upload });
    expect(failureOf(prepared)).toBeUndefined();
    const { attachmentId } = prepared.structuredContent as { attachmentId: string };
    const path = `${a.attachmentsDir}/${attachmentId}.bundle`;
    yield* fs.writeFileString(path, "work");
    if (sizeBytes !== 4) yield* fs.truncate(path, sizeBytes);
    return {
      environmentId: box.environmentId,
      threadId: inbox,
      clientRequestId: "send-file",
      attachments: [{ ...upload, id: attachmentId }],
    };
  });

const attachmentHost = Layer.merge(NodeHttpServer.layerTest, NodeServices.layer);
it.effect("a linked attachment send replays the receipt after its upload is discarded", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const { a, b } = yield* setupLinked();
      const fs = yield* FileSystem.FileSystem;
      const input = yield* stage(a);
      const send = () => a.call(sender, "t3_thread_send_attachments", input);
      const sent = yield* send();
      expect(failureOf(sent)).toBeUndefined();
      expect(sent.structuredContent).toMatchObject({ threadId: inbox });
      yield* a.call(sender, "t3_attachment_discard", { attachmentId: input.attachments[0]!.id });
      expect(yield* fs.readDirectory(a.attachmentsDir)).toEqual([]);
      expect((yield* send()).structuredContent).toEqual(sent.structuredContent);
      const conflict = yield* a.call(sender, "t3_thread_send_attachments", {
        ...input,
        message: "changed",
      });
      expect(failureOf(conflict)).toMatchObject({
        message: expect.stringContaining("already used"),
      });
      const read = yield* a.call(sender, "t3_thread_read", {
        environmentId: box.environmentId,
        threadId: inbox,
      });
      expect(read.structuredContent).toMatchObject({
        items: [{ type: "user_message" }],
      });
      const stored = yield* fs.readDirectory(b.attachmentsDir);
      expect(stored).toHaveLength(1);
      expect(stored[0]).not.toMatch(/^pending-/);
      expect(yield* fs.readFileString(`${b.attachmentsDir}/${stored[0]}`)).toBe("work");
    }),
  ).pipe(Effect.provide(attachmentHost)),
);

it.effect.each([
  ["missing", "thread_not_found", sender],
  ["archived", "invalid_request", sender],
  ["above the caller's interaction mode", "interaction_mode_escalation_denied", "thread:plan"],
  ["above the caller's runtime mode", "runtime_mode_escalation_denied", "thread:supervised"],
  ["outside the link's fence", "capability_denied", sender],
] as const)(
  "a linked attachment send refuses a thread %s before upload",
  ([reason, code, caller]) =>
    Effect.scoped(
      Effect.gen(function* () {
        const { a, b } = yield* setupLinked(
          reason === "outside the link's fence" ? "auto" : "full-access",
        );
        const fs = yield* FileSystem.FileSystem;
        const input = yield* stage(a, caller);
        if (reason === "archived") {
          const archived = yield* a.call(sender, "t3_thread_organize", {
            threadId: inbox,
            environmentId: box.environmentId,
            action: "archive",
          });
          expect(archived.isError).toBe(false);
        }
        const result = yield* a.call(caller, "t3_thread_send_attachments", {
          ...input,
          threadId: reason === "missing" ? "thread:missing" : inbox,
        });
        expect(failureOf(result)).toMatchObject({ code });
        expect(yield* fs.readDirectory(b.attachmentsDir)).toEqual([]);
      }),
    ).pipe(Effect.provide(attachmentHost)),
);

it.effect("a linked attachment send never copies another caller's pending file", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const { a, b } = yield* setupLinked();
      const fs = yield* FileSystem.FileSystem;
      const input = yield* stage(a);
      const refused = yield* a.call("thread:other", "t3_thread_send_attachments", input);
      expect(failureOf(refused)).toMatchObject({ code: "invalid_request" });
      expect(yield* fs.readDirectory(b.attachmentsDir)).toEqual([]);
    }),
  ).pipe(Effect.provide(attachmentHost)),
);

it.effect(
  "a linked attachment send discards the first remote upload when the next file is missing",
  () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { a, b } = yield* setupLinked();
        const fs = yield* FileSystem.FileSystem;
        const first = yield* stage(a);
        const second = yield* stage(a);
        yield* fs.remove(`${a.attachmentsDir}/${second.attachments[0]!.id}.bundle`);
        const result = yield* a.call(sender, "t3_thread_send_attachments", {
          ...first,
          attachments: [...first.attachments, ...second.attachments],
        });
        expect(failureOf(result)).toMatchObject({
          message: expect.stringContaining("pending upload was not found"),
        });
        expect(yield* fs.readDirectory(b.attachmentsDir)).toEqual([]);
        expect(yield* fs.readDirectory(a.attachmentsDir)).toEqual([
          `${first.attachments[0]!.id}.bundle`,
        ]);
      }),
    ).pipe(Effect.provide(attachmentHost)),
);

it.live("a linked attachment send streams a file at the agent size limit", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const { a, b } = yield* setupLinked();
      const fs = yield* FileSystem.FileSystem;
      const input = yield* stage(a, sender, PROVIDER_SEND_TURN_MAX_FILE_BYTES);
      const sent = yield* a.call(sender, "t3_thread_send_attachments", input);
      expect(failureOf(sent)).toBeUndefined();
      const stored = yield* fs.readDirectory(b.attachmentsDir);
      expect(stored).toHaveLength(1);
      expect(Number((yield* fs.stat(`${b.attachmentsDir}/${stored[0]}`)).size)).toBe(
        PROVIDER_SEND_TURN_MAX_FILE_BYTES,
      );
    }),
  ).pipe(Effect.provide(attachmentHost)),
);

it.effect("a linked attachment send reports an unlinked environment and keeps the source", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const a = yield* makeLaptop;
      const fs = yield* FileSystem.FileSystem;
      const input = yield* stage(a);
      const result = yield* a.call(sender, "t3_thread_send_attachments", input);
      expect(failureOf(result)).toMatchObject({
        code: "invalid_request",
        message: expect.stringContaining("not linked"),
      });
      expect(yield* fs.readDirectory(a.attachmentsDir)).toEqual([
        `${input.attachments[0]!.id}.bundle`,
      ]);
    }),
  ).pipe(Effect.provide(attachmentHost)),
);

it.effect("a linked attachment send names the missing receiver on an older peer", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const b = yield* servePeer(box, Layer.empty);
      const a = yield* makeLaptop;
      yield* linkTo(a.links, b, "full-access");
      const result = yield* a.call(sender, "t3_thread_send_attachments", yield* stage(a));
      expect(failureOf(result)).toMatchObject({
        message: expect.stringContaining("Update T3 Code"),
      });
    }),
  ).pipe(Effect.provide(attachmentHost)),
);

const layerTest = AssetSigner.layer.pipe(
  Layer.provideMerge(ServerSecretStore.layer),
  Layer.provideMerge(ServerConfig.layerTest(process.cwd(), { prefix: "t3-attachment-upload-" })),
  Layer.provideMerge(
    DocumentText.layer.pipe(
      Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
    ),
  ),
);

const uploadInput = {
  name: "screenshot.png",
  mimeType: "image/png",
  sizeBytes: 6,
} as const;

it.effect("removes a signed upload interrupted halfway through the body", () =>
  Effect.gen(function* () {
    const config = yield* ServerConfig.ServerConfig;
    const fs = yield* FileSystem.FileSystem;
    const issued = yield* issueAttachmentUploadUrl(uploadInput);
    const token = issued.relativeUrl.slice(`${ATTACHMENT_UPLOAD_ROUTE_PREFIX}/`.length);
    const claims = yield* validateAttachmentUploadToken(token);
    if (!claims) throw new Error("Expected valid upload claims.");
    const halfway = yield* Deferred.make<void>();
    const body = Stream.make(new Uint8Array(uploadInput.sizeBytes / 2)).pipe(
      Stream.concat(
        Stream.fromEffect(Deferred.succeed(halfway, undefined)).pipe(
          Stream.flatMap(() => Stream.never),
        ),
      ),
    );
    const upload = yield* storeAttachmentUpload(claims, body).pipe(Effect.forkChild);
    yield* Deferred.await(halfway);
    yield* Fiber.interrupt(upload);
    expect(yield* fs.readDirectory(config.attachmentsDir)).toEqual([]);
  }).pipe(Effect.provide(layerTest)),
);
