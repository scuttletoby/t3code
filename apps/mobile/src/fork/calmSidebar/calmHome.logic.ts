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
import type { EnvironmentId } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import type { ReactNode } from "react";

import { registerThreadDismissal } from "../../features/home/thread-dismissal";
import type { ThreadListV2ShelfSpacerItem } from "../../features/threads/thread-list-shelf-anchor";
import {
  isThreadListV2ListItem,
  threadHasUnseenCompletion,
  threadListV2ListItemsAreEqual,
  type ThreadListV2ListItem,
  type ThreadListV2ThreadListItem,
} from "../../features/threads/threadListV2";
import { scopedThreadKey } from "../../lib/scopedEntities";

/**
 * An assistant's role row drawn as a card: upstream's row inside, the assistant's face and name
 * above it, and a badge when the assistant has something for the person. Each connected
 * environment's assistant gets its own card.
 */
export interface AssistantCard {
  readonly badge: AssistantCardBadge | null;
  /** Upstream's swipe dismissal key for the row (`environmentId:threadId`). */
  readonly threadKey: string;
}

/**
 * The card hides its frame while upstream swipes its row away (archive or delete), so no empty card
 * stays behind the collapsed row; a failed command restores the row and the frame.
 */
export function registerAssistantCardDismissal(
  threadKey: string,
  setHidden: (hidden: boolean) => void,
): () => void {
  return registerThreadDismissal(threadKey, () => {
    setHidden(true);
    return { finished: Promise.resolve(), restore: () => setHidden(false) };
  });
}

export type AssistantCardBadge = "Waiting on you" | "New reply";

/**
 * Waiting on you: an approval, a question or a guest message (the calm view's waiting rule). New
 * reply: the latest run finished after the person last opened the thread (upstream's unread rule).
 */
export function assistantCardBadge(thread: EnvironmentThreadShell): AssistantCardBadge | null {
  if (isWaitingOnPerson(thread)) return "Waiting on you";
  return threadHasUnseenCompletion(thread) ? "New reply" : null;
}

/** The "Other threads" heading, drawn under the last role row. */
export interface CalmHomeGroup {
  readonly label: string;
  readonly waiting: string | null;
  readonly expanded: boolean;
}

export type CalmHomeLayout =
  /** Upstream's list: calm is off, a search runs, or no listed thread holds a role. */
  | { readonly kind: "off" }
  | {
      readonly kind: "calm";
      readonly data: ThreadListV2ListItem[];
      /** The last role row, which also draws the group heading; null when nothing folds. */
      readonly groupItem: ThreadListV2ListItem | null;
      readonly group: CalmHomeGroup | null;
      /** Each listed assistant's role row, drawn as a card; empty when the card switch is off. */
      readonly cards: ReadonlyMap<ThreadListV2ListItem, AssistantCard>;
      /**
       * A calm row's key to upstream's row key at the same index. Upstream wakes the swipe rows
       * by index in its own list (onLoad and on every list change), so a calm row counts as awake
       * when the upstream row at its place is.
       */
      readonly aliases: ReadonlyMap<string, string>;
    };

const OFF: CalmHomeLayout = { kind: "off" };

type Section = "top" | "working" | "snoozed" | "settled";

function sectionAfter(item: ThreadListV2ListItem, section: Section): Section {
  if (item.type === "v2-working-shelf") return "working";
  if (item.type === "v2-snoozed-shelf") return "snoozed";
  if (item.type === "v2-settled-shelf") return "settled";
  return section;
}

function shelfSection(item: ThreadListV2ListItem): Section | null {
  if (item.type === "v2-working-shelf") return "working";
  if (item.type === "v2-snoozed-shelf") return "snoozed";
  if (item.type === "v2-settled-shelf") return "settled";
  return null;
}

/**
 * Upstream's shelf headers count their rows; a role row moved to the top leaves its shelf, so the
 * header counts one fewer, and a header left with none is dropped (upstream draws none at zero).
 */
