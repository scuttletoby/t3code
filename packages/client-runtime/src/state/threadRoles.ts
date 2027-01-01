/**
 * Fork (calm sidebar): which listed threads hold a role, and how the calm view groups a list.
 * Roles are the `threadRoles` setting's pointers (docs/fork/README.md), worked out on each read and
 * never stored. A pointer to a missing, deleted, archived or child thread, or to another project's
 * thread for an orchestrator, counts as no role; the pointer itself is left alone.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  ASSISTANT_KEEPER_THREAD_IDS,
  assistantHomeIsElsewhere,
  type EnvironmentId,
  isListedThreadLineage,
  type OrchestrationV2ThreadShell,
  type ProjectId,
  type ServerSettingsPatch,
  type ThreadId,
  type ThreadRoleProblem,
  type ThreadRoles,
  type ThreadRoleSubject,
  threadRoleProblem,
  threadRoleTitle,
} from "@t3tools/contracts";
import { Atom } from "effect/reactivity";

import { type EnvironmentCatalogState, enabledEnvironmentIds } from "./connections.ts";

/**
 * A thread's role. `child`: a sub-agent, side chat or delegated task, shown inside its parent.
 * `subOrchestrator` (fork issue 1533): works under its project's orchestrator, which lists it.
 * `gardener` (fork issue 1548): the project's one gardener thread, also listed by its orchestrator.
 */
export type ThreadRole =
  | "assistant"
  | "orchestrator"
  | "subOrchestrator"
  | "gardener"
  | "child"
  | "plain";

/** What the role rule reads of a thread: a live shell (dates) or a list row (text) both fit. */
export interface ThreadRoleCandidate {
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  readonly lineage: OrchestrationV2ThreadShell["lineage"];
  readonly delegatedFrom?: unknown;
  readonly archivedAt: unknown;
  readonly deletedAt?: unknown;
}

/** One server's role pointers that name a thread able to hold the role. */
export interface ResolvedThreadRoles {
  readonly assistant: ThreadId | null;
  /** Project id to its orchestrator thread. */
  readonly orchestrators: ReadonlyMap<ProjectId, ThreadId>;
  /**
   * A sub-orchestrator thread to the orchestrator thread (of its own project) it works under.
   * Absent: none.
   */
  readonly subOrchestrators?: ReadonlyMap<ThreadId, ThreadId>;
  /** A gardener thread to its orchestrator thread: at most one per orchestrator. Absent: none. */
  readonly gardeners?: ReadonlyMap<ThreadId, ThreadId>;
}

export const NO_THREAD_ROLES: ResolvedThreadRoles = Object.freeze({
  assistant: null,
  orchestrators: new Map<ProjectId, ThreadId>(),
  subOrchestrators: new Map<ThreadId, ThreadId>(),
  gardeners: new Map<ThreadId, ThreadId>(),
});

const NO_ROLES_BY_ENVIRONMENT: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map();

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isIdText = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && value.trim() === value;

/** A sub-agent, side chat or a task a linked machine delegated (upstream's `delegatedFrom != null`). */
const isChild = (thread: ThreadRoleCandidate): boolean =>
  !isListedThreadLineage(thread.lineage) || thread.delegatedFrom != null;

/**
 * Whether `thread` can hold a role now: it exists, is neither deleted nor archived, is top-level
 * and, for an orchestrator (`projectId` given), belongs to that project. The one rule
 * (contracts threadRoles.ts), also read by Settings and `t3_thread_roles`; the server's save check
 * uses it except archive, which only pauses a role.
 */
function canHoldRole(
  thread: ThreadRoleCandidate | undefined,
  projectId: string | null,
): thread is ThreadRoleCandidate {
  return threadRoleProblem(thread, projectId) === null;
}

/**
 * The pointers in `roles` whose thread (looked up in `threads`, one server's) can hold the role.
 * Read leniently, so a settings value from an older server or a bad hand edit gives no role for
 * that entry alone: a missing or non-object value, a non-id assistant or an entry that is not an
 * id pair is skipped.
 */
