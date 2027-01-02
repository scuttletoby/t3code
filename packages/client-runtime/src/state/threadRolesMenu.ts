/**
 * Fork (calm sidebar): a thread menu's "Role" entry for every client. It always shows: a role that
 * cannot be set is greyed out with the reason. Docs: docs/fork/settings/server.threadRoles.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type ContextMenuItem,
  isListedThreadLineage,
  type ServerSettingsPatch,
  subOrchestratorLead,
  threadRoleProblem,
  type ThreadRoles,
  type ThreadRoleSubject,
} from "@t3tools/contracts";

export const THREAD_ROLE_MENU = "fork-role";
export const MAKE_ORCHESTRATOR = "fork-role:orchestrator";
/** The submenu of orchestrators; a pick is this id plus `:` and the orchestrator's thread id. */
export const MAKE_SUB_ORCHESTRATOR = "fork-role:sub-orchestrator";
export const MAKE_GARDENER = "fork-role:gardener";
export const REMOVE_ROLE = "fork-role:remove";

export type ThreadRoleMenuId = typeof THREAD_ROLE_MENU | `${typeof THREAD_ROLE_MENU}:${string}`;

/** A thread as the role entry reads it (a client thread shell fits). */
export interface RoleMenuThread extends ThreadRoleSubject {
  readonly id: string;
}

type RoleMenuHolder = ThreadRoleSubject & { readonly title: string };

/** An orchestrator a sub-orchestrator can work under. */
export interface RoleMenuLead {
  readonly threadId: string;
  readonly title: string;
  readonly projectTitle: string | null;
  /** It leads the thread's own project. */
  readonly own: boolean;
}

export type ThreadRoleMenuState =
  /** This thread can hold no role from here: why, and what to do. */
  | { readonly kind: "blocked"; readonly why: string; readonly fix: string }
  | {
      readonly kind: "open";
      /** This thread is its own project's orchestrator. */
      readonly isOrchestrator: boolean;
      /** The thread belongs to no project (Scratch), which gets no orchestrator. */
      readonly noProject: boolean;
      /** The title of the other thread that is the project's orchestrator now, if one is. */
      readonly orchestratorHolder: string | null;
      /** That orchestrator holds its role now: not archived, deleted or moved. */
      readonly orchestratorActive: boolean;
      /** The orchestrators this thread can work under, its own project's first. */
      readonly leads: ReadonlyArray<RoleMenuLead>;
      /** The orchestrator this thread works under as a sub-orchestrator now. */
      readonly subOrchestratorOf: string | null;
      /** This thread is the gardener under its project's orchestrator now. */
      readonly isGardener: boolean;
      /** The title of the other thread that is the project's gardener now, if one is. */
      readonly gardenerHolder: string | null;
      /** A pointer names this thread, also a stale one that gives no role. */
      readonly hasPointer: boolean;
    };

/** A pointer's thread: its title, or a stand-in while this client does not have it. */
const holderTitle = (thread: RoleMenuHolder | null | undefined): string =>
  thread?.title ?? "a thread not loaded";

const blocked = (why: string, fix: string): ThreadRoleMenuState => ({ kind: "blocked", why, fix });