function withoutMovedFromShelves(
  rows: ReadonlyArray<ThreadListV2ListItem>,
  moved: ReadonlyMap<Section, number>,
): ThreadListV2ListItem[] {
  return rows.flatMap((item): ThreadListV2ListItem[] => {
    // Only shelf headers carry a count (threads, pending rows and project folders do not).
    if (
      item.type !== "v2-working-shelf" &&
      item.type !== "v2-snoozed-shelf" &&
      item.type !== "v2-settled-shelf"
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

/** Upstream's divider rule (buildThreadListV2ListItems), run again on the calm order. */
function withTrailingDividers(
  rows: ReadonlyArray<ThreadListV2ListItem>,
  groupKey: string | null,
): ThreadListV2ListItem[] {
  return rows.map((entry, index) => {
    if (entry.type !== "v2-thread" && entry.type !== "v2-pending") return entry;
    const next = rows[index + 1];
    const showTrailingDivider =
      entry.key !== groupKey &&
      (next?.type === "v2-thread" || (next?.type === "v2-pending" && !next.showPendingDivider));
    if (entry.key === groupKey) return { ...entry, showTrailingDivider };
    return showTrailingDivider === entry.showTrailingDivider
      ? entry
      : { ...entry, showTrailingDivider };
  });
}

export function calmHomeLayout(input: {
  readonly items: ReadonlyArray<ThreadListV2ListItem>;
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
  /** This device's assistant chat view switch: draw the assistant's role row as a card. */
  readonly assistantCard: boolean;
}): CalmHomeLayout {
  if (!input.enabled || input.searching) return OFF;
  const threadRows: ThreadListV2ThreadListItem[] = [];
  const sectionByKey = new Map<string, Section>();
  let section: Section = "top";
  for (const item of input.items) {
    section = sectionAfter(item, section);
    if (item.type !== "v2-thread") continue;
    threadRows.push(item);
    sectionByKey.set(item.key, section);
  }
  const partition = calmPartition(
    threadRows.map((row) => row.item.thread),
    input.roles,
    true,
  );
  if (partition.kind !== "calm") return OFF;

  const rowByThread = new Map(threadRows.map((row) => [row.item.thread, row]));
  const roleRows = partition.roleRows.flatMap((role) => rowByThread.get(role.thread) ?? []);
  const roleKeys = new Set(roleRows.map((row) => row.key));
  const folded = threadRows.filter(
    (row) =>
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
  for (const roleRow of roleRows) {
    const from = sectionByKey.get(roleRow.key) ?? "top";
    if (from !== "top") moved.set(from, (moved.get(from) ?? 0) + 1);
  }
  const rest = withoutMovedFromShelves(
    input.items.filter((item) => !hiddenKeys.has(item.key)),
    moved,
  );
  const data = withTrailingDividers([...roleRows, ...rest], groupKey);
  const cards = new Map<ThreadListV2ListItem, AssistantCard>();
  const assistantRows = input.assistantCard
    ? partition.roleRows.filter((role) => role.role === "assistant")
    : [];
  for (const assistantRow of assistantRows) {
    const cardKey = rowByThread.get(assistantRow.thread)?.key;
    const cardIndex = cardKey === undefined ? -1 : data.findIndex((item) => item.key === cardKey);
    const cardSource = data[cardIndex];
    if (cardSource?.type !== "v2-thread") continue;
    // A fresh object, as the group row is: the row type and equality key off the object.
    const cardItem = { ...cardSource };
    data[cardIndex] = cardItem;
    const thread = cardItem.item.thread;
    cards.set(cardItem, {
      badge: assistantCardBadge(thread),
      threadKey: `${thread.environmentId}:${thread.id}`,
    });
  }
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
    cards,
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

const GROUP_BY_ITEM = new WeakMap<ThreadListV2ListItem, CalmHomeGroup>();
const CARD_BY_ITEM = new WeakMap<ThreadListV2ListItem, AssistantCard>();

function sameGroup(a: CalmHomeGroup | undefined, b: CalmHomeGroup | undefined): boolean {
  if (a === b) return true;
  if (a === undefined || b === undefined) return false;
  return a.label === b.label && a.waiting === b.waiting && a.expanded === b.expanded;
}

function sameCard(a: AssistantCard | undefined, b: AssistantCard | undefined): boolean {
  if (a === undefined || b === undefined) return a === b;
  return a.badge === b.badge && a.threadKey === b.threadKey;
}

/** Upstream's row equality, plus the group heading the last role row draws and the card. */
/**
 * An item of upstream's home list: its rows plus the shelf spacer it inserts. Calm's own `data`
 * holds no spacer, but its props sit on upstream's list, so they take the list's item type.
 */
export type CalmHomeListItem = ThreadListV2ListItem | ThreadListV2ShelfSpacerItem;

export function calmHomeItemsAreEqual(a: CalmHomeListItem, b: CalmHomeListItem): boolean {
  if (!isThreadListV2ListItem(a) || !isThreadListV2ListItem(b)) return a.type === b.type;
  return (
    threadListV2ListItemsAreEqual(a, b) &&
    sameGroup(GROUP_BY_ITEM.get(a), GROUP_BY_ITEM.get(b)) &&
    sameCard(CARD_BY_ITEM.get(a), CARD_BY_ITEM.get(b))
  );
}

function calmItemType(item: CalmHomeListItem): string {
  if (!isThreadListV2ListItem(item)) return item.type;
  const grouped = GROUP_BY_ITEM.has(item);
  if (CARD_BY_ITEM.has(item)) {
    return grouped ? "fork-calm-assistant-card-group-row" : "fork-calm-assistant-card";
  }
  return grouped ? "fork-calm-group-row" : item.type;
}

export interface CalmHomeListProps<Info extends { readonly item: CalmHomeListItem }> {
  readonly data?: ThreadListV2ListItem[];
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
  render: (info: Info, group: CalmHomeGroup | null, card: AssistantCard | null) => ReactNode,
): CalmHomeListProps<Info> {
  if (layout.kind === "off") return {};
  const { groupItem, group, cards } = layout;
  if (groupItem !== null && group !== null) GROUP_BY_ITEM.set(groupItem, group);
  for (const [cardItem, card] of cards) CARD_BY_ITEM.set(cardItem, card);
  return {
    data: layout.data,
    renderItem: (info) => {
      const card = isThreadListV2ListItem(info.item) ? cards.get(info.item) : undefined;
      return render(info, info.item === groupItem ? group : null, card ?? null);
    },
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