export function resolveThreadRoles(
  roles: ThreadRoles | null | undefined,
  threads: ReadonlyMap<ThreadId, ThreadRoleCandidate>,
): ResolvedThreadRoles {
  const raw: unknown = roles;
  if (!isRecord(raw)) return NO_THREAD_ROLES;
  const assistantId = isIdText(raw.assistant) ? (raw.assistant as ThreadId) : null;
  const assistant =
    assistantId !== null && canHoldRole(threads.get(assistantId), null) ? assistantId : null;
  const orchestrators = new Map<ProjectId, ThreadId>();
  if (isRecord(raw.orchestrators)) {
    for (const [projectId, threadId] of Object.entries(raw.orchestrators)) {
      if (!isIdText(projectId) || !isIdText(threadId)) continue;
      if (canHoldRole(threads.get(threadId as ThreadId), projectId)) {
        orchestrators.set(projectId as ProjectId, threadId as ThreadId);
      }
    }
  }
  // A sub-orchestrator: a thread able to hold a role in the project its orchestrator (a resolved
  // one) leads, and neither the assistant nor an orchestrator itself.
  const subOrchestrators = new Map<ThreadId, ThreadId>();
  const leaders = new Map([...orchestrators].map(([projectId, id]) => [id, projectId] as const));
  if (isRecord(raw.subOrchestrators)) {
    for (const [threadId, parentId] of Object.entries(raw.subOrchestrators)) {
      if (!isIdText(threadId) || !isIdText(parentId)) continue;
      const projectId = leaders.get(parentId as ThreadId);
      if (projectId === undefined || leaders.has(threadId as ThreadId)) continue;
      if (threadId === assistant) continue;
      if (canHoldRole(threads.get(threadId as ThreadId), projectId)) {
        subOrchestrators.set(threadId as ThreadId, parentId as ThreadId);
      }
    }
  }
  // A gardener: as a sub-orchestrator, but not one, and one per orchestrator (a hand edit that
  // names two: the first by thread id holds it, so every reader picks the same one).
  const gardeners = new Map<ThreadId, ThreadId>();
  if (isRecord(raw.gardeners)) {
    const taken = new Set<string>();
    const entries = Object.entries(raw.gardeners).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    for (const [threadId, parentId] of entries) {
      if (!isIdText(threadId) || !isIdText(parentId) || taken.has(parentId)) continue;
      const projectId = leaders.get(parentId as ThreadId);
      if (projectId === undefined || leaders.has(threadId as ThreadId)) continue;
      if (threadId === assistant || subOrchestrators.has(threadId as ThreadId)) continue;
      if (canHoldRole(threads.get(threadId as ThreadId), projectId)) {
        gardeners.set(threadId as ThreadId, parentId as ThreadId);
        taken.add(parentId);
      }
    }
  }
  return assistant === null && orchestrators.size === 0
    ? NO_THREAD_ROLES
    : { assistant, orchestrators, subOrchestrators, gardeners };
}

/**
 * `thread`'s role on its server. The thread is checked again, so roles read a moment earlier than
 * the list still never lift an archived, moved or child thread. A thread that is both the assistant
 * and its project's orchestrator is the assistant.
 */
export function threadRole(
  thread: ThreadRoleCandidate,
  roles: ResolvedThreadRoles | undefined,
): ThreadRole {
  if (isChild(thread)) return "child";
  if (roles === undefined || !canHoldRole(thread, null)) return "plain";
  if (roles.assistant === thread.id) return "assistant";
  if (roles.orchestrators.get(thread.projectId) === thread.id) return "orchestrator";
  const leader = roles.subOrchestrators?.get(thread.id);
  if (leader !== undefined && roles.orchestrators.get(thread.projectId) === leader) {
    return "subOrchestrator";
  }
  const gardenerOf = roles.gardeners?.get(thread.id);
  if (gardenerOf !== undefined && roles.orchestrators.get(thread.projectId) === gardenerOf) {
    return "gardener";
  }
  return "plain";
}

