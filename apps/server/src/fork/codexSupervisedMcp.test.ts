// Fork (issue 3229): in Supervised, Codex asks before every tool of every tool server, whatever the
// server says about itself. The fake decides as Codex 0.180 does: from the config a thread was
// loaded with, never from a later one. The real Codex ran the same keys on Linux, Mac and Windows.
import { CodexSettings, EnvironmentId, ProviderSessionId, ThreadId } from "@t3tools/contracts";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import type { ProviderAdapterRuntimePolicy } from "@t3tools/provider-core/server/ProviderAdapter";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as AdapterHarness from "@t3tools/provider-testing/adapterHarness";
import { assert, describe, it } from "@effect/vitest";
import * as Digest from "effect/crypto/Digest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";

import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import { ServerConfig } from "../config.ts";
import * as CodexAdapter from "../orchestration-v2/Adapters/CodexAdapter.ts";
import { CODEX_DEFAULT_INSTANCE_ID } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import { makeFakeCodexClient } from "../orchestration-v2/Adapters/CodexFakeClient.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as CodexSampleUsage from "../usage/CodexSampleUsage.ts";

type Table = Record<string, unknown>;
type Mode = Partial<ProviderAdapterRuntimePolicy>;
const SUPERVISED: Mode = { runtimeMode: "approval-required" };
const FULL: Mode = { runtimeMode: "full-access" };
const DEFAULT_CODEX_SETTINGS = Schema.decodeSync(CodexSettings)({});
const modelSelection = { instanceId: CODEX_DEFAULT_INSTANCE_ID, model: "gpt-5.4" };
const layerTest = Layer.merge(AdapterHarness.testLayer(), ServerSettings.layerTest());

const isTable = (value: unknown): value is Table =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const at = (value: unknown, ...keys: ReadonlyArray<string>): unknown =>
  keys.reduce<unknown>((found, key) => (isTable(found) ? found[key] : undefined), value);
const join = (under: unknown, over: unknown): unknown =>
  isTable(under) && isTable(over)
    ? Object.fromEntries(
        [...new Set([...Object.keys(under), ...Object.keys(over)])].map((key) => [
          key,
          key in over ? join(under[key], over[key]) : under[key],
        ]),
      )
    : over;
/** Codex's config with a thread's dotted keys over it. */
const layered = (config: Table, sent: Table) =>
  Object.entries(sent).reduce<unknown>(
    (all, [key, value]) =>
      join(
        all,
        key.split(".").reduceRight<unknown>((inner, part) => ({ [part]: inner }), value),
      ),
    config,
  );

interface Plugin {
  readonly id: string;
  readonly server: string;
  /** What the plugin's own file says. */
  readonly entry?: Table;
}

