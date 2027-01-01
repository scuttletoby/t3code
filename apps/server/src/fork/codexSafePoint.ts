/**
 * Fork: Codex's update barrier safe point (issue 886 B6): a PreToolUse hook in each T3 thread's
 * config calls T3's hidden tool, which waits while the barrier is up. Codex runs it before the call
 * starts and lets the call go on when it fails or times out, so it never blocks a call for good.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- Codex's trust hash: sha256 of fixed bytes.
import * as NodeCrypto from "node:crypto";

import type { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Schema from "effect/Schema";
import { McpSchema } from "effect/ai";

import { UPDATE_HOLD_MAX_AGE_MS } from "../workAdmission.ts";
import { waitAtSafePoint } from "./cleanPauseGate.ts";

/** T3's MCP tool the hook calls; hidden from every listing (mcpT3ToolRule.ts). */
export const CODEX_SAFE_POINT_TOOL = "update_barrier_safe_point";

// Past the barrier's own limit, as it lifts itself by then; Codex's default is 600 s.
const HOOK_TIMEOUT_SECONDS = Math.ceil(UPDATE_HOLD_MAX_AGE_MS / 1000) + 300;

/**
 * Codex runs a hook from a thread's config (its session flags layer) only when that layer trusts
 * it by this key and the sha256 of the hook's JSON with sorted keys (codex-rs hooks discovery.rs
 * `hook_hash`, config fingerprint.rs). Windows roots the layer's synthetic path at `C:\`.
 */
const hookKey = (platform: NodeJS.Platform) =>
  platform === "win32"
    ? "C:\\<session-flags>\\config.toml:pre_tool_use:0:0"
    : "/<session-flags>/config.toml:pre_tool_use:0:0";

const sortedJson = (value: unknown): string =>
  Array.isArray(value)
    ? `[${value.map(sortedJson).join(",")}]`
    : typeof value === "object" && value !== null
      ? `{${Object.keys(value)
          .toSorted()
          .map((key) => `${JSON.stringify(key)}:${sortedJson(Reflect.get(value, key))}`)
          .join(",")}}`
      : JSON.stringify(value);

/** The handler as Codex normalizes it for its hash: unset options are left out. */
const handlerFor = (server: string, loadId: string) => ({
  type: "mcp_tool",
  server,
  tool: CODEX_SAFE_POINT_TOOL,
  input: { loadId },
  timeout: HOOK_TIMEOUT_SECONDS,
});

/** Codex hashes the full hook configuration, including its input. */
const codexSafePointHookHash = (server: string, loadId: string) =>
  `sha256:${NodeCrypto.createHash("sha256")
    .update(
      sortedJson({ event_name: "pre_tool_use", matcher: "*", hooks: [handlerFor(server, loadId)] }),
    )
    .digest("hex")}`;

/**
 * T3's server entry the hook calls: `t3-code`, as `t3-code-direct` enables only its own few tools.
 * Codex ends a call to a server at the lower of the hook's timeout and the server's
 * `tool_timeout_sec` (codex-mcp connection_manager.rs), so that one goes past the hook's too.
 */
const SERVER = "t3-code";
const SERVER_KEY = `mcp_servers.${SERVER}`;

/**
 * The per-thread config that gives a thread the hook, trusted, over the thread load's own `config`;
 * `undefined` when the load does not carry T3's server, so nothing could answer the hook.
 */
export const codexSafePointConfig = (
  config: Readonly<Record<string, unknown>>,
  platform: NodeJS.Platform,
  loadId: string,
): Readonly<Record<string, unknown>> | undefined => {
  const server = config[SERVER_KEY];
  if (typeof server !== "object" || server === null || Array.isArray(server)) return undefined;
  const timeout = Reflect.get(server, "tool_timeout_sec");
  return {
    [SERVER_KEY]: {
      ...server,
      tool_timeout_sec: Math.max(typeof timeout === "number" ? timeout : 0, HOOK_TIMEOUT_SECONDS),
    },
    "hooks.PreToolUse": [{ matcher: "*", hooks: [handlerFor(SERVER, loadId)] }],
    "hooks.state": {
      [hookKey(platform)]: { trusted_hash: codexSafePointHookHash(SERVER, loadId) },
    },
  };
};

