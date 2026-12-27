/**
 * Fork (calm sidebar): the phone home list's calm view, over upstream's own list items. The
 * grouping is the shared `calmPartition` (the web sidebar's rule). Upstream's shelves (working,
 * snoozed, settled) stay as they are; only the threads above them fold into "Other threads".
 * Docs: docs/fork/README.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import {
  calmPartition,
  isWaitingOnPerson,
  type ResolvedThreadRoles,
} from "@t3tools/client-runtime/state/thread-roles";
import { effectiveSnoozed } from "@t3tools/client-runtime/state/thread-settled";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Atom from "effect/reactivity/Atom";
import type { ReactNode } from "react";

import type { ThreadListShelfSpacerItem } from "../../features/threads/thread-list-shelf-anchor";
import {
  threadListRowsAreEqual,
  type ThreadListThreadRow,
} from "@t3tools/client-runtime/state/thread-list";
import { isThreadListRowItem, type ThreadListRowItem } from "../../features/threads/threadList";
import { scopedThreadKey } from "../../lib/scopedEntities";

/** The "Other threads" heading, drawn under the last role row. */
export interface CalmHomeGroup {
  readonly label: string;
  readonly waiting: string | null;
  readonly expanded: boolean;
}

export type CalmHomeLayout =
  /** Upstream's list: a search runs, or there is no assistant to leave out and calm has no role row. */
  | { readonly kind: "off" }
  | {
      readonly kind: "calm";
      readonly data: ThreadListRowItem[];
      /** The last role row, which also draws the group heading; null when nothing folds. */
      readonly groupItem: ThreadListRowItem | null;
      readonly group: CalmHomeGroup | null;
      /**
       * A calm row's key to upstream's row key at the same index. Upstream wakes the swipe rows
       * by index in its own list (onLoad and on every list change), so a calm row counts as awake
       * when the upstream row at its place is.
       */
      readonly aliases: ReadonlyMap<string, string>;
    };

const OFF: CalmHomeLayout = { kind: "off" };

type Section = "top" | "working" | "snoozed" | "settled";

function sectionAfter(item: ThreadListRowItem, section: Section): Section {
  if (item.type === "list-working-shelf") return "working";
  if (item.type === "list-snoozed-shelf") return "snoozed";
  if (item.type === "list-settled-shelf") return "settled";
  return section;
}

function shelfSection(item: ThreadListRowItem): Section | null {
  if (item.type === "list-working-shelf") return "working";
  if (item.type === "list-snoozed-shelf") return "snoozed";
  if (item.type === "list-settled-shelf") return "settled";
  return null;
}

/**
 * Upstream's shelf headers count their rows; a role row moved to the top leaves its shelf, so the
 * header counts one fewer, and a header left with none is dropped (upstream draws none at zero).
 */
function withoutMovedFromShelves(
  rows: ReadonlyArray<ThreadListRowItem>,
  moved: ReadonlyMap<Section, number>,
): ThreadListRowItem[] {
  return rows.flatMap((item): ThreadListRowItem[] => {
    // Only shelf headers carry a count (threads, pending rows and project folders do not).
    if (
      item.type !== "list-working-shelf" &&
      item.type !== "list-snoozed-shelf" &&
      item.type !== "list-settled-shelf"
    ) {
      return [item];
    }
    const section = shelfSection(item);
    const taken = section === null ? 0 : (moved.get(section) ?? 0);
    if (taken === 0) return [item];
    const count = item.count - taken;
    return count > 0 ? [{ ...item, count }] : [];
  });
}

function inFoldedShelf(thread: EnvironmentThreadShell, now: string): boolean {
  return thread.settledOverride === "settled" || effectiveSnoozed(thread, { now });
}

/** Upstream's divider rule (buildThreadListRowItems), run again on the calm order. */
function withTrailingDividers(
  rows: ReadonlyArray<ThreadListRowItem>,
  groupKey: string | null,
): ThreadListRowItem[] {
  return rows.map((entry, index) => {
    if (entry.type !== "list-thread" && entry.type !== "list-pending") return entry;
    const next = rows[index + 1];
    const showTrailingDivider =
      entry.key !== groupKey &&
      (next?.type === "list-thread" || (next?.type === "list-pending" && !next.showPendingDivider));
    if (entry.key === groupKey) return { ...entry, showTrailingDivider };
    return showTrailingDivider === entry.showTrailingDivider
      ? entry
      : { ...entry, showTrailingDivider };
  });
}

