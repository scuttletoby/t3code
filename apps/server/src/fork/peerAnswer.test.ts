/**
 * Fork: a linked environment's answer is read as its toolkit wrote it. The box is a real peer on a
 * socket (PeerLinks.testkit.ts) that answers a start with the real tool's schema and account.
 */
import { NodeHttpServer } from "@effect/platform-node";
import { expect, it } from "@effect/vitest";
import {
  OrchestratorMcpFailure,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Schema from "effect/Schema";
import { Tool, Toolkit } from "effect/ai";

import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import {
  descriptorOf,
  layerLinkingEnvironment,
  linkTo,
  servePeer,
} from "../peer/PeerLinks.testkit.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import * as ProviderRegistryMock from "../provider/testUtils/providerRegistryMock.ts";
import { forkLaunchProvider } from "./remoteTaskProvider.ts";

const laptop = descriptorOf("environment-laptop", "Laptop");
const box = descriptorOf("environment-box", "Box");
const modelSelection = { instanceId: ProviderInstanceId.make("codex_2"), model: "gpt-5.4" };
const driver = ProviderDriverKind.make("codex");
const started = {
  threadId: ThreadId.make("thread:private"),
  projectId: ProjectId.make("project:box"),
  modelSelection,
  runId: null,
  status: null,
};

const launchAnswer = ProjectToolkit.tools.t3_thread_launch.successSchema;
const StartTools = Toolkit.make(
  Tool.make("t3_thread_launch", { success: launchAnswer, failure: OrchestratorMcpFailure }),
);

/** Links the box, whose account looks like `account`. Gives a start there, its answer read as `success`. */
const makeStart = <S extends Schema.Decoder<unknown>>(
  success: S,
  account: Pick<ServerProvider, "displayName" | "accentColor">,
  serverVersion = laptop.serverVersion,
) =>
  Effect.gen(function* () {
    const provider: ServerProvider = {
      ...account,
      instanceId: modelSelection.instanceId,
      driver,
      enabled: true,
      installed: true,
      version: "test",
      status: "ready",
      auth: { status: "authenticated" },
      checkedAt: "2026-09-13T00:00:00.000Z",
      models: [],
      slashCommands: [],
      skills: [],
    };
    const answer = forkLaunchProvider(modelSelection).pipe(
      Effect.map((looks) => ({ ...started, ...looks })),
      Effect.provide(ProviderRegistryMock.layer([provider])),
    );
    const served = yield* servePeer(
      { ...box, serverVersion },
      McpHttpServer.toolkitRegistration(
        StartTools,
        McpToolAccess.toLayer(StartTools, { t3_thread_launch: McpToolAccess.reads(() => answer) }),
      ),
    );
    const here = yield* layerLinkingEnvironment(laptop).pipe(Layer.build);
    yield* linkTo(Context.get(here, PeerLinks.PeerLinks), served, "full-access");
    return Context.get(here, PeerMcpClient.PeerMcpClient).call({
      environmentId: box.environmentId,
      tool: "t3_thread_launch",
      arguments: {},
      limits: { runtimeMode: "full-access", interactionMode: "default" },
      success,
    });
  });

it.effect.each([
  { account: "a name and a color", looks: { displayName: "Codex 2", accentColor: "#336699" } },
  { account: "no color", looks: { displayName: "Codex 2" } },
  { account: "neither a name nor a color", looks: {} },
])("a start on an account with $account is read", ({ looks }) =>
  Effect.scoped(
    Effect.gen(function* () {
      const start = yield* makeStart(launchAnswer, looks);
      expect(yield* start).toEqual({
        ...started,
        provider: { instanceId: modelSelection.instanceId, driver, ...looks },
      });
    }),
  ).pipe(Effect.provide(NodeHttpServer.layerTest)),
);

it.effect.each([
  { peer: "the same version", serverVersion: laptop.serverVersion, updates: false },
  { peer: "another version", serverVersion: "0.0.0-older", updates: true },
])(
  "an unreadable answer from $peer logs where it failed, never what it said",
  ({ serverVersion, updates }) => {
    const logged: Array<unknown> = [];
    const logger = Logger.make(({ message }) => void logged.push(message));
    return Effect.scoped(
      Effect.gen(function* () {
        const Other = Schema.Struct({ threadId: Schema.Number });
        const start = yield* makeStart(Other, {}, serverVersion);
        const failed = yield* Effect.flip(start);
        expect(failed.code).toBe("orchestration_error");
        expect(failed.message.includes("Update both environments")).toBe(updates);
        // The start ran there, so nobody is told to simply start it again.
        expect(failed.message).toMatch(/may still have run there/);
        expect(logged).toContainEqual([
          "peer-mcp.answer-unreadable",
          {
            environmentId: box.environmentId,
            tool: "t3_thread_launch",
            serverVersion: laptop.serverVersion,
            peerServerVersion: serverVersion,
            paths: ["threadId"],
          },
        ]);
        expect(JSON.stringify(logged)).not.toContain(started.threadId);
      }),
    ).pipe(
      Effect.provide(
        Layer.merge(NodeHttpServer.layerTest, Logger.layer([logger], { mergeWithExisting: false })),
      ),
    );
  },
);
