/**
 * Fork (calm sidebar CAL6): the `role_pass` tool's schemas and handler (waits toolkit,
 * `orchestration` group). The calling thread passes its orchestrator role to another top-level
 * thread of its project, or marks one as its sub-orchestrator or gardener; the rules and the
 * compare-and-set save are in threadRolePass.ts.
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
  type RoleChange,
  type RolePassThread,
  roleChangePatch,
  roleMarkDecision,
  rolePassDecision,
  ThreadRolePassSave,
} from "./threadRolePass.ts";

export const RolePassToolInput = Schema.Struct({
  threadId: ThreadId.annotate({
    description: "Top-level thread of this project: the new orchestrator, or the one to mark.",
  }),
  role: Schema.optional(
    Schema.Literals(["orchestrator", "subOrchestrator", "gardener", "none"]).annotate({
      description:
        "orchestrator (default): pass the role. subOrchestrator or gardener (one; replaces the old): works under you, pinned in your Lineage. none: clear the mark.",
    }),
  ),
});
export type RolePassToolInput = typeof RolePassToolInput.Type;

export const RolePassToolResult = Schema.Struct({
  state: Schema.Literals(["passed", "marked", "already", "refused"]),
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
    "role_pass passes or marks the calling thread's orchestrator roles. This MCP client is not running inside a T3 thread.",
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
  const role = input.role ?? "orchestrator";
  const roles = current.threadRoles;
  const targetThread =
    target === null || target.deletedAt !== null ? null : asRolePassThread(target);
  const decision =
    role === "orchestrator"
      ? rolePassDecision(
          roles,
          asRolePassThread(caller),
          input.threadId,
          targetThread,
          current.assistant.enabled,
        )
      : roleMarkDecision(
          roles,
          asRolePassThread(caller),
          input.threadId,
          targetThread,
          role,
          current.assistant.enabled,
        );
  if (decision.type === "refused") return refused(input.threadId, decision.reason);
  if (decision.type === "already") {
    return {
      state: "already",
      from: null,
      to: decision.to,
      refused: null,
      next:
        role === "orchestrator"
          ? `Thread ${decision.to} already is this project's orchestrator: nothing changed.`
          : `Thread ${decision.to} already has that mark: nothing changed.`,
    } satisfies RolePassToolResult;
  }
  let change: RoleChange = decision;
  if (decision.type === "pass") {
    // The caller's marked threads move with the role; one that can no longer hold a role loses its mark.
    const marked = [
      ...Object.entries(roles.subOrchestrators ?? {}),
      ...Object.entries(roles.gardeners ?? {}),
    ]
      .filter(([threadId, leader]) => leader === decision.from && threadId !== decision.to)
      .map(([threadId]) => ThreadId.make(threadId));
    const drop: Array<ThreadId> = [];
    for (const threadId of marked) {
      const shell = yield* threads.getThreadShell(threadId).pipe(Effect.mapError(unavailable));
      const thread = shell === null || shell.deletedAt !== null ? null : asRolePassThread(shell);
      if (
        thread === null ||
        // A gardener stays in its orchestrator's project; a sub-orchestrator may be of another.
        (Object.hasOwn(roles.gardeners ?? {}, threadId) &&
          thread.projectId !== decision.projectId) ||
        !thread.listed ||
        thread.delegated ||
        thread.fenced ||
        thread.archived
      ) {
        drop.push(threadId);
      }
    }
    change = { ...decision, role: "orchestrator", drop };
  }
  const saved = yield* settings.updateSettings(roleChangePatch(roles, change)).pipe(
    Effect.provideService(ThreadRolePassSave, change),
    Effect.asVoid,
    Effect.catchTags({
      ServerSettingsError: (error) => {
        const reason = saveRefusal(error);
        return reason === undefined ? Effect.fail(unavailable()) : Effect.succeed(reason);
      },
    }),
  );
  if (saved !== undefined) return refused(input.threadId, saved);
  if (decision.type === "mark") {
    return {
      state: "marked",
      from: decision.from,
      to: decision.to,
      refused: null,
      next:
        decision.role === "none"
          ? `Thread ${decision.to} has no mark now: it shows in the sidebar list again.`
          : `Thread ${decision.to} is now this orchestrator's ${decision.role === "gardener" ? "gardener" : "sub-orchestrator"}: it is pinned in this thread's Lineage and stays out of the sidebar list.`,
    } satisfies RolePassToolResult;
  }
  return {
    state: "passed",
    from: decision.from,
    to: decision.to,
    refused: null,
    next: `Thread ${decision.to} is now this project's orchestrator; this thread holds no role, and your sub-orchestrators and gardener now work under it. Hand it what it needs to carry on.`,
  } satisfies RolePassToolResult;
});
