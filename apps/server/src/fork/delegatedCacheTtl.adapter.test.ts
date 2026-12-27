import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { EnvironmentId, ProviderSessionId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ClaudeSettings } from "@t3tools/contracts/settings";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import { makeTurnInput } from "../orchestration-v2/Adapters/AcpAdapter.testkit.ts";
import * as ClaudeAdapter from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import * as ServerSettingsService from "../serverSettings.ts";

const INSTANCE = ProviderInstanceId.make(ClaudeAdapter.CLAUDE_PROVIDER);
const MODEL = { instanceId: INSTANCE, model: "claude-sonnet-4-6" } satisfies ModelSelection;
const CLAUDE_SETTINGS = Schema.decodeSync(ClaudeSettings)({});
const POLICY = ProviderAdapter.ProviderAdapterRuntimePolicy.make({
  runtimeMode: "full-access",
  interactionMode: "default",
  cwd: "/workspace",
});
const REMOTE_PARENT = {
  environmentId: EnvironmentId.make("environment-delegated-cache-ttl-parent"),
  threadId: ThreadId.make("thread-delegated-cache-ttl-parent"),
  title: "Parent",
};

type Origin = "remote" | "mcp" | "root";

/** Starts one turn on a thread of the given origin; returns the env its query opened with. */
const openedEnv = (origin: Origin, environment: NodeJS.ProcessEnv) =>
  Effect.gen(function* () {
    let env: NodeJS.ProcessEnv | undefined;
    const adapter = yield* ClaudeAdapter.makeClaudeAdapter({
      instanceId: ClaudeAdapter.CLAUDE_DEFAULT_INSTANCE_ID,
      settings: CLAUDE_SETTINGS,
      environment,
      attachmentsDir: yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped(),
      fileSystem: yield* FileSystem.FileSystem,
      path: yield* Path.Path,
      random: yield* SecureRandom.SecureRandom,
      idAllocator: yield* IdAllocator.IdAllocatorV2,
      queryRunner: {
        allocateSessionId: Effect.succeed("native-thread-delegated-cache-ttl"),
        open: (input) =>
          Effect.gen(function* () {
            env = input.options.env;
            const messages = yield* Queue.unbounded<SDKMessage>();
            return {
              messages: Stream.fromQueue(messages),
              offer: () => Effect.void,
              setModel: () => Effect.void,
              applyFlagSettings: () => Effect.void,
              setPermissionMode: () => Effect.void,
              renameSession: () => Effect.void,
              backgroundTasks: () => Effect.succeed(false),
              mcpServerStatus: Effect.succeed([]),
              readMcpResource: () => Effect.die("unused"),
              mcpAuthenticate: () => Effect.die("unused"),
              mcpSubmitOAuthCallbackUrl: () => Effect.die("unused"),
              reconnectMcpServer: () => Effect.die("unused"),
              callMcpTool: () => Effect.die("unused"),
              listPermissionRules: Effect.die("unused"),
              stopTask: () => Effect.void,
              hasListeningServer: Effect.succeed(false),
              interrupt: Effect.void,
              close: Queue.shutdown(messages),
            };
          }),
        forkSession: () => Effect.die("unused"),
        subagentLaunchToolUseId: () => Effect.succeed(null),
        subagentModel: () => Effect.succeed(null),
        assertComplete: Effect.void,
      },
    });
    const threadId = ThreadId.make(`thread-delegated-cache-ttl-${origin}`);
    const runtime = yield* adapter.openSession({
      threadId,
      providerSessionId: ProviderSessionId.make("provider-session-delegated-cache-ttl"),
      modelSelection: MODEL,
      runtimePolicy: POLICY,
    });
    const providerThread = yield* runtime.ensureThread({
      threadId,
      modelSelection: MODEL,
      runtimePolicy: POLICY,
    });
    const base = makeTurnInput({
      threadId,
      providerThread,
      instanceId: INSTANCE,
      runtimePolicy: POLICY,
      now: yield* DateTime.now,
      modelSelection: MODEL,
    });
    yield* runtime.startTurn({
      ...base,
      appThread: {
        ...base.appThread,
        // MCP-launched root threads carry `delegatedFrom: null` at runtime.
        ...(origin === "remote" ? { delegatedFrom: REMOTE_PARENT } : {}),
        ...(origin === "mcp" ? { delegatedFrom: null as unknown as undefined } : {}),
      },
    });
    return env;
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(
        IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
        McpProviderSessions.layer,
        NodeServices.layer,
        NodeCrypto.layer,
        ServerSettingsService.layerTest({}),
      ),
    ),
  );

describe("remote delegates follow subagentPromptCacheTtl", () => {
  it.effect.each([
    ["remote", "5m"],
    ["mcp", undefined],
    ["root", undefined],
  ] as const)("a %s thread opens with the cache TTL %s", ([origin, expected]) =>
    Effect.gen(function* () {
      const env = yield* openedEnv(origin, { CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL: "5m" });
      assert.equal(env?.CLAUDE_CODE_PROMPT_CACHE_TTL, expected);
      assert.equal(env?.CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL, "5m");
    }),
  );

  it.effect("keeps an explicit CLAUDE_CODE_PROMPT_CACHE_TTL from the instance", () =>
    Effect.gen(function* () {
      const env = yield* openedEnv("remote", {
        CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL: "5m",
        CLAUDE_CODE_PROMPT_CACHE_TTL: "1h",
      });
      assert.equal(env?.CLAUDE_CODE_PROMPT_CACHE_TTL, "1h");
    }),
  );
});
