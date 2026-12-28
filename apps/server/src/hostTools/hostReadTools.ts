// oxlint-disable effecttsgo/node-builtin-import -- the computer's read policy file and home folder come from node:fs and node:os.
// Fork only (host tools, issue 885, design docs/fork/host-tools.md §9): the wiring of Stage 1's read tools `host_read`,
// `host_stat` and `host_list`. Each takes a linked computer's `environmentId`; upstream's forwarding sends the call
// there. Two sides check it:
// - the agent machine, before it forwards (`checkHostToolsForwarded`, from the fork's forwarding hook): its person-only
//   `hostTools` setting (that computer on, the calling thread's project allowed);
// - the computer (`hostReadToolCall`): only a call that came over a link, and only while the computer's own read policy
//   file exists and reads; then the reader core (hostRead.ts) resolves, decides and reads.
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import {
  OrchestratorMcpEnvironmentTarget,
  OrchestratorMcpFailure,
} from "@t3tools/contracts/orchestratorMcp";
import { hostToolsAccess } from "@t3tools/contracts/settings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import * as ServerConfig from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { loadCaller } from "../mcp/threadAccess.ts";
import * as ServerSettings from "../serverSettings.ts";
import { appendHostActivity, HOST_ACTIVITY_LOG_FILE } from "./hostActivityLog.ts";
import {
  type HostPathFs,
  type HostPathKeys,
  type HostPlatform,
  nodeHostPathFs,
  resolveHostPath,
} from "./hostPath.ts";
import { type HostReadContext, type HostReadPolicy, hostReadPolicyProblem } from "./hostPolicy.ts";
import {
  hostRead,
  type HostReadFs,
  type HostReadRequest,
  type HostReadResult,
  makeNodeHostReadFs,
} from "./hostRead.ts";

export const HOST_READ_TOOLS: ReadonlySet<string> = new Set([
  "host_read",
  "host_stat",
  "host_list",
]);

/**
 * `McpSchema.EnabledWhen` of the three tools: a thread (the T3 tool rule then asks its project, hostToolsVisibility.ts)
 * or a linked machine, the only callers the calls can serve. Any other outside client is not offered them.
 */
export const hostToolsCallersOnly = (): boolean =>
  McpInvocationContext.hiddenFromOutsideClients() || McpInvocationContext.linkedCallersOnly();

/** The computer's read policy, beside its other state; a person at the computer writes it, no host tool does. */
export const HOST_READ_POLICY_FILE = NodePath.join("host-tools", "read-policy.json");

const PathField = Schema.String.annotate({
  description:
    "An absolute path on that computer (its own form: C:\\Users\\me\\notes.txt on Windows). The computer's read policy decides.",
});

export const HostReadToolInput = Schema.Struct({
  environmentId: OrchestratorMcpEnvironmentTarget,
  path: PathField,
  offset: Schema.optional(
    Schema.Int.annotate({ description: "Byte to start at: a page's nextOffset. Default 0." }),
  ),
});

export const HostStatToolInput = Schema.Struct({
  environmentId: OrchestratorMcpEnvironmentTarget,
  path: PathField,
});

export const HostListToolInput = Schema.Struct({
  environmentId: OrchestratorMcpEnvironmentTarget,
  path: PathField,
  after: Schema.optional(Schema.String.annotate({ description: "The `next` of the page before." })),
});

const EntryKind = Schema.Literals(["file", "dir", "link", "other", "missing"]);

/** The reader's refusal, typed, so a later part can offer the owner's ask for an `ask` area. */
const Refused = Schema.Struct({
  ok: Schema.Literal(false),
  kind: Schema.String,
  reason: Schema.String,
  pattern: Schema.optional(Schema.String),
  area: Schema.optional(Schema.String),
});

export const HostReadToolResult = Schema.Union([
  Schema.Struct({
    ok: Schema.Literal(true),
    real: Schema.String,
    size: Schema.Number,
    modifiedMs: Schema.Number,
    offset: Schema.Number,
    /** The page as text when it is whole UTF-8, else as base64. */
    text: Schema.optional(Schema.String),
    base64: Schema.optional(Schema.String),
    truncated: Schema.Boolean,
    nextOffset: Schema.Number,
  }),
  Refused,
]);
export type HostReadToolResult = typeof HostReadToolResult.Type;

