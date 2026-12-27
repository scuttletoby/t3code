/**
 * Fork (calm sidebar): the thread menu's "Role" entry: make a thread its project's orchestrator, a
 * sub-orchestrator under it or its gardener, replace a holder, or remove the role, one `threadRoles` patch each (the
 * server checks the thread again). T3 keeps the assistant, so its thread has no Role entry. Docs:
 * docs/fork/README.md, `server.threadRoles`.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { type ContextMenuItem } from "@t3tools/contracts/ipc";
import { isListedThreadLineage } from "@t3tools/contracts/orchestrationV2";
import { type ServerSettingsPatch, type ThreadRoles } from "@t3tools/contracts/settings";

export const THREAD_ROLE_MENU = "fork-role";
export const MAKE_ORCHESTRATOR = "fork-role:orchestrator";
export const MAKE_SUB_ORCHESTRATOR = "fork-role:sub-orchestrator";
export const MAKE_GARDENER = "fork-role:gardener";
export const REMOVE_ROLE = "fork-role:remove";

export type ThreadRoleMenuId =
  | typeof THREAD_ROLE_MENU
  | typeof MAKE_ORCHESTRATOR
  | typeof MAKE_SUB_ORCHESTRATOR
  | typeof MAKE_GARDENER
  | typeof REMOVE_ROLE;

/** What the menu shows for one thread; `undefined` (no entry) where no role can be set. */
export interface ThreadRoleMenuState {
  /** This thread is its own project's orchestrator. */
  readonly isOrchestrator: boolean;
  /** Another project's orchestrator pointer names this thread (it moved since). */
  readonly holdsOtherProjectRole: boolean;
  /** The title of the other thread that is the project's orchestrator now, if one is. */
  readonly orchestratorHolder: string | null;
  /** A sub-orchestrator pointer names this thread (under any orchestrator, also a stale one). */
  readonly hasSubOrchestratorEntry: boolean;
  /** This thread is a sub-orchestrator under its project's orchestrator now. */
  readonly isSubOrchestrator: boolean;
  /** A gardener pointer names this thread (under any orchestrator, also a stale one). */
  readonly hasGardenerEntry: boolean;
  /** This thread is the gardener under its project's orchestrator now. */
  readonly isGardener: boolean;
  /** The title of the other thread that is the project's gardener now, if one is. */
  readonly gardenerHolder: string | null;
}

/** A thread as the role entry reads it. */
export interface RoleMenuThread {
  readonly id: string;
  readonly projectId: string;
  readonly lineage: Parameters<typeof isListedThreadLineage>[0];
  readonly delegatedFrom?: unknown;
  readonly deletedAt?: string | null;
}

/** A pointer's thread: its title, or a stand-in while this client does not have it. */
const holderTitle = (title: string | null | undefined): string => title ?? "a thread not loaded";

/**
 * The role entry's state, or `undefined` for no entry: the client may not change settings, the
 * server's settings are not loaded (or predate roles), the thread is a sub-agent, side chat,
 * delegated task or deleted (the server refuses a role for those), or it is the active assistant
 * (`assistantEnabled` on and named by `roles.assistant`, also while archived), which T3 keeps.
 */
export function threadRoleMenuState(input: {
  readonly thread: RoleMenuThread | null;
  readonly roles: ThreadRoles | null | undefined;
  readonly assistantEnabled?: boolean;
  readonly canWriteSettings: boolean;
  readonly titleOf: (threadId: string) => string | null;
}): ThreadRoleMenuState | undefined {
  const { thread, roles } = input;
  if (!input.canWriteSettings || thread === null || roles == null) return undefined;
  if (!isListedThreadLineage(thread.lineage) || thread.delegatedFrom != null) return undefined;
  if (thread.deletedAt != null) return undefined;
  if (input.assistantEnabled === true && roles.assistant != null && roles.assistant === thread.id) {
    return undefined;
  }
  const orchestrators: Readonly<Record<string, string>> = roles.orchestrators ?? {};
  const projectHolder = orchestrators[thread.projectId] ?? null;
  const subOrchestrators: Readonly<Record<string, string>> = roles.subOrchestrators ?? {};
  const subParent = subOrchestrators[thread.id] ?? null;
  const gardeners: Readonly<Record<string, string>> = roles.gardeners ?? {};
  const gardenerParent = gardeners[thread.id] ?? null;
  const otherGardener =
    projectHolder === null
      ? undefined
      : Object.entries(gardeners).find(
          ([threadId, parentId]) => parentId === projectHolder && threadId !== thread.id,
        )?.[0];
  return {
    isOrchestrator: projectHolder === thread.id,
    holdsOtherProjectRole: Object.entries(orchestrators).some(
      ([projectId, threadId]) => threadId === thread.id && projectId !== thread.projectId,
    ),
    orchestratorHolder:
      projectHolder === null || projectHolder === thread.id
        ? null
        : holderTitle(input.titleOf(projectHolder)),
    hasSubOrchestratorEntry: subParent !== null,
    isSubOrchestrator:
      subParent !== null && subParent === projectHolder && projectHolder !== thread.id,
    hasGardenerEntry: gardenerParent !== null,
    isGardener:
      gardenerParent !== null && gardenerParent === projectHolder && projectHolder !== thread.id,
    gardenerHolder: otherGardener === undefined ? null : holderTitle(input.titleOf(otherGardener)),
  };
}

