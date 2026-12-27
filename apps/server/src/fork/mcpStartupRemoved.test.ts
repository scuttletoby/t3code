// Fork (issue 2101): a failed server removed from Codex's own config leaves "Needs attention" at
// the next thread start, while one still configured stays.
import { ProviderSessionId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { CodexSettings } from "@t3tools/contracts/settings";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as AdapterHarness from "@t3tools/provider-testing/adapterHarness";
import { assert, describe, it } from "@effect/vitest";
import * as Digest from "effect/crypto/Digest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import { ServerConfig } from "../config.ts";
import * as CodexAdapter from "../orchestration-v2/Adapters/CodexAdapter.ts";
import { CODEX_DEFAULT_INSTANCE_ID } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import { makeFakeCodexClient } from "../orchestration-v2/Adapters/CodexFakeClient.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as CodexSampleUsage from "../usage/CodexSampleUsage.ts";

const DEFAULT_CODEX_SETTINGS = Schema.decodeSync(CodexSettings)({});
const layerAdapterTest = Layer.merge(AdapterHarness.testLayer(), ServerSettings.layerTest());
const modelSelection = { instanceId: CODEX_DEFAULT_INSTANCE_ID, model: "gpt-5.4" };
const runtimePolicy = ProviderAdapter.ProviderAdapterRuntimePolicy.make({
  runtimeMode: "full-access",
  interactionMode: "default",
  cwd: "/workspace",
});

describe("Codex MCP startup failures (fork issue 2101)", () => {
  it.effect("drops an agent-config failure once a thread start no longer lists the server", () =>
    Effect.gen(function* () {
      let configured: Record<string, unknown> = { broken_mcp: { command: "broken" } };
      const fake = yield* makeFakeCodexClient({
        onRequest: (method, _params, _ctrl, fallback) =>
          method === "config/read"
            ? Effect.succeed({ config: { mcp_servers: configured }, origins: {} })
            : fallback(),
      });
      const serverConfig = yield* ProviderReplayHarness.makeReplayServerConfig(
        "fork-mcp-startup-removed",
      ).pipe(Effect.orDie);
      const adapter = yield* CodexAdapter.makeCodexAdapter({
        instanceId: CODEX_DEFAULT_INSTANCE_ID,
        settings: DEFAULT_CODEX_SETTINGS,
        environment: {},
        clientFactory: { open: () => Effect.succeed(fake.client) },
        digest: yield* Digest.Digest,
        fileSystem: yield* FileSystem.FileSystem,
        idAllocator: yield* IdAllocator.IdAllocatorV2,
        serverConfig,
        sampleUsage: yield* CodexSampleUsage.CodexSampleUsage.pipe(
          Effect.provide(CodexSampleUsage.layer),
          Effect.provideService(ServerConfig, serverConfig),
        ),
      });
      const harness = yield* AdapterHarness.open(adapter, {
        threadId: ThreadId.make("thread-fork-mcp-startup-removed"),
        providerSessionId: ProviderSessionId.make("provider-session-fork-mcp-startup-removed"),
        modelSelection,
        runtimePolicy,
        promptSuggestions: Effect.succeed(false),
        backgroundCompaction: Effect.succeed(false),
      });
      const first = yield* harness.ensureThread({ modelSelection, runtimePolicy });
      const sessions = yield* McpProviderSessions.McpProviderSessions;
      yield* fake.controller.emitNotification("mcpServer/startupStatus/updated", {
        threadId: first.currentProviderThread().nativeThreadRef?.nativeId ?? "fake-codex-thread-1",
        name: "broken_mcp",
        status: "failed",
        error: "MCP client for `broken_mcp` failed to start",
        failureReason: null,
      });
      yield* sessions.startupFailureChanges.pipe(
        Stream.filter((failures) => failures.length === 1),
        Stream.runHead,
      );
      const names = Effect.map(sessions.startupFailures, (failures) =>
        failures.map(({ name, definedBy }) => [name, definedBy]),
      );
      assert.deepEqual(yield* names, [["broken_mcp", "agent"]]);

      // Still in the agent's config: the next thread start keeps the row.
      yield* harness.ensureThread({ modelSelection, runtimePolicy });
      assert.deepEqual(yield* names, [["broken_mcp", "agent"]]);

      // Removed from the agent's config: the next thread start clears it.
      configured = {};
      yield* harness.ensureThread({ modelSelection, runtimePolicy });
      assert.deepEqual(yield* names, []);
    }).pipe(Effect.scoped, Effect.provide(layerAdapterTest)),
  );
});