/** The parts of a list row that say it waits on the person: as the sidebar's own status pills. */
export interface CalmWaitingInput {
  readonly hasPendingApprovals: boolean;
  readonly hasPendingUserInput: boolean;
  readonly pendingSubagentRequest?: "approval" | "user_input" | null;
  readonly pendingGuestMessageCount?: number;
}

/**
 * Waits on the person: an approval, a question or user-only card, or a guest message. A usage-limit
 * stop is left out on purpose: it clears without the person.
 */
export function isWaitingOnPerson(thread: CalmWaitingInput): boolean {
  return (
    thread.hasPendingApprovals ||
    thread.hasPendingUserInput ||
    thread.pendingSubagentRequest != null ||
    (thread.pendingGuestMessageCount ?? 0) > 0
  );
}

export interface CalmRoleRow<T> {
  readonly thread: T;
  readonly role: "assistant" | "orchestrator";
}

/**
 * `off`: the list as given. `no-roles`: the list plus a hint, never all folded. `calm`: role rows
 * on top (assistants, then orchestrators), sub-orchestrators and gardeners apart (never listed), every other
 * thread in `otherThreads`, each in list order. A view counts waiting threads itself.
 */
export type CalmPartition<T> =
  | { readonly kind: "off"; readonly threads: ReadonlyArray<T> }
  | { readonly kind: "no-roles"; readonly threads: ReadonlyArray<T> }
  | {
      readonly kind: "calm";
      readonly roleRows: ReadonlyArray<CalmRoleRow<T>>;
      readonly otherThreads: ReadonlyArray<T>;
      readonly subOrchestrators: ReadonlyArray<T>;
      /** Gardeners: never listed either, as sub-orchestrators (fork issue 1548). */
      readonly gardeners: ReadonlyArray<T>;
    };

/**
 * Groups a list of threads (normally the navigation list: no archived, child or tag-hidden rows)
 * for the calm view. Grouping only: every thread given comes back once, so search, drafts and
 * links are untouched. Settle and snooze do not matter; a role row stays on top.
 */
export function calmPartition<
  T extends ThreadRoleCandidate & CalmWaitingInput & { readonly environmentId: EnvironmentId },
>(
  threads: ReadonlyArray<T>,
  rolesByEnvironment: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>,
  enabled: boolean,
): CalmPartition<T> {
  if (!enabled || threads.length === 0) return { kind: "off", threads };
  const assistants: Array<CalmRoleRow<T>> = [];
  const orchestrators: Array<CalmRoleRow<T>> = [];
  const otherThreads: Array<T> = [];
  const subOrchestrators: Array<T> = [];
  const gardeners: Array<T> = [];
  for (const thread of threads) {
    const role = threadRole(thread, rolesByEnvironment.get(thread.environmentId));
    if (role === "assistant") assistants.push({ thread, role });
    else if (role === "orchestrator") orchestrators.push({ thread, role });
    else if (role === "subOrchestrator") subOrchestrators.push(thread);
    else if (role === "gardener") gardeners.push(thread);
    else otherThreads.push(thread);
  }
  if (assistants.length === 0 && orchestrators.length === 0) return { kind: "no-roles", threads };
  return {
    kind: "calm",
    roleRows: [...assistants, ...orchestrators],
    otherThreads,
    subOrchestrators,
    gardeners,
  };
}