/** The role entry's state; `undefined` (no entry) only for a thread that is gone. */
export function threadRoleMenuState(input: {
  readonly thread: RoleMenuThread | null;
  /** The thread's server settings; `null` while they are not loaded. */
  readonly settings:
    | {
        readonly threadRoles?: ThreadRoles | null;
        readonly assistant?: { readonly enabled?: boolean } | null;
      }
    | null
    | undefined;
  readonly canWriteSettings: boolean;
  /** Another thread of the same server; `null` while this client does not have it. */
  readonly threadOf: (threadId: string) => RoleMenuHolder | null;
  readonly projectOf: (
    projectId: string,
  ) => { readonly title: string; readonly isScratch?: boolean } | null;
}): ThreadRoleMenuState | undefined {
  const { thread, settings } = input;
  if (thread === null || thread.deletedAt != null) return undefined;
  if (!isListedThreadLineage(thread.lineage)) {
    return blocked("A subagent or side chat holds no role", "Set the role on its main thread");
  }
  if (thread.delegatedFrom != null) {
    return blocked(
      "A task from another machine holds no role",
      "Set it on the thread that sent it",
    );
  }
  if (settings == null) {
    return blocked("Settings of this machine are not loaded", "Try again once it is connected");
  }
  if (!input.canWriteSettings) {
    return blocked("This device may not change settings", "Pair it again with settings access");
  }
  const roles = settings.threadRoles;
  if (roles == null) {
    return blocked("This machine's T3 Code has no roles yet", "Update T3 Code there first");
  }
  if (
    settings.assistant?.enabled === true &&
    roles.assistant != null &&
    roles.assistant === thread.id
  ) {
    return blocked(
      "T3 keeps this thread as the assistant",
      "Change that in the Assistant settings",
    );
  }
  const orchestrators: Readonly<Record<string, string>> = roles.orchestrators ?? {};
  const gardeners: Readonly<Record<string, string>> = roles.gardeners ?? {};
  const projectHolder = Object.hasOwn(orchestrators, thread.projectId)
    ? orchestrators[thread.projectId]!
    : null;
  /** Holds its role as far as this client knows; `null`: this client does not have the thread. */
  const holds = (threadId: string, projectId: string): boolean | null => {
    const problem = threadRoleProblem(input.threadOf(threadId), projectId);
    return problem === "missing" ? null : problem === null;
  };
  const leads = Object.entries(orchestrators)
    .flatMap(([projectId, threadId]): RoleMenuLead[] => {
      if (threadId === thread.id) return [];
      const own = projectId === thread.projectId;
      const active = holds(threadId, projectId);
      // Another project's orchestrator this client cannot name is left out.
      if (active === false || (active === null && !own)) return [];
      return [
        {
          threadId,
          title: holderTitle(input.threadOf(threadId)),
          projectTitle: input.projectOf(projectId)?.title ?? null,
          own,
        },
      ];
    })
    .sort((a, b) => Number(b.own) - Number(a.own) || a.title.localeCompare(b.title));
  const otherGardener =
    projectHolder === null
      ? undefined
      : Object.entries(gardeners).find(
          ([threadId, parentId]) => parentId === projectHolder && threadId !== thread.id,
        )?.[0];
  const isOrchestrator = projectHolder === thread.id;
  return {
    kind: "open",
    isOrchestrator,
    noProject: input.projectOf(thread.projectId)?.isScratch === true,
    orchestratorHolder:
      projectHolder === null || isOrchestrator ? null : holderTitle(input.threadOf(projectHolder)),
    orchestratorActive: leads.some((lead) => lead.own),
    leads,
    subOrchestratorOf: subOrchestratorLead(
      { orchestrators, subOrchestrators: roles.subOrchestrators ?? {} },
      thread.id,
    ),
    isGardener: projectHolder !== null && !isOrchestrator && gardeners[thread.id] === projectHolder,
    gardenerHolder: otherGardener === undefined ? null : holderTitle(input.threadOf(otherGardener)),
    hasPointer:
      Object.values(orchestrators).includes(thread.id) ||
      Object.hasOwn(roles.subOrchestrators ?? {}, thread.id) ||
      Object.hasOwn(gardeners, thread.id),
  };
}

type Item = ContextMenuItem<ThreadRoleMenuId>;
type OpenState = Extract<ThreadRoleMenuState, { readonly kind: "open" }>;

/** Why a role under an orchestrator cannot be picked now, or `null`. */
function underLeadProblem(state: OpenState, lead: boolean): string | null {
  if (state.isOrchestrator) return "remove its role first";
  if (lead) return null;
  return state.orchestratorHolder === null
    ? "needs an orchestrator first"
    : "the orchestrator is archived or gone";
}

function orchestratorItem(state: OpenState): Item {
  const id = MAKE_ORCHESTRATOR;
  // A role the thread holds shows checked and disabled, so the menu says which one it is.
  if (state.isOrchestrator) {
    return { id, label: "Project orchestrator", checked: true, disabled: true };
  }
  if (state.orchestratorHolder !== null) {
    return {
      id,
      label: "Replace project orchestrator",
      detail: `now ${state.orchestratorHolder}`,
    };
  }
  return state.noProject
    ? { id, label: "Make project orchestrator", detail: "not in a project", disabled: true }
    : { id, label: "Make project orchestrator" };
}

function subOrchestratorItem(state: OpenState): Item {
  const id = MAKE_SUB_ORCHESTRATOR;
  const held = state.subOrchestratorOf;
  const label = held === null ? "Make sub-orchestrator" : "Sub-orchestrator";
  const problem = underLeadProblem(state, state.leads.length > 0);
  if (problem !== null && held === null) return { id, label, detail: problem, disabled: true };
  const pick = (lead: RoleMenuLead): ThreadRoleMenuId => `${id}:${lead.threadId}`;
  const only = state.leads.length === 1 ? state.leads[0]! : null;
  if (only !== null && held === null) {
    return { id: pick(only), label, detail: `under ${only.title}` };
  }
  if (state.leads.length === 0 || only?.threadId === held) {
    return {
      id,
      label,
      ...(only === null ? {} : { detail: `under ${only.title}` }),
      checked: true,
      disabled: true,
    };
  }
  return {
    id,
    label,
    children: state.leads.map((lead, index) => ({
      id: pick(lead),
      label: lead.title,
      ...(lead.projectTitle === null ? {} : { detail: lead.projectTitle }),
      ...(held === null ? {} : { checked: lead.threadId === held }),
      ...(lead.threadId === held ? { disabled: true } : {}),
      ...(index > 0 && state.leads[index - 1]!.own ? { separatorBefore: true } : {}),
    })),
  };
}

/** The project's one gardener (fork issue 1548): the pick replaces the one there is. */
function gardenerItem(state: OpenState): Item {
  const id = MAKE_GARDENER;
  if (state.isGardener) return { id, label: "Gardener", checked: true, disabled: true };
  const problem = underLeadProblem(state, state.orchestratorActive);
  if (problem !== null) return { id, label: "Make gardener", detail: problem, disabled: true };
  return state.gardenerHolder === null
    ? { id, label: "Make gardener", detail: `under ${state.orchestratorHolder}` }
    : { id, label: "Replace gardener", detail: `now ${state.gardenerHolder}` };
}

