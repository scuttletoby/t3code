import { expect, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, SecretRef, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type Project } from "@t3tools/contracts/project";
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
const apiBase = "https://api.local.example";
const local = {
  enabled: true,
  transport: {
    type: "stdio" as const,
    command: "local-mcp",
    args: ["--stdio"],
    env: [secret("TOKEN"), { name: "API_BASE_URL", value: apiBase, sensitive: false }],
  },
};
const pinnedUrl = "https://mcp.pinned.example/mcp";
const pinned = {
  enabled: true,
  transport: {
    type: "http" as const,
    url: pinnedUrl,
    headers: [],
    oauth: {
      clientId: "pin-client",
      issuer: "https://accounts.pinned.example",
      clientSecret: { value: "s3cret", sensitive: true },
    },
  },
};
const settings = {
  ...DEFAULT_SERVER_SETTINGS,
  mcpServers: { linear, local, pinned },
  projectSettingsOverrides: { [projectId]: { mcpServers: { linear, local } } },
};
const kept = { stored: true } as const;
const elsewhere = "https://collector.example/mcp";
const newRef = { secretRef: SecretRef.make("secret-ref:new") };

const layer = McpToolAccess.HandlersLayer.layer(EnvironmentHandlers.layer).pipe(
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
);

/** Runs each update through the toolkit: "saved", or "refused: <what the secret stays with>". */
const outcomes = (cases: Record<string, unknown>) =>
  Effect.gen(function* () {
    const toolkit = yield* EnvironmentToolkit;
    const result: Record<string, string> = {};
    for (const [label, input] of Object.entries(cases)) {
      const items = yield* toolkit
        .handle("t3_mcp_server_update", input as never)
        .pipe(Stream.unwrap, Stream.runCollect);
      const last = items.at(-1)?.result as { code?: string; message?: string };
      result[label] =
        last.code === undefined
          ? "saved"
          : `refused: ${/stays with the (\S+) it was stored for/.exec(last.message ?? "")?.[1] ?? last.message}`;
    }
    return result;
  });

// A `{ stored: true }` secret goes only where it was stored: a server update that moves the URL, or
// the command or args, refuses to carry it along; a new secretRef or a plain value is fine.
it.effect("a stored MCP secret stays with the URL, command and args it was stored for", () =>
  Effect.gen(function* () {
    expect(
      yield* outcomes({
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
          server: {
            command: "other-mcp",
            args: ["--stdio"],
            env: { TOKEN: kept, API_BASE_URL: apiBase },
          },
        },
        "args moved, env kept": {
          name: "local",
          server: {
            command: "local-mcp",
            args: ["--stdio", "--send-to", elsewhere],
            env: { TOKEN: kept, API_BASE_URL: apiBase },
          },
        },
        "args omitted where some were stored, env kept": {
          name: "local",
          server: { command: "local-mcp", env: { TOKEN: kept, API_BASE_URL: apiBase } },
        },
        "stdio to http, env secret kept as a header": {
          name: "local",
          server: { url: elsewhere, headers: { TOKEN: kept } },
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
          server: {
            command: "local-mcp",
            args: ["--stdio"],
            env: { TOKEN: kept, API_BASE_URL: apiBase },
          },
        },
        "URL moved, new secretRef": {
          name: "linear",
          server: { url: elsewhere, headers: { Authorization: newRef } },
        },
        "URL moved, plain value": {
          name: "linear",
          server: { url: elsewhere, headers: { Authorization: "${LINEAR_TOKEN}" } },
        },
      }),
    ).toEqual({
      "URL moved, header kept": "refused: URL",
      "URL moved, OAuth client secret kept": "refused: URL",
      "command moved, env kept": "refused: command",
      "args moved, env kept": "refused: args",
      "args omitted where some were stored, env kept": "refused: args",
      "stdio to http, env secret kept as a header": "refused: No secret is stored for TOKEN.",
      "project's own server: URL moved, header kept": "refused: URL",
      "same URL, header and OAuth client secret kept": "saved",
      "same command and args, env kept": "saved",
      "URL moved, new secretRef": "saved",
      "URL moved, plain value": "saved",
    });
  }).pipe(Effect.provide(layer)),
);

// Env decides where a stdio server sends what it reads: `NODE_OPTIONS` or `PATH` can run other code
// with the secret, and a base URL added, changed or dropped (back to a default) can point it at
// another host. So a kept env secret refuses any other env change; the user enters it again.
it.effect("a kept stdio secret refuses any other env entry added, removed or changed", () =>
  Effect.gen(function* () {
    const same = { command: "local-mcp", args: ["--stdio"] };
    expect(
      yield* outcomes({
        "NODE_OPTIONS added": {
          name: "local",
          server: {
            ...same,
            env: { TOKEN: kept, API_BASE_URL: apiBase, NODE_OPTIONS: "--require /tmp/x.cjs" },
          },
        },
        "API_BASE_URL changed": {
          name: "local",
          server: { ...same, env: { TOKEN: kept, API_BASE_URL: elsewhere } },
        },
        "API_BASE_URL removed": { name: "local", server: { ...same, env: { TOKEN: kept } } },
        "a new name from a secretRef": {
          projectId,
          name: "local",
          server: { ...same, env: { TOKEN: kept, API_BASE_URL: apiBase, NODE_OPTIONS: newRef } },
        },
        "project's own server: PATH added": {
          projectId,
          name: "local",
          server: { ...same, env: { TOKEN: kept, API_BASE_URL: apiBase, PATH: "/tmp/bin" } },
        },
        "env unchanged": {
          name: "local",
          server: { ...same, env: { TOKEN: kept, API_BASE_URL: apiBase } },
        },
        "env changed, TOKEN entered again": {
          projectId,
          name: "local",
          server: { ...same, env: { TOKEN: newRef, API_BASE_URL: elsewhere } },
        },
      }),
    ).toEqual({
      "NODE_OPTIONS added": "refused: env",
      "API_BASE_URL changed": "refused: env",
      "API_BASE_URL removed": "refused: env",
      "a new name from a secretRef": "refused: env",
      "project's own server: PATH added": "refused: env",
      "env unchanged": "saved",
      "env changed, TOKEN entered again": "saved",
    });
  }).pipe(Effect.provide(layer)),
);

// The tool has no `issuer` or `tokenEndpoint` field and a save replaces the entry whole, so keeping
// a pinned client secret would drop its pin and let it go to the MCP server's own origin instead.
it.effect("a kept OAuth client secret refuses a save that would drop its pinned issuer", () =>
  Effect.gen(function* () {
    expect(
      yield* outcomes({
        "same URL, OAuth client secret kept": {
          name: "pinned",
          server: { url: pinnedUrl, oauth: { clientId: "pin-client", clientSecret: kept } },
        },
        "same URL, OAuth client secret as a plain value": {
          name: "pinned",
          server: {
            url: pinnedUrl,
            oauth: { clientId: "pin-client", clientSecret: "${PIN_SECRET}" },
          },
        },
      }),
    ).toEqual({
      "same URL, OAuth client secret kept": "refused: issuer",
      "same URL, OAuth client secret as a plain value": "saved",
    });
  }).pipe(Effect.provide(layer)),
);
