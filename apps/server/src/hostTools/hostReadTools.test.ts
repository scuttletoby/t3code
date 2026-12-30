// oxlint-disable effecttsgo/node-builtin-import -- the tests make real temp folders for the reader to open.
/**
 * Fork (host tools, issue 885): the Stage 1 read tools through the real toolkit, in process. The agent machine
 * forwards a call only as its hostTools setting allows; the computer reads only a linked call, only under its own read
 * policy file. Paths are real temp folders (the reader opens handles through /proc, so this runs on Linux).
 */
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";

import * as ServerConfig from "../config.ts";
import { LaneStore } from "../fork/lanes/LaneStore.ts";
import * as ForkToolsTestkit from "../mcp/toolkits/waits/forkTools.testkit.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../mcp/McpToolAccess.testkit.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../peer/RemoteDelegation.ts";
import { Playtest } from "../playtest/PlaytestLayer.ts";
import { ProjectService } from "../project/ProjectService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { Waits } from "../waits/WaitWorker.ts";
import { activityLineHash, appendHostActivity, HOST_ACTIVITY_LOG_FILE } from "./hostActivityLog.ts";
import { HOST_READ_POLICY_FILE, hostReadSetup, type HostReadMachine } from "./hostReadTools.ts";
import { nodeHostPathFs, resolveHostPath } from "./hostPath.ts";
import { decide, isSecretPath } from "./hostPolicy.ts";
import { makeNodeHostReadFs } from "./hostRead.ts";
import { BackgroundPolicy } from "../background/BackgroundPolicy.ts";
import { SessionStore } from "../auth/SessionStore.ts";

const HERE = EnvironmentId.make("environment-agent-machine");
const PC = EnvironmentId.make("environment-owners-pc");
const CALLER = ThreadId.make("thread:host-caller");
const PROJECT = ProjectId.make("project:mcp-test");

const threadScope: McpInvocationContext.McpInvocationScope = {
  environmentId: HERE,
  requestNamespace: "host-tools-session",
  thread: {
    threadId: CALLER,
    providerSessionId: "host-tools-session",
    providerInstanceId: ProviderInstanceId.make("codex"),
  },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
};

/** The same call as it reaches the computer: a linked machine's client, no thread here. */
const linkedScope: McpInvocationContext.McpInvocationScope = {
  ...threadScope,
  environmentId: PC,
  thread: undefined,
  client: { sessionId: "link-1", label: "Agent machine", access: "read-only", linked: true },
};

const mcpClient = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "host-tools", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "host-tools", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const toolsLayer = (settings: object, forwarded: Array<unknown>) =>
  ForkToolsTestkit.layer.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        Layer.succeed(
          ThreadManagement.ThreadManagementService,
          ThreadManagement.ThreadManagementService.of({
            getThreadShell: (threadId: ThreadId) =>
              Effect.succeed(McpToolAccessTestkit.liveThreadShell(threadId)),
          } as unknown as ThreadManagement.ThreadManagementService["Service"]),
        ),
        Layer.mock(PeerForwarding.PeerForwarding)({
          call: (_scope, _tool, environmentId, params) => {
            forwarded.push({ environmentId, params });
            return Effect.fail(
              new OrchestratorMcpFailure({ code: "orchestration_error", message: "sent there" }),
            ) as never;
          },
        }),
        // The other fork tools' services; these tests never call them.
        Layer.mock(Waits)({}),
        Layer.mock(RemoteDelegation.RemoteDelegation)({}),
        Layer.mock(Playtest)({ filePath: "unused" }),
        Layer.mock(ProjectService)({}),
        Layer.mock(ProviderRegistry.ProviderRegistry)({}),
        Layer.mock(LaneStore)({}),
        Layer.mock(BackgroundPolicy)({}),
        Layer.mock(SessionStore)({ cookieName: "unused", legacyCookieName: undefined }),
        ServerSettingsService.layerTest(settings),
        ServerConfig.layerTest(process.cwd(), { prefix: "t3-host-read-tools-" }).pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );

const callTool = (
  scope: McpInvocationContext.McpInvocationScope,
  name: string,
  args: Record<string, unknown>,
) =>
  Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    return yield* server
      .callTool({ name, arguments: args })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
        Effect.provideService(McpSchema.McpServerClient, mcpClient),
      );
  });

/** A declared failure's message (its content is the failure as JSON). */
const text = (result: McpSchema.CallToolResult): string => {
  const first = result.content[0] as { readonly text?: string } | undefined;
  return (JSON.parse(first?.text ?? "{}") as { readonly message?: string }).message ?? "";
};

