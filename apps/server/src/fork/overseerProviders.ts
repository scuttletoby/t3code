/**
 * Fork (issue 1510 S4): overseer threads on providers other than Claude, which get no env marker
 * (Codex shares one app-server) and no SDK hooks: `overseer-threads.json` names their role threads
 * and Codex sessions for agent-guards' overseer-guard, and T3's blocking waits are refused here.
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { type ServerSettings } from "@t3tools/contracts/settings";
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
import { overseerSessionNote, overseerWaitRefusal, roleByPointer } from "./overseerThreads.ts";
import type { RoleQuestionRole } from "./roleQuestion.ts";

/** The file's name, in the folder of the server's server-runtime.json. */
const OVERSEER_THREADS_FILE = "overseer-threads.json";

/** How often the file is checked against the roles and sessions; it is written only on a change. */
const OVERSEER_THREADS_INTERVAL = Duration.seconds(2);

/** The provider whose sessions carry their role on the process and refuse waits in a hook. */
const CLAUDE_DRIVER = "claudeAgent";

const Contents = Schema.Struct({
  version: Schema.Literal(1),
  pid: Schema.Number,
  threads: Schema.Record(Schema.String, Schema.Literals(["assistant", "orchestrator"])),
  sessions: Schema.Record(Schema.String, Schema.String),
  notes: Schema.Record(Schema.String, Schema.String),
});
const encodeContents = Schema.encodeEffect(Schema.fromJsonString(Contents));

/**
 * What the file holds: the role threads now, the Codex sessions of those threads, and the note a
 * session of each role held gets at its start (overseer-guard gives it on Antigravity).
 */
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
  const notes: Record<string, string> = {};
  for (const role of Object.values(threads)) notes[role] = overseerSessionNote(role);
  return { version: 1 as const, pid, threads, sessions: kept, notes };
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
 * The check of a T3 call (`tool`: no server prefix) from a role thread on any provider but Claude
 * (its session hook refuses them and can tell its sub-agents apart): the refusal, or `null`. The
 * services are read where this is made; without them (a test), nothing is refused.
 */
export const makeOverseerWaitCheck = Effect.gen(function* () {
  const registry = yield* Effect.serviceOption(ProviderInstanceRegistry.ProviderInstanceRegistry);
  const settings = yield* Effect.serviceOption(ServerSettingsService.ServerSettingsService);
  return Effect.fnUntraced(function* (
    caller: McpInvocationContext.McpThreadCaller | undefined,
    tool: string,
    input: unknown,
  ) {
    if (caller === undefined || Option.isNone(registry) || Option.isNone(settings)) return null;
    const instance = yield* registry.value.getInstance(caller.providerInstanceId);
    if (instance?.driverKind === CLAUDE_DRIVER) return null;
    const now = yield* settings.value.getSettings.pipe(Effect.orElseSucceed(() => null));
    if (now === null) return null;
    const role = roleByPointer(now.threadRoles, caller.threadId, now.assistant.enabled);
    return role === null ? null : overseerWaitRefusal(role, tool, input);
  });
});

/** {@link makeOverseerWaitCheck} at a T3 tool's own handler: the refusal fails the call. */
export const refuseOverseerWait = Effect.fn("fork.overseerProviders.refuseWait")(function* (
  caller: McpInvocationContext.McpThreadCaller | undefined,
  tool: string,
  input: unknown,
) {
  const refusal = yield* (yield* makeOverseerWaitCheck)(caller, tool, input);
  if (refusal === null) return;
  return yield* new OrchestratorMcpFailure({ code: "capability_denied", message: refusal });
});