function sameRoles(a: ResolvedThreadRoles, b: ResolvedThreadRoles): boolean {
  if (a === b) return true;
  if (a.assistant !== b.assistant || a.orchestrators.size !== b.orchestrators.size) return false;
  for (const [projectId, threadId] of a.orchestrators) {
    if (b.orchestrators.get(projectId) !== threadId) return false;
  }
  const aSubs = a.subOrchestrators ?? NO_THREAD_ROLES.subOrchestrators!;
  const bSubs = b.subOrchestrators ?? NO_THREAD_ROLES.subOrchestrators!;
  if (aSubs.size !== bSubs.size) return false;
  for (const [threadId, parentId] of aSubs) {
    if (bSubs.get(threadId) !== parentId) return false;
  }
  const aGardeners = a.gardeners ?? NO_THREAD_ROLES.gardeners!;
  const bGardeners = b.gardeners ?? NO_THREAD_ROLES.gardeners!;
  if (aGardeners.size !== bGardeners.size) return false;
  for (const [threadId, parentId] of aGardeners) {
    if (bGardeners.get(threadId) !== parentId) return false;
  }
  return true;
}

function sameRolesByEnvironment(
  a: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>,
  b: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>,
): boolean {
  if (a.size !== b.size) return false;
  for (const [environmentId, roles] of a) {
    const other = b.get(environmentId);
    if (other === undefined || !sameRoles(roles, other)) return false;
  }
  return true;
}

const hasPointer = (roles: ThreadRoles | null | undefined): boolean => {
  const raw: unknown = roles;
  return (
    isRecord(raw) &&
    (raw.assistant != null ||
      (isRecord(raw.orchestrators) && Object.keys(raw.orchestrators).length > 0))
  );
};

/**
 * The keeper's thread, found by its fixed id as the keeper's next run would: the server saves the
 * role after it makes the thread. Null while archived: that run brings it back first.
 */
function unnamedKeptAssistant(
  threads: ReadonlyMap<ThreadId, ThreadRoleCandidate>,
): ThreadId | null {
  for (const threadId of ASSISTANT_KEEPER_THREAD_IDS) {
    const problem = threadRoleProblem(threads.get(threadId), null);
    if (problem === null) return threadId;
    if (problem === "archived") return null;
  }
  return null;
}

/**
 * The resolved roles of every enabled server that has any. Keeps the same map while the result is
 * equal, so readers redraw only on a change. Threads are read only on servers that name a role, are
 * about to name their assistant or have no settings loaded yet, so streaming costs the others nothing.
 */
export function createThreadRolesAtom(input: {
  readonly catalogValueAtom: Atom.Atom<EnvironmentCatalogState>;
  readonly settingsValueAtom: (environmentId: EnvironmentId) => Atom.Atom<{
    readonly threadRoles?: ThreadRoles;
    readonly assistant?: { readonly enabled?: boolean; readonly home?: string | null };
  } | null>;
  readonly environmentThreadIndexAtom: (
    environmentId: EnvironmentId,
  ) => Atom.Atom<ReadonlyMap<ThreadId, ThreadRoleCandidate>>;
}): Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>> {
  let previous = NO_ROLES_BY_ENVIRONMENT;
  return Atom.make((get) => {
    const next = new Map<EnvironmentId, ResolvedThreadRoles>();
    for (const environmentId of enabledEnvironmentIds(get(input.catalogValueAtom))) {
      const settings = get(input.settingsValueAtom(environmentId));
      if (settings === null) {
        // Not loaded yet (the saved thread list can come first): only the keeper's own thread is
        // known for what it is, so its row does not show until the settings arrive.
        const threads = get(input.environmentThreadIndexAtom(environmentId));
        const assistant = unnamedKeptAssistant(threads);
        if (assistant !== null) next.set(environmentId, { ...NO_THREAD_ROLES, assistant });
        continue;
      }
      const rawRoles = settings.threadRoles;
      const assistant = settings.assistant;
      let roles = rawRoles;
      if (rawRoles != null && assistant?.enabled === false) {
        roles = { ...rawRoles, assistant: null };
      } else if (
        rawRoles != null &&
        rawRoles.assistant === null &&
        assistant?.enabled === true &&
        !assistantHomeIsElsewhere(assistant, environmentId)
      ) {
        const threads = get(input.environmentThreadIndexAtom(environmentId));
        roles = { ...rawRoles, assistant: unnamedKeptAssistant(threads) };
      }
      if (!hasPointer(roles)) continue;
      const resolved = resolveThreadRoles(
        roles,
        get(input.environmentThreadIndexAtom(environmentId)),
      );
      if (resolved !== NO_THREAD_ROLES) next.set(environmentId, resolved);
    }
    if (sameRolesByEnvironment(previous, next)) return previous;
    previous = next.size === 0 ? NO_ROLES_BY_ENVIRONMENT : next;
    return previous;
  }).pipe(Atom.withLabel("fork-thread-roles"));
}