/** A folder with a notes file and a secret beside it. */
const files = () => {
  const root = NodeFS.realpathSync(
    NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "host-read-")),
  );
  NodeFS.writeFileSync(NodePath.join(root, "notes.txt"), "hello from the pc\n");
  NodeFS.writeFileSync(NodePath.join(root, ".env"), "TOKEN=x\n");
  return { root };
};

describe("host read tools: the agent machine forwards only as hostTools allows", () => {
  it.effect.each([
    {
      why: "computer on, project allowed",
      hostTools: { computers: {}, projects: [PROJECT] },
      answer: "sent there",
    },
    {
      why: "no project allowed (the default)",
      hostTools: { computers: {}, projects: [] },
      answer: `T3 refused "host_read": project ${PROJECT} may not use host tools`,
    },
    {
      why: "computer off",
      hostTools: { computers: { [PC]: "off" }, projects: [PROJECT] },
      answer: `T3 refused "host_read": host tools are off for computer ${PC}`,
    },
  ])("$why", ({ hostTools, answer }) => {
    const forwarded: Array<unknown> = [];
    return Effect.gen(function* () {
      const result = yield* callTool(threadScope, "host_read", {
        environmentId: PC,
        path: "/etc/hostname",
      });
      expect(result.isError).toBe(true);
      expect(forwarded).toHaveLength(answer === "sent there" ? 1 : 0);
      expect(text(result)).toContain(answer);
    }).pipe(Effect.provide(toolsLayer({ hostTools }, forwarded)));
  });
});

describe("host read tools: the computer reads a linked call under its own read policy", () => {
  it.effect.each([
    { platform: "linux", reason: "this computer has no read policy" },
    { platform: "win32", reason: "cannot yet verify which file it opens on Windows" },
    { platform: "darwin", reason: "cannot yet verify which file it opens on macOS" },
  ] as const)("no policy file on $platform: $reason", ({ platform, reason }) =>
    Effect.gen(function* () {
      const result = yield* callTool(linkedScope, "host_stat", { path: "/tmp" });
      expect(result.isError).toBe(true);
      expect(text(result)).toContain(reason);
    }).pipe(
      Effect.provide(toolsLayer({}, [])),
      Effect.provideService(HostProcess.Platform, platform),
    ),
  );

  it.effect(
    "a policy in place: reads, lists with the secret by name only, refuses the secret",
    () =>
      Effect.gen(function* () {
        const { root } = files();
        const config = yield* ServerConfig.ServerConfig;
        // Reaching T3's own folder too: it stays refused (below).
        const policy = JSON.stringify({ reach: [root, config.baseDir] });
        const file = NodePath.join(config.stateDir, HOST_READ_POLICY_FILE);
        NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
        NodeFS.writeFileSync(file, policy);

        const read = yield* callTool(linkedScope, "host_read", {
          path: NodePath.join(root, "notes.txt"),
        });
        expect(read.isError).not.toBe(true);
        expect(read.structuredContent).toMatchObject({
          ok: true,
          text: "hello from the pc\n",
          truncated: false,
        });

        const listed = yield* callTool(linkedScope, "host_list", { path: root });
        expect(listed.structuredContent).toMatchObject({
          ok: true,
          entries: [
            { name: ".env", secret: true },
            { name: "notes.txt", kind: "file" },
          ],
        });

        const secret = yield* callTool(linkedScope, "host_read", {
          path: NodePath.join(root, ".env"),
        });
        expect(secret.structuredContent).toMatchObject({ ok: false, kind: "secret" });

        const own = yield* callTool(linkedScope, "host_read", { path: file });
        expect(own.structuredContent).toMatchObject({ ok: false, kind: "secret" });
      }).pipe(Effect.provide(toolsLayer({}, []))),
  );
});

/** The computer's activity log as lines, each parsed. */
const logLines = (file: string) =>
  NodeFS.readFileSync(file, "utf8")
    .split("\n")
    .filter((line) => line !== "");