/** The "Role" entry with its picks, or none. */
export function threadRoleMenuItems(
  state: ThreadRoleMenuState | undefined,
): ReadonlyArray<ContextMenuItem<ThreadRoleMenuId>> {
  if (state === undefined) return [];
  // A role the thread holds shows checked and disabled, so the menu says which one it is.
  const children: Array<ContextMenuItem<ThreadRoleMenuId>> = [
    state.isOrchestrator
      ? { id: MAKE_ORCHESTRATOR, label: "Project orchestrator", checked: true, disabled: true }
      : {
          id: MAKE_ORCHESTRATOR,
          label:
            state.orchestratorHolder === null
              ? "Make project orchestrator"
              : "Replace project orchestrator",
          ...(state.orchestratorHolder === null
            ? {}
            : { detail: `now ${state.orchestratorHolder}` }),
        },
  ];
  // A sub-orchestrator works under the project's orchestrator, so the pick needs another thread
  // to hold that role.
  if (state.isSubOrchestrator) {
    children.push({
      id: MAKE_SUB_ORCHESTRATOR,
      label: "Sub-orchestrator",
      checked: true,
      disabled: true,
    });
  } else if (!state.isOrchestrator && state.orchestratorHolder !== null) {
    children.push({
      id: MAKE_SUB_ORCHESTRATOR,
      label: "Make sub-orchestrator",
      detail: `under ${state.orchestratorHolder}`,
    });
  }
  // The project's one gardener (fork issue 1548): the pick replaces the one there is.
  if (state.isGardener) {
    children.push({ id: MAKE_GARDENER, label: "Gardener", checked: true, disabled: true });
  } else if (!state.isOrchestrator && state.orchestratorHolder !== null) {
    children.push({
      id: MAKE_GARDENER,
      label: state.gardenerHolder === null ? "Make gardener" : "Replace gardener",
      detail:
        state.gardenerHolder === null
          ? `under ${state.orchestratorHolder}`
          : `now ${state.gardenerHolder}`,
    });
  }
  if (
    state.isOrchestrator ||
    state.holdsOtherProjectRole ||
    state.hasSubOrchestratorEntry ||
    state.hasGardenerEntry
  ) {
    children.push({
      id: REMOVE_ROLE,
      label: "Remove role",
      destructive: true,
      separatorBefore: children.length > 0,
    });
  }
  return [{ id: THREAD_ROLE_MENU, label: "Role", icon: "user-plus", children }];
}

export function isThreadRoleMenuId(id: string): id is ThreadRoleMenuId {
  return id === THREAD_ROLE_MENU || id.startsWith(`${THREAD_ROLE_MENU}:`);
}

/**
 * The settings patch of one pick. Make: the thread takes the role (the old holder loses it, as one
 * pointer holds one thread, and the project's old gardener as it has one; each pick clears the
 * thread's other sub-orchestrator or gardener entry, as a thread holds one role). Remove: each pointer that names the thread is cleared on its own key, so a concurrent
 * change to another entry stays.
 */
export function threadRolePatch(
  pick: ThreadRoleMenuId,
  thread: Pick<RoleMenuThread, "id" | "projectId">,
  roles: ThreadRoles,
): ServerSettingsPatch | null {
  const orchestrators: Readonly<Record<string, string>> = roles.orchestrators ?? {};
  const subOrchestrators: Readonly<Record<string, string>> = roles.subOrchestrators ?? {};
  const gardeners: Readonly<Record<string, string>> = roles.gardeners ?? {};
  const clearsSub =
    subOrchestrators[thread.id] === undefined ? {} : { subOrchestrators: { [thread.id]: null } };
  const clearsGardener =
    gardeners[thread.id] === undefined ? {} : { gardeners: { [thread.id]: null } };
  switch (pick) {
    case MAKE_ORCHESTRATOR:
      return {
        threadRoles: {
          orchestrators: { [thread.projectId]: thread.id },
          ...clearsSub,
          ...clearsGardener,
        },
      } as ServerSettingsPatch;
    case MAKE_SUB_ORCHESTRATOR: {
      const lead = orchestrators[thread.projectId];
      if (lead === undefined || lead === thread.id) return null;
      return {
        threadRoles: { subOrchestrators: { [thread.id]: lead }, ...clearsGardener },
      } as ServerSettingsPatch;
    }
    case MAKE_GARDENER: {
      const lead = orchestrators[thread.projectId];
      if (lead === undefined || lead === thread.id) return null;
      // One per project: every other gardener entry under this orchestrator goes in the same save.
      const old = Object.entries(gardeners).flatMap(([threadId, parentId]) =>
        parentId === lead && threadId !== thread.id ? [[threadId, null] as const] : [],
      );
      return {
        threadRoles: {
          gardeners: { ...Object.fromEntries(old), [thread.id]: lead },
          ...clearsSub,
        },
      } as ServerSettingsPatch;
    }
    case REMOVE_ROLE: {
      const cleared = Object.fromEntries(
        Object.entries(orchestrators).flatMap(([projectId, threadId]) =>
          threadId === thread.id ? [[projectId, null]] : [],
        ),
      );
      if (
        Object.keys(cleared).length === 0 &&
        !("subOrchestrators" in clearsSub) &&
        !("gardeners" in clearsGardener)
      ) {
        return null;
      }
      return {
        threadRoles: {
          ...(Object.keys(cleared).length === 0 ? {} : { orchestrators: cleared }),
          ...clearsSub,
          ...clearsGardener,
        },
      } as ServerSettingsPatch;
    }
    case THREAD_ROLE_MENU:
      return null;
  }
}