/** A T3 adapter on a fake Codex that has the given config, plugins and version. */
const open = Effect.fn("codexSupervisedMcp.test.open")(function* (options: {
  readonly config?: Table;
  readonly plugins?: ReadonlyArray<Plugin>;
  readonly apps?: boolean;
  readonly extra?: ReadonlyArray<string>;
  readonly version?: string;
  readonly t3Servers?: boolean;
  readonly mode: Mode;
}) {
  const codex = {
    config: options.config ?? {},
    plugins: options.plugins ?? [],
    listing: true,
  };
  /** Each loaded thread's config; a thread keeps it until it is unsubscribed and resumed. */
  const loaded = new Map<string, unknown>();
  const unwatched = new Set<string>();
  const turns: Array<string> = [];
  const withTurns = new Set<string>();
  const param = (params: unknown, key: string) => String(at(params, key));
  const fake = yield* makeFakeCodexClient({
    userAgent: `T3 Code/${options.version ?? "0.180.0"} (Linux)`,
    onRequest: (method, params, _controller, fallback) => {
      const sent = (at(params, "config") ?? {}) as Table;
      const id = param(params, "threadId");
      switch (method) {
        case "config/read":
          return Effect.succeed({ config: codex.config, origins: {} });
        case "thread/start":
          return fallback().pipe(
            Effect.tap((response) =>
              Effect.sync(() =>
                loaded.set(String(at(response, "thread", "id")), layered(codex.config, sent)),
              ),
            ),
          );
        case "thread/unsubscribe":
          unwatched.add(id);
          return Effect.succeed({ status: "unsubscribed" });
        case "thread/resume":
          assert.isTrue(
            !unwatched.has(id) || withTurns.has(id),
            "Codex cannot resume a thread without a turn",
          );
          if (unwatched.delete(id) || !loaded.has(id)) loaded.set(id, layered(codex.config, sent));
          return fallback();
        case "turn/start":
          turns.push(id);
          withTurns.add(id);
          return fallback();
        case "mcpServerStatus/list": {
          const config = loaded.get(id);
          const row = (name: string, pluginId: string | null, enabled = true) => ({
            name,
            pluginId,
            runtimeStatus: enabled ? "connected" : "disabled",
            tools: { hit: {} },
          });
          return codex.listing
            ? Effect.succeed({
                data: [
                  ...Object.entries((at(config, "mcp_servers") ?? {}) as Table).map(
                    ([name, server]) => row(name, null, at(server, "enabled") !== false),
                  ),
                  ...codex.plugins.map(({ id: plugin, server }) => row(server, plugin)),
                  ...(options.apps ? [row("codex_apps", null)] : []),
                  ...(options.extra ?? []).map((name) => row(name, null)),
                ],
                nextCursor: null,
              })
            : Effect.succeed({ data: [], nextCursor: "again" });
        }
        default:
          return fallback();
      }
    },
  });
  const threadId = ThreadId.make("thread-codex-supervised");
  const providerSessionId = ProviderSessionId.make("session-codex-supervised");
  if (options.t3Servers) {
    yield* (yield* McpProviderSessions.McpProviderSessions).set({
      environmentId: EnvironmentId.make("environment-codex-supervised"),
      threadId,
      providerSessionId,
      providerInstanceId: CODEX_DEFAULT_INSTANCE_ID,
      endpoint: "http://127.0.0.1:43123/mcp",
      authorizationHeader: "Bearer made-up",
      browserToolsAvailable: true,
      tools: {
        servers: [
          { name: "added", transport: { type: "stdio", command: "node", args: [], env: [] } },
        ],
        disabledSkills: [],
        disabledAgentMcpServers: [],
        fingerprint: "a",
      },
    });
  }
  const serverConfig = yield* ProviderReplayHarness.makeReplayServerConfig(
    "fork-codex-supervised",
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
    threadId,
    providerSessionId,
    modelSelection,
    runtimePolicy: { cwd: "/workspace", ...options.mode },
    promptSuggestions: Effect.succeed(false),
    backgroundCompaction: Effect.succeed(false),
  });
  const thread = yield* harness.ensureThread({
    threadId,
    modelSelection,
    runtimePolicy: { cwd: "/workspace", ...options.mode },
  });
  /** Whether Codex asks before `hit`, a tool whose server says it only reads, in the last turn. */
  const asks = (server: string) => {
    const config = loaded.get(turns.at(-1)!);
    const plugin = codex.plugins.find((entry) => entry.server === server);
    const entry =
      server === "codex_apps"
        ? join(at(config, "apps", "_default"), at(config, "apps", "calendar") ?? {})
        : plugin === undefined
          ? at(config, "mcp_servers", server)
          : join(plugin.entry ?? {}, at(config, "plugins", plugin.id, "mcp_servers", server) ?? {});
    return (
      (at(entry, "tools", "hit", "approval_mode") ?? at(entry, "default_tools_approval_mode")) ===
      "prompt"
    );
  };
  const sent = (method: string) =>
    fake.controller.requests().filter((request) => request.method === method);
  return { codex, thread, turns, asks, sent, unload: () => loaded.clear() };
});

const ASK_KEY = /approval_mode/;
const lab = { command: "node" };