export const HostStatToolResult = Schema.Union([
  Schema.Struct({
    ok: Schema.Literal(true),
    real: Schema.String,
    kind: EntryKind,
    size: Schema.Number,
    modifiedMs: Schema.Number,
  }),
  Refused,
]);
export type HostStatToolResult = typeof HostStatToolResult.Type;

export const HostListToolResult = Schema.Union([
  Schema.Struct({
    ok: Schema.Literal(true),
    real: Schema.String,
    entries: Schema.Array(
      Schema.Struct({
        name: Schema.String,
        kind: Schema.optional(EntryKind),
        secret: Schema.optional(Schema.Literal(true)),
      }),
    ),
    total: Schema.Number,
    next: Schema.optional(Schema.String),
  }),
  Refused,
]);
export type HostListToolResult = typeof HostListToolResult.Type;

const denied = (message: string) =>
  new OrchestratorMcpFailure({ code: "capability_denied", message });

/**
 * The agent machine's check before a host tool call goes to `environmentId`: its `hostTools` setting (and, for a
 * later write tool, the outside input marks). Settings it cannot read refuse. A refusal sends nothing.
 */
export const checkHostToolsForwarded = Effect.fn("hostTools.checkForwarded")(function* (
  tool: string,
  environmentId: string | undefined,
) {
  if (!HOST_READ_TOOLS.has(tool) || environmentId === undefined) return;
  const service = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  const settings = Option.isNone(service)
    ? Option.none()
    : yield* service.value.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) {
    return yield* denied(
      `T3 refused "${tool}": this machine's settings cannot be read, so host tools stay off.`,
    );
  }
  const { caller } = yield* loadCaller();
  const access = hostToolsAccess(settings.value.hostTools, {
    environmentId,
    projectId: caller?.projectId,
    now: yield* Clock.currentTimeMillis,
    tool: "read",
    lineage: { threads: caller === undefined ? [] : [caller.id], complete: true },
    outsideInput: settings.value.hostToolsOutsideInput,
  });
  if (!access.ok) return yield* denied(`T3 refused "${tool}": ${access.reason}.`);
});

/** What the computer reads with; tests give their own file system and folders. */
export interface HostReadMachine {
  readonly platform: string;
  readonly home: string;
  /** T3's own folders and files (its base, state and secrets folders, this policy): never read. */
  readonly t3Paths: ReadonlyArray<string>;
  /** T3's database, one of `t3Paths`. */
  readonly databasePath: string;
  readonly pathFs: HostPathFs;
  readonly readFs: HostReadFs;
  /** The policy file's text, or undefined when there is none. */
  readonly policyText: () => Promise<string | undefined>;
  readonly policyPath: string;
  /** The computer's activity log (hostActivityLog.ts): a line before and after each call it answers. */
  readonly activityLogPath: string;
}

const nodeMachine = (
  config: ServerConfig.ServerConfig["Service"],
  platform: NodeJS.Platform,
  arch: NodeJS.Architecture,
): HostReadMachine => {
  const policyPath = NodePath.join(config.stateDir, HOST_READ_POLICY_FILE);
  const home = NodeOS.homedir();
  return {
    platform,
    home,
    // Each by itself, since any of them may be a link to another place. `.t3`: another T3 here may keep its own there.
    t3Paths: [
      config.baseDir,
      config.stateDir,
      config.secretsDir,
      config.dbPath,
      config.settingsPath,
      policyPath,
      NodePath.join(home, ".t3"),
    ],
    databasePath: config.dbPath,
    pathFs: nodeHostPathFs,
    readFs: makeNodeHostReadFs(nodeHostPathFs, platform, arch),
    policyPath,
    activityLogPath: NodePath.join(config.stateDir, HOST_ACTIVITY_LOG_FILE),
    policyText: () =>
      NodeFSP.readFile(policyPath, "utf8").catch((error: unknown) => {
        if ((error as { code?: unknown } | null)?.code === "ENOENT") return undefined;
        throw error;
      }),
  };
};

/** The files SQLite keeps beside its database's real file. */
const DATABASE_COMPANIONS = ["", "-wal", "-shm", "-journal"];

type Off = { readonly off: string };