// The Settings list of `threadRoles` (web Settings and the phone's Calm view section): one line per
// pointer, each marked when its thread cannot hold the role now (contracts threadRoles.ts, the rule
// the calm view and `t3_thread_roles` read too). A marked pointer still counts as no role.

/** What the list reads of a thread (a client thread shell fits). */
export interface RoleListThread extends ThreadRoleSubject {
  readonly id: string;
  readonly title: string;
  /** Orders the threads offered for a role, newest first. */
  readonly updatedAt?: string;
}

/** Why a pointer gives no role now; `null`: it does. */
export type RoleProblem = ThreadRoleProblem | null;

export interface RoleListEntry {
  readonly key: string;
  readonly role: "assistant" | "orchestrator";
  /** The project an orchestrator pointer is for. */
  readonly projectId: string | null;
  readonly threadId: string;
  /** The thread's title; `null` while this client does not have the thread, or it was deleted. */
  readonly title: string | null;
  readonly problem: RoleProblem;
}

const roleKey = (role: RoleListEntry["role"], projectId: string | null) =>
  role === "assistant" ? "assistant" : `orchestrator:${projectId}`;

/** The pointers of one server's roles, the assistant first, orchestrators in the file's order. */
export function roleListEntries(
  roles: ThreadRoles | null | undefined,
  threads: ReadonlyArray<RoleListThread>,
): ReadonlyArray<RoleListEntry> {
  if (roles == null) return [];
  const byId = new Map(threads.map((thread) => [thread.id, thread] as const));
  const entry = (
    role: RoleListEntry["role"],
    projectId: string | null,
    threadId: string,
  ): RoleListEntry => {
    const thread = byId.get(threadId);
    return {
      key: roleKey(role, projectId),
      role,
      projectId,
      threadId,
      title: threadRoleTitle(thread),
      problem: threadRoleProblem(thread, projectId),
    };
  };
  return [
    ...(roles.assistant == null ? [] : [entry("assistant", null, roles.assistant)]),
    ...Object.entries(roles.orchestrators ?? {}).map(([projectId, threadId]) =>
      entry("orchestrator", projectId, threadId),
    ),
  ];
}

const PROBLEM_TEXT: Record<Exclude<RoleProblem, null>, string> = {
  missing: "missing: no such thread here",
  deleted: "missing: the thread was deleted",
  archived: "paused: the thread is archived (unarchive it to bring the role back)",
  child: "not used: a sub-agent, side chat or delegated task cannot hold a role",
  moved: "not used: the thread is in another project now",
};

/** A role as the list names it: "Assistant", or the orchestrator of a project. */
export function roleTitle(
  role: RoleListEntry["role"],
  projectId: string | null,
  projectTitle: (projectId: string) => string | null,
): string {
  return role === "assistant"
    ? "Assistant"
    : `Orchestrator of ${projectTitle(projectId!) ?? `project ${projectId}`}`;
}

/** One entry as the list shows it. */
export function roleEntryText(
  entry: RoleListEntry,
  projectTitle: (projectId: string) => string | null,
): { readonly role: string; readonly thread: string; readonly problem: string | null } {
  return {
    role: roleTitle(entry.role, entry.projectId, projectTitle),
    thread: entry.title ?? `thread ${entry.threadId}`,
    problem: entry.problem === null ? null : PROBLEM_TEXT[entry.problem],
  };
}

