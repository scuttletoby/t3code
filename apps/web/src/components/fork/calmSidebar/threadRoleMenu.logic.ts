/**
 * Fork (calm sidebar): the thread menu's "Role" entry: make a thread the assistant, its project's
 * orchestrator or a sub-orchestrator under it, replace a holder, or remove the role. Each pick
 * saves one person-only `threadRoles` patch, checked again by the server. Docs: docs/fork/README.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type ContextMenuItem,
  isListedThreadLineage,
  type ServerSettingsPatch,
  type ThreadRoles,
} from "@t3tools/contracts";

export const THREAD_ROLE_MENU = "fork-role";
export const MAKE_ORCHESTRATOR = "fork-role:orchestrator";
export const MAKE_ASSISTANT = "fork-role:assistant";
export const MAKE_SUB_ORCHESTRATOR = "fork-role:sub-orchestrator";
export const REMOVE_ROLE = "fork-role:remove";

export type ThreadRoleMenuId =
  | typeof THREAD_ROLE_MENU
  | typeof MAKE_ORCHESTRATOR
  | typeof MAKE_ASSISTANT
  | typeof MAKE_SUB_ORCHESTRATOR
  | typeof REMOVE_ROLE;

/** What the menu shows for one thread; `undefined` (no entry) where no role can be set. */
export interface ThreadRoleMenuState {
  /** This thread is the assistant (by the pointer, also while it is archived). */
  readonly isAssistant: boolean;
  /** This thread is its own project's orchestrator. */
  readonly isOrchestrator: boolean;
  /** Another project's orchestrator pointer names this thread (it moved since). */
  readonly holdsOtherProjectRole: boolean;
  /** The title of the other thread that is the project's orchestrator now, if one is. */
  readonly orchestratorHolder: string | null;
  /** The title of the other thread that is the assistant now, if one is. */
  readonly assistantHolder: string | null;
  /** A sub-orchestrator pointer names this thread (under any orchestrator, also a stale one). */
  readonly hasSubOrchestratorEntry: boolean;
  /** This thread is a sub-orchestrator under its project's orchestrator now. */
  readonly isSubOrchestrator: boolean;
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
 * server's settings are not loaded (or predate roles), or the thread is a sub-agent, side chat,
 * delegated task or deleted (the server refuses a role for those).
 */
export function threadRoleMenuState(input: {
  readonly thread: RoleMenuThread | null;
  readonly roles: ThreadRoles | null | undefined;
  readonly canWriteSettings: boolean;
  readonly titleOf: (threadId: string) => string | null;
}): ThreadRoleMenuState | undefined {
  const { thread, roles } = input;
  if (!input.canWriteSettings || thread === null || roles == null) return undefined;
  if (!isListedThreadLineage(thread.lineage) || thread.delegatedFrom != null) return undefined;
  if (thread.deletedAt != null) return undefined;
  const orchestrators: Readonly<Record<string, string>> = roles.orchestrators ?? {};
  const projectHolder = orchestrators[thread.projectId] ?? null;
  const assistant = roles.assistant ?? null;
  const subParent = roles.subOrchestrators?.[thread.id] ?? null;
  return {
    isAssistant: assistant === thread.id,
    isOrchestrator: projectHolder === thread.id,
    holdsOtherProjectRole: Object.entries(orchestrators).some(
      ([projectId, threadId]) => threadId === thread.id && projectId !== thread.projectId,
    ),
    orchestratorHolder:
      projectHolder === null || projectHolder === thread.id
        ? null
        : holderTitle(input.titleOf(projectHolder)),
    assistantHolder:
      assistant === null || assistant === thread.id ? null : holderTitle(input.titleOf(assistant)),
    hasSubOrchestratorEntry: subParent !== null,
    isSubOrchestrator:
      subParent !== null && subParent === projectHolder && projectHolder !== thread.id,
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
    state.isAssistant
      ? { id: MAKE_ASSISTANT, label: "Assistant", checked: true, disabled: true }
      : {
          id: MAKE_ASSISTANT,
          label: state.assistantHolder === null ? "Make assistant" : "Replace assistant",
          ...(state.assistantHolder === null ? {} : { detail: `now ${state.assistantHolder}` }),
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
  if (
    state.isAssistant ||
    state.isOrchestrator ||
    state.holdsOtherProjectRole ||
    state.hasSubOrchestratorEntry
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
 * One pick's patch. Make takes the role from its holder (orchestrator or assistant also clears the
 * thread's sub-orchestrator entry, which they rule out). Remove clears each pointer to the thread
 * on its own key, so a concurrent change to another entry stays.
 */
export function threadRolePatch(
  pick: ThreadRoleMenuId,
  thread: Pick<RoleMenuThread, "id" | "projectId">,
  roles: ThreadRoles,
): ServerSettingsPatch | null {
  const clearsSub =
    roles.subOrchestrators?.[thread.id] === undefined
      ? {}
      : { subOrchestrators: { [thread.id]: null } };
  switch (pick) {
    case MAKE_ORCHESTRATOR:
      return {
        threadRoles: { orchestrators: { [thread.projectId]: thread.id }, ...clearsSub },
      } as ServerSettingsPatch;
    case MAKE_ASSISTANT:
      return { threadRoles: { assistant: thread.id, ...clearsSub } } as ServerSettingsPatch;
    case MAKE_SUB_ORCHESTRATOR: {
      const lead = roles.orchestrators?.[thread.projectId];
      if (lead === undefined || lead === thread.id) return null;
      return {
        threadRoles: { subOrchestrators: { [thread.id]: lead } },
      } as ServerSettingsPatch;
    }
    case REMOVE_ROLE: {
      const cleared = Object.fromEntries(
        Object.entries(roles.orchestrators ?? {}).flatMap(([projectId, threadId]) =>
          threadId === thread.id ? [[projectId, null]] : [],
        ),
      );
      const clearsAssistant = roles.assistant === thread.id;
      if (
        !clearsAssistant &&
        Object.keys(cleared).length === 0 &&
        !("subOrchestrators" in clearsSub)
      )
        return null;
      return {
        threadRoles: {
          ...(clearsAssistant ? { assistant: null } : {}),
          ...(Object.keys(cleared).length === 0 ? {} : { orchestrators: cleared }),
          ...clearsSub,
        },
      } as ServerSettingsPatch;
    }
    case THREAD_ROLE_MENU:
      return null;
  }
}
