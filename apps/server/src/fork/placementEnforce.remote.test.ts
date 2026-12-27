/**
 * Fork (placement P8): enforce tries the next machine only on `slots_full` or `usage_pacing_hold`
 * from the machine asked, so that code must come back through upstream's remote path as the machine
 * gave it. Here the real link client, forwarding and remote delegation run over a faked link.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert, it } from "@effect/vitest";
import {
  type EnvironmentId,
  NodeId,
  ProjectId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestratorMcpDelegateTaskInput,
  OrchestratorMcpFailure,
} from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import * as Context from "effect/Context";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientResponse from "effect/http/HttpClientResponse";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { descriptorOf } from "../peer/PeerLinks.testkit.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import * as RemoteDelegation from "../peer/RemoteDelegation.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import * as PlacementEnforce from "./placementEnforce.ts";

const box = "environment-box" as EnvironmentId;
const parentThreadId = ThreadId.make("thread:parent");
const instanceId = ProviderInstanceId.make("codex");
const modelSelection = { instanceId, model: "gpt-5.4" };

const scope: McpInvocationContext.McpThreadInvocationScope = {
  environmentId: "environment-here" as EnvironmentId,
  requestNamespace: "provider-session:parent",
  thread: {
    threadId: parentThreadId,
    providerSessionId: "provider-session:parent",
    providerInstanceId: instanceId,
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 1,
};

type DelegateInput = Parameters<RemoteDelegation.RemoteDelegation["Service"]["delegate"]>[1];

const input = {
  task: "Build it on the box.",
  target: {
    environmentId: box,
    driverKind: "codex",
    model: "gpt-5.4",
    projectId: ProjectId.make("project:box"),
  },
  mode: "async",
  clientRequestId: "build-on-box",
} as OrchestratorMcpDelegateTaskInput as DelegateInput;

/** The box over the link: each tool call it is sent is answered by `answer`. */
const linkTo = (answer: (tool: string) => Response | undefined) =>
  HttpClient.make((request) =>
    Effect.sync(() => {
      const body = request.body._tag === "Uint8Array" ? request.body.body : undefined;
      const rpc: { readonly method?: string; readonly params?: { readonly name?: string } } =
        body === undefined ? {} : JSON.parse(new TextDecoder().decode(body));
      const headers = { "mcp-session-id": "session" };
      if (rpc.method === "initialize") return new Response("", { status: 200, headers });
      if (rpc.method !== "tools/call") return new Response("", { status: 202, headers });
      const tool = rpc.params?.name ?? "";
      return answer(tool) ?? new Response("", { status: 500, headers });
    }).pipe(Effect.map((response) => HttpClientResponse.fromWeb(request, response))),
  );

/** A tool's success as the box's MCP server answers it. */
const answeredThere = (value: unknown) =>
  new Response(
    JSON.stringify({ result: { content: [{ type: "text", text: JSON.stringify(value) }] } }),
    {
      status: 200,
      headers: { "mcp-session-id": "session" },
    },
  );

/** The box's providers: the same driver under its own instance id (as enforce sends a driver). */
const capabilitiesThere = () =>
  answeredThere({
    parentThreadId: null,
    inheritedProviderInstanceId: null,
    inheritedModel: null,
    runtimeMode: "full-access",
    interactionMode: "default",
    providers: [
      {
        providerInstanceId: "codex-box",
        driverKind: "codex",
        displayName: null,
        models: [{ id: "gpt-5.4" }],
        canRunChildTask: true,
        canRunCrossProviderChildTask: true,
        constraints: [],
      },
    ],
    features: {
      appOwnedSubagents: true,
      asyncPolling: true,
      cancellation: true,
      batchThreadCreation: true,
      threadManagement: true,
      incrementalThreadRead: true,
      scheduledTasks: true,
      maxBatchThreads: 20,
    },
  });

/** A refusal as the box's MCP server answers it: the failure, as JSON, marked as an error. */
const refusedThere = (code: string) =>
  new Response(
    JSON.stringify({
      result: {
        content: [{ type: "text", text: JSON.stringify({ code, message: `There: ${code}.` }) }],
        isError: true,
      },
    }),
    { status: 200, headers: { "mcp-session-id": "session" } },
  );

