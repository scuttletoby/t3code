/**
 * Fork (calm sidebar CAL6): the `role_pass` tool's schemas and handler (waits toolkit,
 * `orchestration` group). The calling thread passes its orchestrator role to another top-level
 * thread of its project; the rules and the compare-and-set save are in threadRolePass.ts.
 */
import {
  isListedThreadLineage,
  linkOriginIsFenced,
  type OrchestrationV2ThreadShell,
  ServerSettingsError,
  ThreadId,
} from "@t3tools/contracts";
import { ForkSettingsWriteError } from "@t3tools/shared/forkSettingsPatch";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { callingThread } from "../mcp/toolkits/waits/callingThread.ts";
import { assertNotLinked } from "../mcp/linkOrigin.ts";
import { unavailable } from "../mcp/threadAccess.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  type RolePassThread,
  rolePassDecision,
  rolePassPatch,
  ThreadRolePassSave,
} from "./threadRolePass.ts";

export const RolePassToolInput = Schema.Struct({
  threadId: ThreadId.annotate({
    description: "Top-level thread of this project that becomes its orchestrator.",
  }),
});
export type RolePassToolInput = typeof RolePassToolInput.Type;

export const RolePassToolResult = Schema.Struct({
  state: Schema.Literals(["passed", "already", "refused"]),
  from: Schema.NullOr(Schema.String),
  to: Schema.String,
  refused: Schema.NullOr(Schema.String),
  next: Schema.String,
});
export type RolePassToolResult = typeof RolePassToolResult.Type;

const asRolePassThread = (thread: OrchestrationV2ThreadShell): RolePassThread => ({
  id: thread.id,
  projectId: thread.projectId,
  listed: isListedThreadLineage(thread.lineage),
  // `!= null` as upstream's `isDelegatedAppThread` (threadRoleTargetsLayer.ts).
  delegated: thread.delegatedFrom != null,
  fenced: thread.linkOrigin !== undefined && linkOriginIsFenced(thread.linkOrigin),
  archived: thread.archivedAt !== null,
});

const refused = (to: ThreadId, reason: string): RolePassToolResult => ({
  state: "refused",
  from: null,
  to,
  refused: reason,
  next: `Nothing changed: ${reason}. Do not retry the same call; tell the person if the role should move.`,
});

const isForkSettingsWriteError = Schema.is(ForkSettingsWriteError);

/** The refusal text of a save the settings check refused, else `undefined`. */
const saveRefusal = (error: ServerSettingsError): string | undefined =>
  isForkSettingsWriteError(error.cause) ? error.cause.problem : undefined;

/** `role_pass` for the calling thread. */
export const rolePassCall = Effect.fn("rolePass.call")(function* (input: RolePassToolInput) {
  const calling = yield* callingThread(
    "role_pass passes the calling thread's orchestrator role. This MCP client is not running inside a T3 thread.",
  );
  // Fenced linked work never changes this environment's settings (mcp/linkOrigin.ts).
  yield* assertNotLinked(calling, "change this environment's thread roles");
  const { caller, threads } = calling;
  const settings = yield* ServerSettings.ServerSettingsService;
  const current = yield* settings.getSettings.pipe(Effect.mapError(unavailable));
  const target =
    input.threadId === caller.id
      ? caller
      : yield* threads.getThreadShell(input.threadId).pipe(Effect.mapError(unavailable));
  const decision = rolePassDecision(
    current.threadRoles,
    asRolePassThread(caller),
    input.threadId,
    target === null || target.deletedAt !== null ? null : asRolePassThread(target),
    current.assistant.enabled,
  );
  if (decision.type === "refused") return refused(input.threadId, decision.reason);
  if (decision.type === "already") {
    return {
      state: "already",
      from: null,
      to: decision.to,
      refused: null,
      next: `Thread ${decision.to} already is this project's orchestrator: nothing changed.`,
    } satisfies RolePassToolResult;
  }
  const saved = yield* settings.updateSettings(rolePassPatch(decision)).pipe(
    Effect.provideService(ThreadRolePassSave, decision),
    Effect.asVoid,
    Effect.catchTags({
      ServerSettingsError: (error) => {
        const reason = saveRefusal(error);
        return reason === undefined ? Effect.fail(unavailable()) : Effect.succeed(reason);
      },
    }),
  );
  if (saved !== undefined) return refused(input.threadId, saved);
  return {
    state: "passed",
    from: decision.from,
    to: decision.to,
    refused: null,
    next: `Thread ${decision.to} is now this project's orchestrator; this thread holds no role. Hand it what it needs to carry on.`,
  } satisfies RolePassToolResult;
});