export function calmHomeLayout(input: {
  readonly items: ReadonlyArray<ThreadListRowItem>;
  readonly roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>;
  readonly enabled: boolean;
  readonly searching: boolean;
  /** Whether "Other threads" is open. */
  readonly expanded: boolean;
  /** The thread open in the side column (`scopedThreadKey`): never folded. */
  readonly openThreadKey: string | null;
  readonly now: string;
  /** The project scope's title, if one is picked. */
  readonly scopeTitle: string | null;
  /** The assistant this device shows (`scopedThreadKey`): its face is over the list, not a row in it. */
  readonly assistantKey: string | null;
}): CalmHomeLayout {
  if (input.searching || (!input.enabled && input.assistantKey === null)) return OFF;
  const threadRows: ThreadListThreadRow[] = [];
  const sectionByKey = new Map<string, Section>();
  let section: Section = "top";
  for (const item of input.items) {
    section = sectionAfter(item, section);
    if (item.type !== "list-thread") continue;
    threadRows.push(item);
    sectionByKey.set(item.key, section);
  }
  const isAssistant = (thread: EnvironmentThreadShell) =>
    scopedThreadKey(thread.environmentId, thread.id) === input.assistantKey;
  const assistantRow = threadRows.find((row) => isAssistant(row.item.thread));
  const partition = calmPartition(
    threadRows.map((row) => row.item.thread),
    input.roles,
    input.enabled,
  );
  const rowByThread = new Map(threadRows.map((row) => [row.item.thread, row]));
  // Another server's assistant is a thread like any other, as on the web.
  const roleRows =
    partition.kind === "calm"
      ? partition.roleRows.flatMap((role) =>
          role.role === "orchestrator" ? (rowByThread.get(role.thread) ?? []) : [],
        )
      : [];
  if (roleRows.length === 0 && assistantRow === undefined) return OFF;

  const outOfPlace = assistantRow === undefined ? roleRows : [assistantRow, ...roleRows];
  const roleKeys = new Set(outOfPlace.map((row) => row.key));
  // With no orchestrator on top, folding the rest would empty the list.
  const folded = threadRows.filter(
    (row) =>
      roleRows.length > 0 &&
      !roleKeys.has(row.key) &&
      sectionByKey.get(row.key) === "top" &&
      !inFoldedShelf(row.item.thread, input.now),
  );
  const hiddenKeys = new Set(roleKeys);
  if (!input.expanded) {
    for (const row of folded) {
      const thread = row.item.thread;
      if (scopedThreadKey(thread.environmentId, thread.id) !== input.openThreadKey) {
        hiddenKeys.add(row.key);
      }
    }
  }

  const lastRole = roleRows.at(-1);
  const groupKey = folded.length > 0 && lastRole !== undefined ? lastRole.key : null;
  const moved = new Map<Section, number>();
  for (const roleRow of outOfPlace) {
    const from = sectionByKey.get(roleRow.key) ?? "top";
    if (from !== "top") moved.set(from, (moved.get(from) ?? 0) + 1);
  }
  const rest = withoutMovedFromShelves(
    input.items.filter((item) => !hiddenKeys.has(item.key)),
    moved,
  );
  const data = withTrailingDividers([...roleRows, ...rest], groupKey);
  const groupItem = groupKey === null ? null : (data[roleRows.length - 1] ?? null);
  const waitingCount = folded.filter((row) => isWaitingOnPerson(row.item.thread)).length;
  const group: CalmHomeGroup | null =
    groupItem === null
      ? null
      : {
          label:
            input.scopeTitle === null
              ? `Other threads (${folded.length})`
              : `Other threads in ${input.scopeTitle} (${folded.length})`,
          waiting: waitingCount === 0 ? null : `${waitingCount} waiting`,
          expanded: input.expanded,
        };
  const aliases = new Map<string, string>();
  data.forEach((row, index) => {
    const upstream = input.items[index];
    if (upstream !== undefined && upstream.key !== row.key) aliases.set(row.key, upstream.key);
  });
  return {
    kind: "calm",
    data,
    groupItem,
    group,
    aliases,
  };
}