describe("host read tools: the computer's activity log, no log no action", () => {
  const withPolicy = Effect.gen(function* () {
    const { root } = files();
    const config = yield* ServerConfig.ServerConfig;
    const policyFile = NodePath.join(config.stateDir, HOST_READ_POLICY_FILE);
    NodeFS.mkdirSync(NodePath.dirname(policyFile), { recursive: true });
    NodeFS.writeFileSync(policyFile, JSON.stringify({ reach: [root] }));
    return { root, log: NodePath.join(config.stateDir, HOST_ACTIVITY_LOG_FILE) };
  });

  it.effect(
    "a call is a line before and one after, chained, with the caller and never the content",
    () =>
      Effect.gen(function* () {
        const { root, log } = yield* withPolicy;
        const read = yield* callTool(linkedScope, "host_read", {
          path: NodePath.join(root, "notes.txt"),
        });
        expect(read.structuredContent).toMatchObject({ ok: true });
        const lines = logLines(log);
        expect(lines).toHaveLength(2);
        const [start, end] = lines.map((line) => JSON.parse(line) as Record<string, unknown>);
        expect(start).toMatchObject({
          phase: "start",
          tool: "host_read",
          path: NodePath.join(root, "notes.txt"),
          link: "link-1",
          prev: null,
        });
        expect(end).toMatchObject({ phase: "end", call: start!.call, answer: "ok", bytes: 18 });
        expect(end!.prev).toBe(activityLineHash(lines[0]!));
        expect(NodeFS.readFileSync(log, "utf8")).not.toContain("hello from the pc");
      }).pipe(Effect.provide(toolsLayer({}, []))),
  );

  it.effect("an activity log that cannot be written: the call is refused and nothing is read", () =>
    Effect.gen(function* () {
      const { root, log } = yield* withPolicy;
      NodeFS.mkdirSync(log, { recursive: true });
      const read = yield* callTool(linkedScope, "host_read", {
        path: NodePath.join(root, "notes.txt"),
      });
      expect(read.isError).toBe(true);
      expect(text(read)).toContain("activity log");
      expect(JSON.stringify(read)).not.toContain("hello from the pc");
    }).pipe(Effect.provide(toolsLayer({}, []))),
  );

  it("runs again on an old log: the chain goes on, a half-written last line is ended first", async () => {
    const { root } = files();
    const log = NodePath.join(root, "host-tools", "activity.jsonl");
    NodeFS.mkdirSync(NodePath.dirname(log));
    const old = JSON.stringify({ phase: "start", prev: null });
    NodeFS.writeFileSync(log, `${old}\n{"phase":"en`);
    await appendHostActivity(log, { phase: "start" });
    const lines = logLines(log);
    expect(lines).toHaveLength(3);
    expect(JSON.parse(lines[2]!)).toEqual({
      phase: "start",
      afterHalfLine: true,
      prev: activityLineHash('{"phase":"en'),
    });
  });

  it("a full log is rotated: the newest older files are kept, the chain goes across", async () => {
    const { root } = files();
    const log = NodePath.join(root, "activity.jsonl");
    for (let n = 0; n < 5; n++) await appendHostActivity(log, { n }, { maxBytes: 40, keep: 2 });
    expect(NodeFS.existsSync(`${log}.3`)).toBe(false);
    const older = logLines(`${log}.1`);
    const [first] = logLines(log);
    expect(JSON.parse(first!)).toMatchObject({ n: 4, prev: activityLineHash(older.at(-1)!) });
    expect(JSON.parse(logLines(`${log}.2`)[0]!)).toMatchObject({ n: 2 });
  });
});

const machine = (policy: string | undefined): HostReadMachine => ({
  platform: "linux",
  home: NodeFS.realpathSync(NodeOS.homedir()),
  t3Paths: [],
  databasePath: "/state/statev2.sqlite",
  pathFs: nodeHostPathFs,
  // No test opens a file with it, so the architecture does not matter.
  readFs: makeNodeHostReadFs(nodeHostPathFs, "linux", "x64"),
  policyPath: "/state/host-tools/read-policy.json",
  policyText: () => Promise.resolve(policy),
  activityLogPath: "/state/host-tools/activity.jsonl",
});