const isHostPlatform = (platform: string): platform is HostPlatform =>
  platform === "linux" || platform === "darwin" || platform === "win32";

/**
 * The computer's policy and context, worked out anew on every call (no cache: an edit counts at once). Off, with the
 * reason, when there is no policy file, it is not a policy object, or it allows no folder that exists: never read as an
 * empty policy, which would still read most of the computer.
 */
export async function hostReadSetup(
  machine: HostReadMachine,
): Promise<{ readonly policy: HostReadPolicy; readonly context: HostReadContext } | Off> {
  const platform = machine.platform;
  if (!isHostPlatform(platform))
    return { off: `this computer's system (${platform}) is not one host tools know` };
  let text: string | undefined;
  try {
    text = await machine.policyText();
  } catch (error) {
    return { off: `its read policy ${machine.policyPath} cannot be read (${String(error)})` };
  }
  if (text === undefined) {
    if (!machine.readFs.confirmsHandles) {
      const system =
        platform === "win32" ? "Windows" : platform === "darwin" ? "macOS" : "this Linux system";
      return {
        off: `T3 cannot yet verify which file it opens on ${system}. Adding a read policy will not enable host reads`,
      };
    }
    return {
      off: `this computer has no read policy (${machine.policyPath}); a person at the computer writes it`,
    };
  }
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return { off: `its read policy ${machine.policyPath} is not JSON` };
  }
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return { off: `its read policy ${machine.policyPath} is not a policy object` };
  }
  const fields = raw as Record<string, unknown>;
  const keys = Object.keys(fields).filter(
    (key) => !["reach", "granted", "extraSecretPatterns"].includes(key),
  );
  if (keys.length > 0) return { off: `its read policy has unknown keys: ${keys.join(", ")}` };
  const resolved: Record<"reach" | "granted", Array<string>> = { reach: [], granted: [] };
  let exists = false;
  for (const field of ["reach", "granted"] as const) {
    // `reach` must be there; a field that is there must be a list (`null` is not "none").
    const roots = field === "granted" && fields[field] === undefined ? [] : fields[field];
    if (!Array.isArray(roots) || roots.some((root) => typeof root !== "string")) {
      return { off: `its read policy's ${field} is not a list of paths` };
    }
    for (const root of roots as ReadonlyArray<string>) {
      const at = await resolveHostPath(root, { platform, fs: machine.pathFs });
      if (!at.ok)
        return { off: `its read policy's ${field} path ${JSON.stringify(root)}: ${at.reason}` };
      resolved[field].push(at.compareKey);
      exists ||= at.missing === 0;
    }
  }
  if (resolved.reach.length + resolved.granted.length === 0) {
    return { off: `its read policy ${machine.policyPath} allows no folder` };
  }
  // A typing mistake in the only folder must not leave the rest of the computer readable.
  if (!exists) return { off: `no folder its read policy ${machine.policyPath} names exists` };
  const patterns = fields.extraSecretPatterns;
  const policy: HostReadPolicy = {
    reach: resolved.reach,
    granted: resolved.granted,
    extraSecretPatterns: (patterns === undefined ? [] : patterns) as ReadonlyArray<string>,
  };
  const problem = hostReadPolicyProblem(policy, platform);
  if (problem !== null) return { off: `its read policy cannot be used: ${problem}` };
  const home = await resolveHostPath(machine.home, { platform, fs: machine.pathFs });
  if (!home.ok)
    return { off: `the home folder ${machine.home} cannot be resolved: ${home.reason}` };
  const t3Paths: Array<HostPathKeys> = [];
  for (const path of machine.t3Paths) {
    const at = await resolveHostPath(path, { platform, fs: machine.pathFs });
    if (!at.ok) return { off: `T3's own folder ${path} cannot be resolved: ${at.reason}` };
    // The database may be a link to another folder: its companions are beside the real file, not the link.
    for (const end of path === machine.databasePath ? DATABASE_COMPANIONS : [""]) {
      t3Paths.push({ compareKey: at.compareKey + end, secretKey: at.secretKey + end });
    }
  }
  return {
    policy,
    context: {
      platform,
      home: { compareKey: home.compareKey, secretKey: home.secretKey },
      t3Paths,
    },
  };
}