/** Remove clears this one pointer; a concurrent change to another pointer stays. */
export function removeRolePatch(
  entry: Pick<RoleListEntry, "role" | "projectId">,
): ServerSettingsPatch {
  return (
    entry.role === "assistant"
      ? { threadRoles: { assistant: null } }
      : { threadRoles: { orchestrators: { [entry.projectId!]: null } } }
  ) as ServerSettingsPatch;
}

/**
 * A role a person may set from a list: the assistant, or one project's orchestrator, with the
 * pointer that holds it now (`entry`, `null` for none).
 */
export interface RoleSlot {
  readonly key: string;
  readonly role: RoleListEntry["role"];
  readonly projectId: string | null;
  readonly entry: RoleListEntry | null;
  /**
   * `false`: a leftover pointer the list does not offer (a scratch, archived or unknown project);
   * it can only be removed.
   */
  readonly listed: boolean;
}

/**
 * The roles one server's list offers: the assistant, then each project that is neither archived nor
 * scratch (a scratch project gets no orchestrator), in the given order, then each other pointer (a
 * scratch, archived or unknown project) as a leftover, so it can be removed.
 * Empty while the server's settings are not loaded or predate roles.
 */
export function roleSlots(
  roles: ThreadRoles | null | undefined,
  threads: ReadonlyArray<RoleListThread>,
  projects: ReadonlyArray<{
    readonly id: string;
    readonly archivedAt?: string | null;
    readonly isScratch?: boolean;
  }>,
): ReadonlyArray<RoleSlot> {
  if (roles == null) return [];
  const entries = new Map(roleListEntries(roles, threads).map((entry) => [entry.key, entry]));
  const slot = (role: RoleSlot["role"], projectId: string | null): RoleSlot => {
    const key = roleKey(role, projectId);
    const entry = entries.get(key) ?? null;
    entries.delete(key);
    return { key, role, projectId, entry, listed: true };
  };
  const listed = [
    slot("assistant", null),
    ...projects
      .filter((project) => project.archivedAt == null && project.isScratch !== true)
      .map((project) => slot("orchestrator", project.id)),
  ];
  return [
    ...listed,
    ...[...entries.values()].map((entry) => ({
      key: entry.key,
      role: entry.role,
      projectId: entry.projectId,
      entry,
      listed: false,
    })),
  ];
}

/**
 * The threads a slot offers, newest first, at most `limit`: each thread that would hold the role
 * (a live, unarchived top-level thread; for an orchestrator, of its project), without the one that
 * holds it now. A leftover slot offers none.
 */
export function roleCandidates(
  slot: RoleSlot,
  threads: ReadonlyArray<RoleListThread>,
  limit = 20,
): ReadonlyArray<RoleListThread> {
  if (!slot.listed) return [];
  // `filter` makes a copy, so `sort` leaves the caller's list alone (the phone's Hermes has no `toSorted`).
  return threads
    .filter(
      (thread) =>
        thread.id !== slot.entry?.threadId && threadRoleProblem(thread, slot.projectId) === null,
    )
    .sort((a, b) => (b.updatedAt ?? "").localeCompare(a.updatedAt ?? ""))
    .slice(0, limit);
}

/** The settings patch that gives a slot's role to `threadId` (its old holder loses it). */
export function setRolePatch(
  slot: Pick<RoleSlot, "role" | "projectId">,
  threadId: ThreadId,
): ServerSettingsPatch {
  return (
    slot.role === "assistant"
      ? { threadRoles: { assistant: threadId } }
      : { threadRoles: { orchestrators: { [slot.projectId!]: threadId } } }
  ) as ServerSettingsPatch;
}

export { type AssistantHomeServer, type AssistantHomeView } from "./assistantHome.ts";
export * from "./threadRolesAssistantFace.ts";
export { createAssistantHomeAtom } from "./threadRolesAssistantHome.ts";
