/**
 * Fork (calm sidebar): which rows the web sidebar's own list keeps in the calm view; the grouping is
 * the shared `calmPartition`. Snoozed and settled threads stay in upstream's shelves, the open
 * thread is never folded away, and a search sees every thread. Docs: docs/fork/README.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { scopedThreadKey, scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";
import { effectiveSnoozed } from "@t3tools/client-runtime/state/thread-settled";
import {
  type CalmRoleRow,
  calmPartition,
  isWaitingOnPerson,
  type ResolvedThreadRoles,
  threadRole,
} from "@t3tools/client-runtime/state/thread-roles";
import { resolveThreadListSection } from "@t3tools/client-runtime/state/thread-list";
import type { EnvironmentId } from "@t3tools/contracts";

// The device default already groups role threads. Only an explicit opt-in needs setup help.
export const CALM_HINT_KEY = "t3code:fork:calm-sidebar:explicitly-enabled";

export const calmThreadKey = (thread: Pick<EnvironmentThreadShell, "environmentId" | "id">) =>
  scopedThreadKey(scopeThreadRef(thread.environmentId, thread.id));

export type CalmSidebarView =
  /** Upstream's list: calm is off with no assistant kept, a search runs, or there are no threads. */
  | { readonly kind: "off" }
  /**
   * A server keeps an assistant (`assistant.enabled`) and calm is off or has no orchestrator to put
   * on top: upstream's list without its thread, which has its place in the corner of every page
   * (fork/assistantPanel).
   */
  | {
      readonly kind: "assistant";
      readonly roleRows: ReadonlyArray<CalmRoleRow<EnvironmentThreadShell>>;
    }
  /** Calm is on, but no listed thread holds a role: the whole list, and a hint. */
  | { readonly kind: "no-roles" }
  | {
      readonly kind: "calm";
      readonly roleRows: ReadonlyArray<CalmRoleRow<EnvironmentThreadShell>>;
      /** The threads folded into "Other threads", in list order. */
      readonly folded: ReadonlyArray<EnvironmentThreadShell>;
      /**
       * Sub-orchestrators (fork issue 1533) and gardeners (fork issue 1548): never listed, also
       * not pinned, settled or snoozed; their orchestrator's side panel lists them. A search still
       * finds them.
       */
      readonly underOrchestrators: ReadonlyArray<EnvironmentThreadShell>;
      /** How many folded threads wait on the person (approval, question, guest message). */
      readonly waitingCount: number;
      /** The time "snoozed now" was read at. */
      readonly now: string;
    };

/** In a shelf upstream folds by itself (settled or snoozed now), so calm leaves it there. */
function inFoldedShelf(thread: EnvironmentThreadShell, now: string): boolean {
  return thread.settledOverride === "settled" || effectiveSnoozed(thread, { now });
}

/**
 * Adds any kept assistant (which lives in Scratch) excluded only by a project scope: it holds a role
 * in every scope, so calm folds the scope's threads as it does without one.
 */
export function includeKeptAssistants(
  scopedVisible: ReadonlyArray<EnvironmentThreadShell>,
  listedThreads: ReadonlyArray<EnvironmentThreadShell>,
  roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>,
  assistantOn: ReadonlySet<EnvironmentId>,
): ReadonlyArray<EnvironmentThreadShell> {
  if (assistantOn.size === 0) return scopedVisible;
  const seen = new Set(scopedVisible.map(calmThreadKey));
  const extras = listedThreads.filter(
    (thread) =>
      !seen.has(calmThreadKey(thread)) &&
      assistantOn.has(thread.environmentId) &&
      threadRole(thread, roles.get(thread.environmentId)) === "assistant",
  );
  return extras.length === 0 ? scopedVisible : [...extras, ...scopedVisible];
}

/** Drops the assistant role for any server whose assistant is off when `assistantOn` is given. */
function rolesForCalm(
  roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>,
  assistantOn: ReadonlySet<EnvironmentId> | undefined,
): ReadonlyMap<EnvironmentId, ResolvedThreadRoles> {
  if (assistantOn === undefined) return roles;
  const filtered = new Map<EnvironmentId, ResolvedThreadRoles>();
  for (const [environmentId, value] of roles) {
    if (value.assistant !== null && !assistantOn.has(environmentId)) {
      if (value.orchestrators.size > 0) {
        filtered.set(environmentId, { ...value, assistant: null });
      }
    } else {
      filtered.set(environmentId, value);
    }
  }
  return filtered;
}

/**
 * The calm view of `visible`, the threads the sidebar lists (with calm on: scope applied plus any
 * kept assistant, no archived or child rows; off: every listed thread, so the kept assistant is
 * found in any scope). `roles` are the resolved roles of every server.
 */