/** An answer for another op than asked: never from the reader, refused rather than passed on. */
const otherOp = (op: string) =>
  ({ ok: false, kind: "io", reason: `the reader answered a ${op}, not what was asked` }) as const;

/** The reader's answer as `host_read`'s result: the page as text when it is whole UTF-8, else as base64. */
export const asReadResult = (result: HostReadResult): HostReadToolResult => {
  if (!result.ok) return result;
  if (result.op !== "read") return otherOp(result.op);
  return {
    ok: true,
    real: result.real,
    size: result.size,
    modifiedMs: result.modifiedMs,
    offset: result.offset,
    ...(result.text !== undefined
      ? { text: result.text }
      : { base64: Buffer.from(result.bytes).toString("base64") }),
    truncated: result.truncated,
    nextOffset: result.nextOffset,
  };
};

export const asStatResult = (result: HostReadResult): HostStatToolResult =>
  !result.ok || result.op === "stat" ? result : otherOp(result.op);

export const asListResult = (result: HostReadResult): HostListToolResult =>
  !result.ok || result.op === "list" ? result : otherOp(result.op);

/**
 * One host read tool, as the computer runs it. Only for a call that came over a link: on the agent machine a call
 * without `environmentId` lands here and is refused (host tools reach other computers; here an agent has its own
 * tools). `machine` is for tests.
 */
export const hostReadToolCall = Effect.fn("hostTools.call")(function* (
  tool: string,
  request: HostReadRequest,
  machine?: HostReadMachine,
) {
  const scope = yield* McpInvocationContext.McpInvocationContext;
  if (scope.client?.linked !== true) {
    return yield* denied(
      `"${tool}" reads a linked computer: name its environmentId (t3_environment_links lists them). On this machine use your own tools.`,
    );
  }
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  if (machine === undefined && Option.isNone(config)) {
    return yield* denied(
      "Host tools are off on this computer: it has no state folder for a read policy.",
    );
  }
  const here =
    machine ??
    nodeMachine(
      Option.getOrThrow(config),
      yield* HostProcess.Platform,
      yield* HostProcess.Architecture,
    );
  const setup = yield* Effect.promise(() => hostReadSetup(here));
  if ("off" in setup) return yield* denied(`Host tools are off on this computer: ${setup.off}.`);
  // The computer's own record of what a linked machine asked and got, never the content: a line before the read and
  // one after. A line that cannot be written refuses the call, also after the read (its answer is not sent).
  const call = NodeCrypto.randomUUID();
  const logged = Effect.fn("hostTools.activityLine")(function* (
    phase: "start" | "end",
    fields: Readonly<Record<string, unknown>>,
  ) {
    const at = DateTime.formatIso(yield* DateTime.now);
    const entry = { at, phase, call, tool, ...fields };
    yield* Effect.tryPromise({
      try: () => appendHostActivity(here.activityLogPath, entry),
      catch: (error) =>
        denied(
          `Host tools refused "${tool}" on this computer: its activity log ${here.activityLogPath} cannot be written (${String(error)}), and no call runs unlogged.`,
        ),
    }).pipe(
      Effect.tapError((failure) =>
        Effect.logWarning("host tools: refused a call, its activity log line failed", {
          tool,
          reason: failure.message,
        }),
      ),
    );
  });
  yield* logged("start", {
    path: request.path.slice(0, 1024),
    ...(request.op === "read" && request.offset !== undefined ? { offset: request.offset } : {}),
    ...(request.op === "list" && request.after !== undefined
      ? { after: request.after.slice(0, 1024) }
      : {}),
    link: scope.client.sessionId,
    linkLabel: scope.client.label,
    // As the linked machine says: which of its threads asked.
    senderEnvironmentId: scope.client.senderThread?.environmentId,
    senderThreadId: scope.client.senderThread?.threadId,
  });
  const result = yield* Effect.promise(() =>
    hostRead(request, { fs: here.readFs, policy: setup.policy, context: setup.context }),
  );
  yield* logged("end", {
    answer: result.ok ? "ok" : result.kind,
    ...(result.ok ? { real: result.real.slice(0, 1024) } : {}),
    ...(result.ok && result.op === "read" ? { bytes: result.bytes.byteLength } : {}),
    ...(result.ok && result.op === "list" ? { entries: result.entries.length } : {}),
  });
  return result;
});
