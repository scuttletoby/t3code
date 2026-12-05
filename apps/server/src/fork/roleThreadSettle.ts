/**
 * Fork (calm sidebar, issue 1222): an agent's `t3_thread_organize` settle of its own thread is
 * refused while that thread holds a role (`threadRoles`, the contracts threadRoles.ts rule). The
 * person's client, the CLI and a settle of another thread are not checked.
 * Docs: docs/fork/settings/server.threadRoles.md.
 */
import {
  OrchestratorMcpFailure,
  type ThreadId,
  type ThreadRoleSubject,
  type ThreadRoles,
  threadRoleProblem,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import { unavailable } from "../mcp/threadAccess.ts";
import * as ServerSettings from "../serverSettings.ts";

/** What the check reads of the thread being settled. */
export type SettledThread = ThreadRoleSubject & { readonly id: ThreadId };

/** The role `thread` holds now by `roles`, or `null`: a pointer whose thread fails the rule gives none. */
function heldRole(roles: ThreadRoles, thread: SettledThread): "assistant" | "orchestrator" | null {
  if (roles.assistant === thread.id && threadRoleProblem(thread, null) === null) {
    return "assistant";
  }
  // Every pointer that names the thread counts: a stale one from its old project must not hide the live one.
  const holdsOrchestrator = Object.entries(roles.orchestrators).some(
    ([projectId, threadId]) =>
      threadId === thread.id && threadRoleProblem(thread, projectId) === null,
  );
  if (holdsOrchestrator) return "orchestrator";
  return null;
}

export const refusalMessage = (role: "assistant" | "orchestrator") =>
  `This thread holds the ${role === "assistant" ? "assistant" : "project orchestrator"} role, so it does not settle itself: leave it active. Only the person settles a role thread, or moves the role first (the thread's menu, Role, or Settings).`;

/**
 * Refuses the settle when the caller settles its own thread and that thread holds a role. A host
 * built without settings (upstream's handler tests) has no roles; a settings read that fails
 * refuses, as the other fork checks on this route do.
 */
export const refuseOwnRoleSettle = Effect.fn("RoleThreadSettle.refuseOwnRoleSettle")(function* (
  callerId: ThreadId | undefined,
  thread: SettledThread,
) {
  if (callerId === undefined || callerId !== thread.id) return;
  const settings = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  if (Option.isNone(settings)) return;
  const current = yield* settings.value.getSettings.pipe(Effect.mapError(unavailable));
  const role = heldRole(current.threadRoles, thread);
  if (role === null) return;
  return yield* new OrchestratorMcpFailure({
    code: "invalid_request",
    message: refusalMessage(role),
  });
});
