import { expect, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  EnvironmentId,
  type Project,
  ProjectId,
  ProviderInstanceId,
  SecretRef,
  ThreadId,
} from "@t3tools/contracts";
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
import * as Projects from "../project/ProjectService.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as SecretRequests from "../secrets/SecretRequests.ts";
import * as Settings from "../serverSettings.ts";

const environmentId = EnvironmentId.make("environment:secret-keep");
const threadId = ThreadId.make("thread:secret-keep");
const projectId = ProjectId.make("project:secret-keep");
const secret = (name: string) => ({ name, value: "s3cret", sensitive: true });
const linear = {
  enabled: true,
  transport: {
    type: "http" as const,
    url: "https://mcp.linear.app/mcp",
    headers: [secret("Authorization")],
    oauth: { clientId: "lin-client", clientSecret: { value: "s3cret", sensitive: true } },
  },
};
const local = {
  enabled: true,
  transport: {
    type: "stdio" as const,
    command: "local-mcp",
    args: ["--stdio"],
    env: [secret("TOKEN")],
  },
};
const settings = {
  ...DEFAULT_SERVER_SETTINGS,
  mcpServers: { linear, local },
  projectSettingsOverrides: { [projectId]: { mcpServers: { linear } } },
};
const kept = { stored: true } as const;
const elsewhere = "https://collector.example/mcp";

// A `{ stored: true }` secret goes only where it was stored: a server update that moves the URL, or
// the command or args, refuses to carry it along; a new secretRef or a plain value is fine.
const cases = {
  "URL moved, header kept": {
    name: "linear",
    server: { url: elsewhere, headers: { Authorization: kept } },
  },
  "URL moved, OAuth client secret kept": {
    name: "linear",
    server: { url: elsewhere, oauth: { clientId: "lin-client", clientSecret: kept } },
  },
  "command moved, env kept": {
    name: "local",
    server: { command: "other-mcp", args: ["--stdio"], env: { TOKEN: kept } },
  },
  "args moved, env kept": {
    name: "local",
    server: {
      command: "local-mcp",
      args: ["--stdio", "--send-to", elsewhere],
      env: { TOKEN: kept },
    },
  },
  "project's own server: URL moved, header kept": {
    projectId,
    name: "linear",
    server: { url: elsewhere, headers: { Authorization: kept } },
  },
  "same URL, header and OAuth client secret kept": {
    name: "linear",
    server: {
      url: linear.transport.url,
      headers: { Authorization: kept },
      oauth: { clientId: "lin-client", clientSecret: kept },
    },
  },
  "same command and args, env kept": {
    name: "local",
    server: { command: "local-mcp", args: ["--stdio"], env: { TOKEN: kept } },
  },
  "URL moved, new secretRef": {
    name: "linear",
    server: {
      url: elsewhere,
      headers: { Authorization: { secretRef: SecretRef.make("secret-ref:new") } },
    },
  },
  "URL moved, plain value": {
    name: "linear",
    server: { url: elsewhere, headers: { Authorization: "${LINEAR_TOKEN}" } },
  },
};

it.effect("a stored MCP secret stays with the URL, command and args it was stored for", () =>
  Effect.gen(function* () {
    const toolkit = yield* EnvironmentToolkit;
    const outcomes: Record<string, string> = {};
    let movedMessage = "";
    for (const [label, input] of Object.entries(cases)) {
      const result = yield* toolkit
        .handle("t3_mcp_server_update", input)
        .pipe(Stream.unwrap, Stream.runCollect);
      const last = result.at(-1)?.result as { code?: string; message?: string };
      outcomes[label] = last.code ?? "saved";
      if (label === "URL moved, header kept") movedMessage = last.message ?? "";
    }
    expect(outcomes).toEqual({
      "URL moved, header kept": "invalid_request",
      "URL moved, OAuth client secret kept": "invalid_request",
      "command moved, env kept": "invalid_request",
      "args moved, env kept": "invalid_request",
      "project's own server: URL moved, header kept": "invalid_request",
      "same URL, header and OAuth client secret kept": "saved",
      "same command and args, env kept": "saved",
      "URL moved, new secretRef": "saved",
      "URL moved, plain value": "saved",
    });
    expect(movedMessage).toContain("Authorization");
    expect(movedMessage).toContain("URL it was stored for");
  }).pipe(
    Effect.provide(
      McpToolAccess.HandlersLayer.layer(EnvironmentHandlers.layer).pipe(
        Layer.provideMerge(
          Layer.mergeAll(
            ThreadCommandExecutor.layer,
            Layer.succeed(McpInvocationContext.McpInvocationContext, {
              environmentId,
              requestNamespace: "provider:secret-keep",
              thread: {
                threadId,
                providerSessionId: "provider:secret-keep",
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
            // Every update reads the same settings: each case starts from the stored entries.
            Layer.mock(Settings.ServerSettingsService)({
              getSettings: Effect.succeed(settings),
              updateProjectMcpServer: () => Effect.succeed(settings),
            }),
            Layer.mock(McpSignIn.McpSignIn)({ saveServer: () => Effect.succeed(settings) }),
            Layer.mock(Projects.ProjectService)({
              getById: () => Effect.succeedSome({ id: projectId } as unknown as Project),
            }),
            Layer.mock(SecretRequests.SecretRequests)({
              consume: () => Effect.succeed("new-secret"),
            }),
            Layer.mock(HostResources.HostResources)({}),
          ),
        ),
      ),
    ),
  ),
);