describe("host read tools: T3's own folder is never read, whatever the policy reaches", () => {
  // `home` and `t3` are under one temp root, which the policy reaches whole.
  it.each([
    { where: "in the profile", home: "me", t3: "me/.t3", typed: "me/.t3" },
    { where: "outside the profile", home: "me", t3: "srv/t3", typed: "srv/t3" },
    { where: "outside, configured through a link", home: "me", t3: "link", typed: "srv/t3" },
  ])("$where", async ({ home, t3, typed }) => {
    const { root } = files();
    const at = (...names: ReadonlyArray<string>) => NodePath.join(root, ...names);
    NodeFS.mkdirSync(at(home));
    NodeFS.mkdirSync(at(typed, "userdata", "secrets"), { recursive: true });
    NodeFS.writeFileSync(at(typed, "userdata", "secrets", "server-signing-key.bin"), "k");
    NodeFS.writeFileSync(at(typed, "userdata", "statev2.sqlite"), "db");
    if (t3 !== typed) NodeFS.symlinkSync(at(typed), at(t3));

    const setup = await hostReadSetup({
      ...machine(JSON.stringify({ reach: [root], granted: [at(typed)] })),
      home: at(home),
      t3Paths: [at(t3)],
    });
    if ("off" in setup) throw new Error(setup.off);
    const { policy, context } = setup;
    const decided = async (path: string) => {
      const resolved = await resolveHostPath(path, { platform: "linux", fs: nodeHostPathFs });
      if (!resolved.ok) throw new Error(resolved.reason);
      // The one check for a read, and the one a listing of the folder above marks its entry with.
      const decision = decide({ op: "read", path: resolved }, policy, context);
      return [decision.ok ? "ok" : decision.kind, isSecretPath(resolved, policy, context)];
    };
    for (const name of [
      "",
      "userdata",
      "userdata/secrets/server-signing-key.bin",
      "userdata/statev2.sqlite",
    ]) {
      expect(await decided(at(typed, name))).toEqual(["secret", true]);
    }
    expect(await decided(at("notes.txt"))).toEqual(["ok", false]);
    expect(await decided(at(`${typed}-notes`))).toEqual(["ok", false]);
  });
});

describe("host read tools: a T3 database that is a link to another folder", () => {
  it("the files SQLite keeps beside the real file are never read, one beside them is", async () => {
    const { root } = files();
    const at = (...names: ReadonlyArray<string>) => NodePath.join(root, ...names);
    NodeFS.mkdirSync(at("t3"));
    NodeFS.mkdirSync(at("disk"));
    for (const name of ["db", "db-wal", "db-shm", "notes"])
      NodeFS.writeFileSync(at("disk", name), "x");
    NodeFS.symlinkSync(at("disk", "db"), at("t3", "db"));
    const setup = await hostReadSetup({
      ...machine(JSON.stringify({ reach: [root] })),
      t3Paths: [at("t3"), at("t3", "db")],
      databasePath: at("t3", "db"),
    });
    if ("off" in setup) throw new Error(setup.off);
    const decided = async (name: string) => {
      const path = await resolveHostPath(at("disk", name), {
        platform: "linux",
        fs: nodeHostPathFs,
      });
      if (!path.ok) throw new Error(path.reason);
      const decision = decide({ op: "read", path }, setup.policy, setup.context);
      return decision.ok ? "ok" : decision.kind;
    };
    for (const name of ["db", "db-wal", "db-shm"]) expect(await decided(name)).toBe("secret");
    expect(await decided("notes")).toBe("ok");
  });
});

describe("host read tools: a read policy that cannot be used turns them off, never reads as empty", () => {
  it.each([
    { policy: undefined, off: "has no read policy" },
    { policy: "{", off: "is not JSON" },
    { policy: '{"reach":[],"everything":true}', off: "unknown keys: everything" },
    { policy: '{"reach":["notes"]}', off: "reach path" },
    { policy: '{"reach":"/"}', off: "reach is not a list of paths" },
    { policy: '{"reach":["/"],"extraSecretPatterns":[7]}', off: "cannot be used" },
    { policy: '{"reach":["/"],"extraSecretPatterns":null}', off: "cannot be used" },
    { policy: '{"reach":["/"],"granted":null}', off: "granted is not a list of paths" },
    { policy: "", off: "is not JSON" },
    { policy: "null", off: "is not a policy object" },
    { policy: "false", off: "is not a policy object" },
    { policy: "0", off: "is not a policy object" },
    { policy: "[]", off: "is not a policy object" },
    { policy: '["/"]', off: "is not a policy object" },
    { policy: '""', off: "is not a policy object" },
    { policy: '"/home/me/Documents"', off: "is not a policy object" },
    { policy: "{}", off: "reach is not a list of paths" },
    { policy: '{"reach":null}', off: "reach is not a list of paths" },
    { policy: '{"reach":[]}', off: "allows no folder" },
    { policy: '{"reach":[],"granted":[],"extraSecretPatterns":[]}', off: "allows no folder" },
    { policy: '{"reach":["/no-such-folder-here/Documents"]}', off: "no folder its read policy" },
  ])("$policy: $off", async ({ policy, off }) => {
    const setup = await hostReadSetup(machine(policy));
    expect("off" in setup && setup.off).toContain(off);
  });

  it("a system host tools do not know is off", async () => {
    const setup = await hostReadSetup({ ...machine("{}"), platform: "aix" });
    expect("off" in setup && setup.off).toContain("(aix) is not one host tools know");
  });
});
