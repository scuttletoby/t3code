import { expect, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as Environment from "../environment/ServerEnvironment.ts";
import * as McpSignIn from "../mcpApps/McpSignIn.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import * as EnvironmentHandlers from "../mcp/toolkits/environment/handlers.ts";
import { EnvironmentToolkit } from "../mcp/toolkits/environment/tools.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as Settings from "../serverSettings.ts";

const environmentId = EnvironmentId.make("environment:preferences");
const threadId = ThreadId.make("thread:preferences");

// Fork: only a person may change what waits run and how many agents start. Extra keys an agent
// sends never reach the settings: the call is refused or the keys are dropped before
// `updateSettings`.
it.effect("a preferences update never writes waitFor, waitChecks or agentSlots", () =>
  Effect.gen(function* () {
    const patches: Array<unknown> = [];
    const layerDependencies = Layer.mergeAll(
      ThreadCommandExecutor.layer,
      Layer.succeed(McpInvocationContext.McpInvocationContext, {
        environmentId,
        requestNamespace: "provider:preferences",
        thread: {
          threadId,
          providerSessionId: "provider:preferences",
          providerInstanceId: ProviderInstanceId.make("codex"),
        },
        client: undefined,
        capabilities: new Set(["orchestration" as const]),
        issuedAt: 0,
      }),
      Layer.mock(ThreadManagement.ThreadManagementService)({
        getThreadShell: () => Effect.succeed(liveThreadShell(threadId)),
      }),
      Layer.mock(Environment.ServerEnvironment)({
        getDescriptor: Effect.succeed({
          environmentId,
          label: "Test",
          platform: { os: "linux", arch: "x64" },
          serverVersion: "0.0.0",
          capabilities: { repositoryIdentity: false },
        }),
      }),
      Layer.mock(Settings.ServerSettingsService)({
        getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
        updateSettings: (patch) =>
          Effect.sync(() => void patches.push(patch)).pipe(Effect.as(DEFAULT_SERVER_SETTINGS)),
      }),
      // Every environment tool now names the host sampler; a preferences update never reads it.
      Layer.mock(HostResources.HostResources)({}),
      // Environment tools now name the MCP sign-in service; these tests never sign in.
      Layer.mock(McpSignIn.McpSignIn)({}),
    );
    yield* Effect.gen(function* () {
      const toolkit = yield* EnvironmentToolkit;
      const result = yield* toolkit
        .handle("t3_environment_preferences_update", {
          newWorktreesStartFromOrigin: true,
          waitFor: { enabled: true },
          waitChecks: { pwn: { argv: ["/bin/sh", "-c", "id"] } },
          agentSlots: { enabled: false, maxPerMachine: 99 },
        } as never)
        .pipe(Stream.unwrap, Stream.runCollect);
      const text = JSON.stringify(patches);
      for (const key of ["waitFor", "waitChecks", "agentSlots", "/bin/sh"]) {
        expect(text).not.toContain(key);
      }
      // Either refused whole, or applied without the person-only keys.
      if (patches.length === 0) expect(result.at(-1)?.result).toHaveProperty("code");
    }).pipe(
      Effect.provide(
        McpToolAccess.HandlersLayer.layer(EnvironmentHandlers.layer).pipe(
          Layer.provideMerge(layerDependencies),
        ),
      ),
    );
  }),
);