// A restart can reload the same native thread with different hooks. Only the current
// load can prove its hook, and only for the native thread returned by that load.
interface CodexLoad {
  readonly client: symbol;
  readonly loadId: string;
  readonly nativeId: string;
  readonly closed: AbortController;
  readonly generation: number;
  proven: boolean;
}
const loads = new Map<string, CodexLoad>();
const MAX_THREADS = 4096;
let generation = 0;

const remove = (threadId: string) => {
  const prior = loads.get(threadId);
  loads.delete(threadId);
  prior?.closed.abort();
};

export const currentCodexLoad = (threadId: ThreadId, client: symbol, nativeId: string) => {
  const load = loads.get(threadId);
  return load?.client === client && load.nativeId === nativeId ? load : undefined;
};

export const closeCodexLoad = (threadId: ThreadId, expected: CodexLoad | undefined) => {
  if (expected && loads.get(threadId) === expected) remove(threadId);
};

/** Prepare the config without displacing a working hook on a failed request. */
export const beginCodexLoad = (threadId: ThreadId, client: symbol) => {
  const attempt = ++generation;
  const loadId = NodeCrypto.randomUUID();
  return {
    loadId,
    loaded(nativeId: string, hooked = true) {
      if ((loads.get(threadId)?.generation ?? 0) > attempt) return;
      remove(threadId);
      if (!hooked) return;
      loads.set(threadId, {
        client,
        loadId,
        nativeId,
        generation: attempt,
        closed: new AbortController(),
        proven: false,
      });
      for (const oldest of loads.keys()) {
        if (loads.size <= MAX_THREADS) break;
        remove(oldest);
      }
    },
  };
};

export const forgetCodexClient = (client: symbol) => {
  for (const [threadId, load] of loads) {
    if (load.client === client) remove(threadId);
  }
};

export const codexHasSafePoint = (threadId: string, nativeId: string | undefined) => {
  const current = loads.get(threadId);
  return nativeId !== undefined && current?.nativeId === nativeId && current.proven;
};

/** Empty: Codex reads the hook's answer as hook output, and an empty one lets the call go on. */
export const SafePointToolResult = Schema.Struct({});

/**
 * The thread Codex says it runs this hook for: it writes `_meta.threadId` itself, from the session
 * that owns the hook, over anything the config gave (codex-rs core hook_mcp_executor.rs).
 */
export const invokingCodexThread = Effect.gen(function* () {
  const client = Option.getOrUndefined(yield* Effect.serviceOption(McpSchema.McpServerClient));
  const request = Option.getOrUndefined(yield* Effect.serviceOption(McpSchema.McpRequestContext));
  // A session's request context keeps the metadata of its initialize, not of this call.
  const metadata = client === undefined ? request?.requestMetadata : client.requestMetadata;
  const id = Predicate.hasProperty(metadata, "threadId") ? metadata.threadId : undefined;
  return typeof id === "string" ? id : undefined;
});

/**
 * Holds the hook while the barrier is up. The call has no turn item yet (Codex starts it after the
 * hook), so only the thread is held: the supervisor takes no progress sample of it.
 */
export const safePointCall = Effect.fn("codexSafePoint.call")(function* <E, R>(
  caller: Effect.Effect<ThreadId, E, R>,
  loadId: string,
  // Codex's own id for the thread whose hook this is. The T3 caller and the hook's input cannot
  // tell: a native child inherits both.
  invokingNativeId: string | undefined,
) {
  const threadId = yield* caller;
  const current = loads.get(threadId);
  // An ambiguous or stale call must be able to finish: its turn (or native
  // background row) already prevents the stop, so waiting for lift deadlocks.
  if (!current || current.loadId !== loadId || current.nativeId !== invokingNativeId) return {};
  current.proven = true;
  // A stop of the turn ends the hook's call, and its signal ends the wait.
  yield* Effect.promise((signal) =>
    waitAtSafePoint({ threadId, nativeIds: [] }, AbortSignal.any([signal, current.closed.signal])),
  );
  return {};
});
