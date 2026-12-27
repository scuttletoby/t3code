/**
 * Fork (calm sidebar, issue 1222): an agent's `t3_thread_organize` settle of its own thread is
 * refused while that thread holds any `threadRoles` role. The person's client, the CLI and a
 * settle of another thread are not checked. Docs: docs/fork/settings/server.threadRoles.md.
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { type ThreadRoleSubject, threadRoleProblem } from "@t3tools/contracts/rpc";
import { type ThreadRoles } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import { unavailable } from "../mcp/threadAccess.ts";
import * as ServerSettings from "../serverSettings.ts";

/** What the check reads of the thread being settled. */
export type SettledThread = ThreadRoleSubject & { readonly id: ThreadId };

/** A role a thread can hold by `threadRoles`. */
type HeldRole = "assistant" | "orchestrator" | "subOrchestrator" | "gardener";

const ROLE_NAMES: Record<HeldRole, string> = {
  assistant: "assistant",
  orchestrator: "project orchestrator",
  subOrchestrator: "sub-orchestrator",
  gardener: "gardener",
};

/**
 * The role `thread` holds now by `roles`, or `null`: a pointer whose thread fails the rule gives
 * none. Reads every role field `ThreadRoles` has (assistant, orchestrators, subOrchestrators,
 * gardeners), as
 * the client's `threadRole` does; a key this server does not know (a newer server's role) is not read.
 */
function heldRole(roles: ThreadRoles, thread: SettledThread): HeldRole | null {
  if (roles.assistant === thread.id && threadRoleProblem(thread, null) === null) {
    return "assistant";
  }
  // Every pointer that names the thread counts: a stale one from its old project must not hide the live one.
  const holdsOrchestrator = Object.entries(roles.orchestrators).some(
    ([projectId, threadId]) =>
      threadId === thread.id && threadRoleProblem(thread, projectId) === null,
  );
  if (holdsOrchestrator) return "orchestrator";
  // A sub-orchestrator or gardener holds its role only while its orchestrator is its own project's orchestrator.
  const ledBy = (leader: string | undefined) =>
    leader !== undefined &&
    roles.orchestrators[thread.projectId as keyof ThreadRoles["orchestrators"]] === leader &&
    threadRoleProblem(thread, thread.projectId) === null;
  if (ledBy(roles.subOrchestrators?.[thread.id])) return "subOrchestrator";
  if (ledBy(roles.gardeners?.[thread.id])) return "gardener";
  return null;
}

export const refusalMessage = (role: HeldRole) =>
  `This thread holds the ${ROLE_NAMES[role]} role, so it does not settle itself: leave it active. Only the person settles a role thread, or moves the role first (the thread's menu, Role, or Settings).`;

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
