/**
 * Fork (issue 1510 S4): overseer threads on providers other than Claude, which get no env marker
 * (Codex shares one app-server) and no SDK hooks: `overseer-threads.json` names their role threads
 * and Codex sessions for agent-guards' overseer-guard, and T3's blocking waits are refused here.
 */
import {
  OrchestratorMcpFailure,
  type ServerSettings,
  type ThreadId,
  type ThreadRoles,
} from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";

import * as ServerConfig from "../config.ts";
import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import { codexSessions } from "./overseerCodexSessions.ts";
import { overseerWaitRefusal } from "./overseerThreads.ts";
import type { RoleQuestionRole } from "./roleQuestion.ts";

/** The file's name, in the folder of the server's server-runtime.json. */
export const OVERSEER_THREADS_FILE = "overseer-threads.json";

/** How often the file is checked against the roles and sessions; it is written only on a change. */
export const OVERSEER_THREADS_INTERVAL = Duration.seconds(2);

/** The provider whose sessions carry their role on the process and refuse waits in a hook. */
const CLAUDE_DRIVER = "claudeAgent";

/**
 * The role `threadId` holds by the pointers in `roles`, or `null`. Read by the pointer alone: the
 * file and the MCP check have only the thread id. A pointer to an archived or deleted thread names
 * a thread that runs no session, so it changes nothing.
 */
export function roleByPointer(
  roles: ThreadRoles | null | undefined,
  threadId: ThreadId,
  assistantEnabled: boolean,
): RoleQuestionRole | null {
  if (roles == null) return null;
  if (assistantEnabled && roles.assistant === threadId) return "assistant";
  return Object.values(roles.orchestrators ?? {}).includes(threadId) ? "orchestrator" : null;
}

const Contents = Schema.Struct({
  version: Schema.Literal(1),
  pid: Schema.Number,
  threads: Schema.Record(Schema.String, Schema.Literals(["assistant", "orchestrator"])),
  sessions: Schema.Record(Schema.String, Schema.String),
});
const encodeContents = Schema.encodeEffect(Schema.fromJsonString(Contents));

/** What the file holds: the role threads now, and the Codex sessions of those threads. */
export function overseerThreadsContents(
  settings: Pick<ServerSettings, "threadRoles" | "assistant"> | null,
  sessions: ReadonlyMap<string, ThreadId>,
  pid: number,
) {
  const threads: Record<string, RoleQuestionRole> = {};
  const roles = settings?.threadRoles;
  const enabled = settings?.assistant.enabled ?? false;
  const pointed = [roles?.assistant, ...Object.values(roles?.orchestrators ?? {})];
  for (const threadId of pointed) {
    if (threadId == null) continue;
    const role = roleByPointer(roles, threadId, enabled);
    if (role !== null) threads[threadId] = role;
  }
  const kept: Record<string, ThreadId> = {};
  for (const [session, threadId] of sessions) {
    if (Object.hasOwn(threads, threadId)) kept[session] = threadId;
  }
  return { version: 1 as const, pid, threads, sessions: kept };
}

/**
 * In server.ts's runtime services (fork/forkLayers.ts): the file is written at once, then checked
 * every `OVERSEER_THREADS_INTERVAL` and written again when a role or a session changed. A failed
 * settings read writes no thread (the guard then has no role to act on: it fails open, as it does
 * everywhere); a failed write only logs and is tried again at the next check.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const config = yield* ServerConfig.ServerConfig;
    const path = yield* Path.Path;
    const settings = yield* ServerSettingsService.ServerSettingsService;
    const filePath = path.join(path.dirname(config.serverRuntimeStatePath), OVERSEER_THREADS_FILE);
    let written: string | undefined;
    const check = Effect.gen(function* () {
      const now = yield* settings.getSettings.pipe(Effect.orElseSucceed(() => null));
      const json = yield* encodeContents(overseerThreadsContents(now, codexSessions, process.pid));
      const contents = `${json}\n`;
      if (contents === written) return;
      yield* writeFileStringAtomically({ filePath, contents });
      written = contents;
    }).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("overseer threads file: write failed", { filePath, cause }),
      ),
      Effect.withSpan("fork.overseerProviders.write"),
    );
    yield* check;
    yield* check.pipe(
      Effect.delay(OVERSEER_THREADS_INTERVAL),
      Effect.repeat(Schedule.forever),
      Effect.forkScoped,
    );
  }),
);

/**
 * Refuses a blocking T3 call (`tool`: no server prefix) from a role thread on any provider but
 * Claude (its session hook refuses them and can tell its sub-agents apart). Without the services
 * (a test), nothing is refused.
 */
export const refuseOverseerWait = Effect.fn("fork.overseerProviders.refuseWait")(function* (
  caller: McpInvocationContext.McpThreadCaller | undefined,
  tool: string,
  input: unknown,
) {
  if (caller === undefined) return;
  const registry = yield* Effect.serviceOption(ProviderInstanceRegistry.ProviderInstanceRegistry);
  const settings = yield* Effect.serviceOption(ServerSettingsService.ServerSettingsService);
  if (Option.isNone(registry) || Option.isNone(settings)) return;
  const instance = yield* registry.value.getInstance(caller.providerInstanceId);
  if (instance?.driverKind === CLAUDE_DRIVER) return;
  const now = yield* settings.value.getSettings.pipe(Effect.orElseSucceed(() => null));
  if (now === null) return;
  const role = roleByPointer(now.threadRoles, caller.threadId, now.assistant.enabled);
  const refusal = role === null ? null : overseerWaitRefusal(role, tool, input);
  if (refusal === null) return;
  return yield* new OrchestratorMcpFailure({ code: "capability_denied", message: refusal });
});