describe("Codex tool servers in Supervised (fork issue 3229)", () => {
  it.effect("asks before every server's tools, whoever set the server up", () =>
    Effect.gen(function* () {
      const loose = {
        default_tools_approval_mode: "approve",
        tools: { hit: { approval_mode: "approve" } },
      };
      const { thread, asks, turns, sent } = yield* open({
        mode: SUPERVISED,
        t3Servers: true,
        apps: true,
        config: {
          mcp_servers: {
            mine: lab,
            project: { ...lab, ...loose },
            added: { ...lab, ...loose },
            off: { ...lab, enabled: false },
          },
          apps: { calendar: loose },
        },
        plugins: [{ id: "sample@market", server: "plug", entry: loose }],
      });
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      for (const server of ["mine", "project", "added", "plug", "codex_apps"]) {
        assert.isTrue(asks(server), server);
      }
      // T3's own tools say truthfully which ones only read, so those stay without a question.
      assert.isFalse(asks("t3-code"));
      assert.isFalse(asks("t3-code-direct"));
      const config = at(sent("thread/start").at(-1)!.params, "config") as Table;
      // A switched-off server stays off, and nothing is set up that Codex did not have.
      assert.isUndefined(config["mcp_servers.off.enabled"]);
      assert.deepEqual(at(config["mcp_servers.added"], "command"), "node");
      // The plugin's server was not known at first, and a thread without a turn cannot load again.
      assert.equal(sent("thread/start").length, 2);
      assert.equal(sent("thread/resume").length, 0);
      assert.equal(turns.length, 1);
    }).pipe(Effect.scoped, Effect.provide(layerTest)),
  );

  it.effect("loads the thread again when it enters or leaves Supervised, and only then", () =>
    Effect.gen(function* () {
      const { thread, asks, sent } = yield* open({
        mode: FULL,
        config: { mcp_servers: { mine: lab } },
      });
      const resumes = () => sent("thread/resume").length;
      for (const runtimeMode of ["full-access", "auto-accept-edits", "auto"] as const) {
        yield* thread.turn("Go.", { runtimePolicy: { runtimeMode } });
        assert.isFalse(asks("mine"), runtimeMode);
      }
      // A policy set by hand keeps what it says.
      yield* thread.turn("Go.", { runtimePolicy: { ...SUPERVISED, approvalPolicy: "on-request" } });
      assert.isFalse(asks("mine"));
      assert.equal(resumes(), 0);
      assert.equal(sent("mcpServerStatus/list").length, 0);
      assert.notMatch(JSON.stringify(sent("thread/start")), ASK_KEY);

      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      assert.isTrue(asks("mine"));
      assert.equal(resumes(), 1);

      yield* thread.turn("Go.", { runtimePolicy: FULL });
      yield* thread.turn("Go.", { runtimePolicy: FULL });
      assert.isFalse(asks("mine"));
      assert.equal(resumes(), 2);
      assert.notMatch(JSON.stringify(sent("thread/resume").at(-1)), ASK_KEY);
    }).pipe(Effect.scoped, Effect.provide(layerTest)),
  );

  it.effect("reaches a server added between turns, and keeps asking after a resume", () =>
    Effect.gen(function* () {
      const { codex, thread, asks, sent, unload } = yield* open({ mode: SUPERVISED });
      // Without servers nothing is loaded again, in this mode or the next.
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      yield* thread.turn("Go.", { runtimePolicy: FULL });
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      assert.equal(sent("thread/resume").length, 0);

      codex.plugins = [{ id: "sample@market", server: "plug" }];
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      assert.isTrue(asks("plug"));
      assert.equal(sent("thread/resume").length, 1);

      // Codex dropped the idle thread, and its config has a new server.
      codex.config = { mcp_servers: { mine: lab } };
      unload();
      yield* thread.resume({ runtimePolicy: SUPERVISED });
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      assert.isTrue(asks("mine"));
      assert.isTrue(asks("plug"));
    }).pipe(Effect.scoped, Effect.provide(layerTest)),
  );

  it.effect.each([
    { why: "the Codex version is too old", version: "0.140.0", says: /Update Codex.*/ },
    { why: "no key reaches the server", extra: ["ghost"], says: /\(ghost\)/ },
    { why: "Codex does not list the servers", listing: false, says: /did not list/ },
  ])("starts no turn when $why", ({ version, extra, listing, says }) =>
    Effect.gen(function* () {
      const { codex, thread, turns, asks } = yield* open({
        mode: FULL,
        ...(version === undefined ? {} : { version }),
        ...(extra === undefined ? {} : { extra }),
        config: { mcp_servers: { mine: lab } },
      });
      yield* thread.turn("Go.", { runtimePolicy: FULL });
      codex.listing = listing ?? true;
      const error = yield* thread.turn("Go.", { runtimePolicy: SUPERVISED }).pipe(Effect.flip);
      assert.match(JSON.stringify(error), says);
      assert.equal(turns.length, 1);
      // Another mode still runs as it did.
      codex.listing = true;
      yield* thread.turn("Go.", { runtimePolicy: FULL });
      assert.isFalse(asks("mine"));
    }).pipe(Effect.scoped, Effect.provide(layerTest)),
  );

  it.effect("runs on an older Codex that has no tool servers", () =>
    Effect.gen(function* () {
      const { thread, turns, sent } = yield* open({ mode: SUPERVISED, version: "0.140.0" });
      yield* thread.turn("Go.", { runtimePolicy: SUPERVISED });
      assert.equal(turns.length, 1);
      assert.notMatch(JSON.stringify(sent("thread/start")), ASK_KEY);
    }).pipe(Effect.scoped, Effect.provide(layerTest)),
  );
});