/** A calm row is awake when upstream's activation holds its key, or the upstream row at its index. */
export function calmRowIsActive(
  aliases: ReadonlyMap<string, string>,
  isActive: (key: string) => boolean,
  key: string,
): boolean {
  if (isActive(key)) return true;
  const alias = aliases.get(key);
  return alias !== undefined && isActive(alias);
}

/**
 * Opening or folding the group changes only calm rows, so upstream wakes nothing: wake the next
 * layout's rows in the awake index window, widened by the rows the group adds or removes. Null when
 * no row is awake. `rowIsActive` tests a `current` row with its aliases (`calmRowIsActive`).
 */
export function calmGroupWakeKeys(
  current: Extract<CalmHomeLayout, { kind: "calm" }>,
  next: CalmHomeLayout,
  rowIsActive: (key: string) => boolean,
): string[] | null {
  if (next.kind !== "calm") return null;
  let first = -1;
  let last = -1;
  current.data.forEach((row, index) => {
    if (!rowIsActive(row.key)) return;
    if (first === -1) first = index;
    last = index;
  });
  if (first === -1) return null;
  const change = next.data.length - current.data.length;
  return next.data
    .slice(Math.max(0, first + Math.min(0, change)), last + 1 + Math.max(0, change))
    .map((row) => row.key);
}

const NO_CALM_ROLES = Atom.make<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>(new Map());

/** The roles the hook reads: the phone's roles atom while calm is on, else an empty constant. */
export function calmRolesAtom(
  enabled: boolean,
  roles: Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>>,
): Atom.Atom<ReadonlyMap<EnvironmentId, ResolvedThreadRoles>> {
  return enabled ? roles : NO_CALM_ROLES;
}

const GROUP_BY_ITEM = new WeakMap<ThreadListRowItem, CalmHomeGroup>();

function sameGroup(a: CalmHomeGroup | undefined, b: CalmHomeGroup | undefined): boolean {
  if (a === b) return true;
  if (a === undefined || b === undefined) return false;
  return a.label === b.label && a.waiting === b.waiting && a.expanded === b.expanded;
}

/**
 * An item of upstream's home list: its rows plus the shelf spacer it inserts. Calm's own `data`
 * holds no spacer, but its props sit on upstream's list, so they take the list's item type.
 */
export type CalmHomeListItem = ThreadListRowItem | ThreadListShelfSpacerItem;

/** Upstream's row equality, plus the group heading the last role row draws. */
export function calmHomeItemsAreEqual(a: CalmHomeListItem, b: CalmHomeListItem): boolean {
  if (!isThreadListRowItem(a) || !isThreadListRowItem(b)) return a.type === b.type;
  return threadListRowsAreEqual(a, b) && sameGroup(GROUP_BY_ITEM.get(a), GROUP_BY_ITEM.get(b));
}

function calmItemType(item: CalmHomeListItem): string {
  if (!isThreadListRowItem(item)) return item.type;
  return GROUP_BY_ITEM.has(item) ? "fork-calm-group-row" : item.type;
}

export interface CalmHomeListProps<Info extends { readonly item: CalmHomeListItem }> {
  readonly data?: ThreadListRowItem[];
  readonly renderItem?: (info: Info) => ReactNode;
  readonly getItemType?: (item: CalmHomeListItem) => string;
  readonly itemsAreEqual?: (a: CalmHomeListItem, b: CalmHomeListItem) => boolean;
}

/**
 * The props spread after upstream's own on the home list: `{}` while calm is off, so the list is
 * upstream's. Upstream's onLoad, extraData, header and footer are set after the spread and stay.
 */
export function calmHomeListProps<Info extends { readonly item: CalmHomeListItem }>(
  layout: CalmHomeLayout,
  render: (info: Info, group: CalmHomeGroup | null) => ReactNode,
): CalmHomeListProps<Info> {
  if (layout.kind === "off") return {};
  const { groupItem, group } = layout;
  if (groupItem !== null && group !== null) GROUP_BY_ITEM.set(groupItem, group);
  return {
    data: layout.data,
    renderItem: (info) => render(info, info.item === groupItem ? group : null),
    getItemType: calmItemType,
    itemsAreEqual: calmHomeItemsAreEqual,
  };
}

/** A stored switch value: only the exact text "true" is on; missing or anything else is off. */
export function readCalmFlag(raw: string | null | undefined): boolean {
  return raw === "true";
}

export function writeCalmFlag(value: boolean): string {
  return value ? "true" : "false";
}