/** The "Role" entry with its picks, or none. */
export function threadRoleMenuItems(state: ThreadRoleMenuState | undefined): ReadonlyArray<Item> {
  if (state === undefined) return [];
  const children: ReadonlyArray<Item> =
    state.kind === "blocked"
      ? [
          { id: `${THREAD_ROLE_MENU}:why`, label: state.why, disabled: true },
          { id: `${THREAD_ROLE_MENU}:fix`, label: state.fix, disabled: true },
        ]
      : [
          orchestratorItem(state),
          subOrchestratorItem(state),
          gardenerItem(state),
          ...(state.hasPointer
            ? [
                {
                  id: REMOVE_ROLE,
                  label: "Remove role",
                  destructive: true,
                  separatorBefore: true,
                } as const,
              ]
            : []),
        ];
  return [{ id: THREAD_ROLE_MENU, label: "Role", icon: "user-plus", children }];
}

export function isThreadRoleMenuId(id: string): id is ThreadRoleMenuId {
  return id === THREAD_ROLE_MENU || id.startsWith(`${THREAD_ROLE_MENU}:`);
}

/**
 * The settings patch of one pick; `null`: the roles changed since the menu opened and it means nothing
 * now. Each pointer is its own key, so a concurrent change to another stays. A thread holds one role.
 */
export function threadRolePatch(
  pick: ThreadRoleMenuId,
  thread: Pick<RoleMenuThread, "id" | "projectId">,
  roles: ThreadRoles,
  threadOf: (threadId: string) => ThreadRoleSubject | null,
): ServerSettingsPatch | null {
  const orchestrators: Readonly<Record<string, string>> = roles.orchestrators ?? {};
  const subs: Readonly<Record<string, string>> = roles.subOrchestrators ?? {};
  const gardeners: Readonly<Record<string, string>> = roles.gardeners ?? {};
  type Entries = Record<string, string | null>;
  const patch = (next: {
    readonly orchestrators?: Entries;
    readonly subOrchestrators?: Entries;
    readonly gardeners?: Entries;
  }): ServerSettingsPatch | null => {
    const cleared = {
      orchestrators: Object.fromEntries(
        Object.entries(orchestrators).flatMap(([projectId, threadId]) =>
          threadId === thread.id ? [[projectId, null]] : [],
        ),
      ),
      subOrchestrators: Object.hasOwn(subs, thread.id) ? { [thread.id]: null } : {},
      gardeners: Object.hasOwn(gardeners, thread.id) ? { [thread.id]: null } : {},
    };
    const threadRoles = Object.fromEntries(
      (["orchestrators", "subOrchestrators", "gardeners"] as const).flatMap((key) => {
        const entries: Entries = { ...cleared[key], ...next[key] };
        return Object.keys(entries).length === 0 ? [] : [[key, entries]];
      }),
    );
    return Object.keys(threadRoles).length === 0 ? null : ({ threadRoles } as ServerSettingsPatch);
  };
  const lead = Object.hasOwn(orchestrators, thread.projectId)
    ? orchestrators[thread.projectId]!
    : null;
  if (pick === MAKE_ORCHESTRATOR) {
    // As `role_pass` does. The server refuses the whole save for one mark it cannot take.
    const movesAlong = (
      marks: Readonly<Record<string, string>>,
      projectId: string | null,
    ): Entries =>
      Object.fromEntries(
        Object.entries(marks).flatMap(([threadId, parentId]) => {
          if (lead === null || parentId !== lead || threadId === thread.id) return [];
          const problem = threadRoleProblem(threadOf(threadId), projectId);
          return problem === null || problem === "archived" ? [[threadId, thread.id]] : [];
        }),
      );
    return lead === thread.id
      ? null
      : patch({
          orchestrators: { [thread.projectId]: thread.id },
          subOrchestrators: movesAlong(subs, null),
          gardeners: movesAlong(gardeners, thread.projectId),
        });
  }
  if (pick.startsWith(`${MAKE_SUB_ORCHESTRATOR}:`)) {
    const picked = pick.slice(MAKE_SUB_ORCHESTRATOR.length + 1);
    if (picked === thread.id || !Object.values(orchestrators).includes(picked)) return null;
    return patch({ subOrchestrators: { [thread.id]: picked } });
  }
  if (pick === MAKE_GARDENER) {
    if (lead === null || lead === thread.id) return null;
    // One per project: every other gardener entry under this orchestrator goes in the same save.
    const old = Object.entries(gardeners).flatMap(([threadId, parentId]) =>
      parentId === lead && threadId !== thread.id ? [[threadId, null] as const] : [],
    );
    return patch({ gardeners: { ...Object.fromEntries(old), [thread.id]: lead } });
  }
  return pick === REMOVE_ROLE ? patch({}) : null;
}

/** What a client says when a pick means nothing any more ({@link threadRolePatch} gave `null`). */
export const ROLES_CHANGED_TEXT = "The roles changed meanwhile. Open the menu again.";