export function calmSidebarView(input: {
  readonly visible: ReadonlyArray<EnvironmentThreadShell>;
  readonly roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>;
  readonly enabled: boolean;
  readonly searching: boolean;
  /** The servers whose assistant is on (`assistant.enabled`); off leaves its thread an ordinary row. */
  readonly assistantOn?: ReadonlySet<EnvironmentId>;
  /** For "snoozed now"; the clock by default. */
  readonly now?: string;
}): CalmSidebarView {
  if (input.searching) return { kind: "off" };
  if (!input.enabled) return keptAssistantView(input);
  const partition = calmPartition(
    input.visible,
    rolesForCalm(input.roles, input.assistantOn),
    input.enabled,
  );
  if (partition.kind !== "calm") return { kind: partition.kind };
  // Only an assistant, which has no row: with nothing on top, folding the rest would empty the list.
  if (!partition.roleRows.some((row) => row.role === "orchestrator")) {
    return keptAssistantView(input);
  }
  const now = input.now ?? new Date().toISOString();
  const folded = partition.otherThreads.filter((thread) => !inFoldedShelf(thread, now));
  return {
    kind: "calm",
    roleRows: partition.roleRows,
    folded,
    underOrchestrators: [...partition.subOrchestrators, ...partition.gardeners],
    waitingCount: folded.filter(isWaitingOnPerson).length,
    now,
  };
}

/** No calm rows: the kept assistants' threads left out, or upstream's list when there is none. */
function keptAssistantView(input: Parameters<typeof calmSidebarView>[0]): CalmSidebarView {
  const on = input.assistantOn;
  if (on === undefined || on.size === 0) return { kind: "off" };
  const roleRows = input.visible.flatMap((thread) =>
    on.has(thread.environmentId) &&
    threadRole(thread, input.roles.get(thread.environmentId)) === "assistant"
      ? [{ thread, role: "assistant" as const }]
      : [],
  );
  if (roleRows.length === 0) return { kind: "off" };
  return { kind: "assistant", roleRows };
}

/** The list section a role row is drawn as: its own state, so its row actions stay right. */
export type CalmRowSection = "pinned" | "active" | "snoozed" | "settled";

/** A role row as the sidebar draws it and its list holds it. */
export interface CalmListRow {
  readonly thread: EnvironmentThreadShell;
  readonly section: CalmRowSection;
}

/** Upstream's own rule (`resolveThreadListSection`): snoozed first, then settled, then pinned. */
function calmRowSection(thread: EnvironmentThreadShell, now: string): CalmRowSection {
  const section = resolveThreadListSection({
    snoozed: effectiveSnoozed(thread, { now }),
    settled: thread.settledOverride === "settled",
    pinned: thread.pinnedAt != null,
  });
  // Upstream's "working" is a shelf of active rows; role rows have no shelf.
  return section === "working" ? "active" : section;
}

/** The role rows as they are drawn: the orchestrators. The assistant is in the corner, not here. */
export function calmListRows(view: CalmSidebarView): ReadonlyArray<CalmListRow> {
  if (view.kind !== "calm") return [];
  return view.roleRows
    .filter((row) => row.role === "orchestrator")
    .map((row) => ({ thread: row.thread, section: calmRowSection(row.thread, view.now) }));
}

/**
 * The thread keys the sidebar's own list leaves out: the role rows (drawn on top, or the assistant
 * in its corner), the sub-orchestrators and gardeners and, while the group is closed, the folded
 * threads but the open one (`routeRowThreadKey`).
 */
export function calmHiddenKeys(
  view: CalmSidebarView,
  expanded: boolean,
  routeRowThreadKey: string | null,
): ReadonlySet<string> {
  if (view.kind !== "calm" && view.kind !== "assistant") return EMPTY_KEYS;
  const hidden = new Set(view.roleRows.map((row) => calmThreadKey(row.thread)));
  if (view.kind === "calm") {
    for (const thread of view.underOrchestrators) hidden.add(calmThreadKey(thread));
  }
  if (view.kind === "calm" && !expanded) {
    for (const thread of view.folded) {
      const key = calmThreadKey(thread);
      if (key !== routeRowThreadKey) hidden.add(key);
    }
  }
  return hidden;
}

const EMPTY_KEYS: ReadonlySet<string> = new Set();

/** The group's heading: "Other threads (N)", and "W waiting" when one waits on the person. */
export function calmGroupText(view: Extract<CalmSidebarView, { kind: "calm" }>): {
  readonly label: string;
  readonly waiting: string | null;
} {
  return {
    label: `Other threads (${view.folded.length})`,
    waiting: view.waitingCount === 0 ? null : `${view.waitingCount} waiting`,
  };
}