const link = {
  environmentId: box,
  label: "Build box",
  urls: ["https://box.example.test"],
  access: "full-access",
  linkedAt: DateTime.makeUnsafe(0),
  expiresAt: DateTime.makeUnsafe(Date.parse("2100-01-01T00:00:00.000Z")),
  lastReachedAt: null,
  lastError: null,
} as const;

/** Upstream's remote delegation, through the real forwarding and link client, to `http`. */
const remoteThrough = (http: HttpClient.HttpClient) =>
  Effect.gen(function* () {
    const links = Layer.mock(PeerLinks.PeerLinks)({
      disabled: undefined,
      get: () => Effect.succeedSome(link as never),
      resolve: () =>
        Effect.succeed({
          link,
          url: "https://box.example.test",
          token: "fixture",
          capabilities: [],
        } as never),
      recordOutcome: () => Effect.void,
      recordExpiry: () => Effect.void,
    });
    const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: () =>
        Effect.succeed({
          id: parentThreadId,
          title: "Parent",
          runtimeMode: "full-access",
          interactionMode: "default",
          deletedAt: null,
        } as never),
      getThreadRecords: () =>
        Effect.succeed({
          thread: {
            id: parentThreadId,
            title: "Parent",
            projectId: ProjectId.make("project:here"),
            modelSelection,
            runtimeMode: "full-access",
            interactionMode: "default",
            lineage: {
              parentThreadId: null,
              relationshipToParent: null,
              rootThreadId: parentThreadId,
            },
          },
          runs: [
            {
              id: RunId.make("run:parent"),
              status: "running",
              ordinal: 1,
              rootNodeId: NodeId.make("node:parent-root"),
              providerInstanceId: instanceId,
            },
          ],
          subagents: [],
        } as never),
      getThreadEventSequence: () => Effect.succeed(0) as never,
      hasReceipt: () => Effect.succeed(false),
      dispatch: () => Effect.die("nothing is recorded for a refused launch"),
    });
    const base = Layer.mergeAll(links, threads, NodeCrypto.layer);
    const context = yield* Layer.build(
      RemoteDelegation.layer.pipe(
        Layer.provide(PeerForwarding.layer),
        Layer.provide(PeerMcpClient.layer),
        Layer.provide(
          Layer.mergeAll(
            base,
            Layer.succeed(HttpClient.HttpClient, http),
            Layer.mock(ProjectionStore.ProjectionStoreV2)({}),
            Layer.mock(ProjectService.ProjectService)({}),
            Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
            Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({}),
            Layer.mock(ServerEnvironment.ServerEnvironment)({
              getEnvironmentId: Effect.succeed("environment-here" as EnvironmentId),
              getDescriptor: Effect.succeed(descriptorOf("environment-here", "Here")),
            }),
            Layer.mock(ServerSettingsService.ServerSettingsService)({
              getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
            }),
            Layer.succeed(SecureRandom.SecureRandom, {
              uuidV4: Effect.succeed("00000000-0000-4000-8000-000000000000"),
            } as never),
          ),
        ),
      ),
    );
    return Context.get(context, RemoteDelegation.RemoteDelegation);
  });

it.effect.each(["slots_full", "usage_pacing_hold"] as const)(
  "a launch the box refuses with %s comes back with that code, so the next machine is tried",
  (code) =>
    Effect.scoped(
      Effect.gen(function* () {
        const asked: Array<string> = [];
        const remote = yield* remoteThrough(
          linkTo((tool) => {
            asked.push(tool);
            if (tool === "orchestrator_capabilities") return capabilitiesThere();
            return tool === "t3_thread_launch" ? refusedThere(code) : undefined;
          }),
        );
        const refused = yield* Effect.flip(remote.delegate(scope, input));
        assert.instanceOf(refused, OrchestratorMcpFailure);
        assert.strictEqual(refused.code, code);
        assert.strictEqual(refused.message, `There: ${code}.`);
        assert.isTrue(PlacementEnforce.NEXT_CANDIDATE_CODES.has(refused.code));
        assert.deepStrictEqual(asked, ["orchestrator_capabilities", "t3_thread_launch"]);
      }),
    ),
);

it.effect("a launch whose link fails mid-call is not a refusal that moves on", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const remote = yield* remoteThrough(linkTo(() => undefined));
      const failed = yield* Effect.flip(remote.delegate(scope, input));
      assert.strictEqual(failed.code, "orchestration_error");
      assert.isFalse(PlacementEnforce.NEXT_CANDIDATE_CODES.has(failed.code));
    }),
  ),
);
