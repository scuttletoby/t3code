/**
 * Fork (host tools, fork issue 885, host-tools.md §4.3 rule 9): the thread menu's "Outside input"
 * item. A click marks or unmarks that one thread in `hostToolsOutsideInput`, whichever the item said
 * (a one-thread save, so another window's marks stay). The item shows a mark the thread gets from a thread above it or from
 * `"*"`, which only that mark's own removal lifts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { type ContextMenuItem } from "@t3tools/contracts/ipc";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import {
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  HOST_TOOLS_OUTSIDE_INPUT_MAX,
  type HostToolsOutsideInput,
  type HostToolsSettings,
  MCP_PROFILE_MAX_LINEAGE,
  type ServerSettingsPatch,
} from "@t3tools/contracts/settings";

/** What the item reads of a thread shell (the client's shells of one environment). */
export type OutsideInputShell = Pick<OrchestrationV2ThreadShell, "id" | "title" | "lineage">;

/** What the item reads of the server settings. */
export interface OutsideInputSettings {
  readonly hostTools: Pick<HostToolsSettings, "projects">;
  readonly hostToolsOutsideInput: HostToolsOutsideInput;
}

/**
 * A mark the thread gets from elsewhere: `*`, or a thread above it (no title for one not loaded
 * here: archived or deleted). `NotLoaded`: a thread above is not loaded, and no mark is known.
 */
export type OutsideInputThrough =
  | { readonly _tag: "Every" }
  | { readonly _tag: "Above"; readonly title: string | null }
  | { readonly _tag: "NotLoaded" };

export interface OutsideInputMenuState {
  readonly threadId: string;
  /** The thread's own mark. */
  readonly marked: boolean;
  readonly through: OutsideInputThrough | null;
  /** The 500 marks are taken: a new mark is refused, so the item cannot add one. */
  readonly full: boolean;
  /** False for a client that may not change settings: the item then only shows the mark. */
  readonly canWrite: boolean;
}

/** The first mark up the thread's parents, as the server's check reads its lineage. */
function markAbove(
  marks: HostToolsOutsideInput,
  threadId: string,
  shells: ReadonlyArray<OutsideInputShell>,
): OutsideInputThrough | null {
  if (Object.hasOwn(marks, HOST_TOOLS_OUTSIDE_INPUT_ALL)) return { _tag: "Every" };
  const byId = new Map(shells.map((shell) => [shell.id as string, shell]));
  const seen = new Set<string>([threadId]);
  const lineage = byId.get(threadId)?.lineage;
  let parentId = lineage?.parentThreadId ?? null;
  // The server counts a parent it cannot read, a repeat or one past the limit as marked.
  for (let depth = 1; parentId !== null; depth++) {
    const parent = byId.get(parentId);
    if (Object.hasOwn(marks, parentId)) return { _tag: "Above", title: parent?.title ?? null };
    if (parent === undefined || seen.has(parentId) || depth > MCP_PROFILE_MAX_LINEAGE) {
      // Past an archived or deleted parent only the top thread's id is still known here.
      const rootId = lineage?.rootThreadId;
      return rootId !== undefined && rootId !== threadId && Object.hasOwn(marks, rootId)
        ? { _tag: "Above", title: byId.get(rootId)?.title ?? null }
        : { _tag: "NotLoaded" };
    }
    seen.add(parentId);
    parentId = parent.lineage.parentThreadId;
  }
  return null;
}

/**
 * The item's state, or none while it has nothing to do on this machine: no project may use host
 * tools and no thread is marked (marks are kept for later, so one already there still shows).
 */
export function outsideInputMenuState(
  settings: OutsideInputSettings,
  threadId: string,
  shells: ReadonlyArray<OutsideInputShell>,
  canWrite: boolean,
): OutsideInputMenuState | undefined {
  const marks = settings.hostToolsOutsideInput;
  const count = Object.keys(marks).length;
  if (count === 0 && settings.hostTools.projects.length === 0) return undefined;
  const marked = Object.hasOwn(marks, threadId);
  return {
    threadId,
    marked,
    // While no thread is marked, nothing above can be, and the server refuses nothing.
    through: count === 0 ? null : markAbove(marks, threadId, shells),
    full: !marked && count >= HOST_TOOLS_OUTSIDE_INPUT_MAX,
    canWrite,
  };
}

// One id per direction: a click does what the item said, even when the mark changed since.
const OUTSIDE_INPUT_MARK = "host-tools:outside-input:mark";
const OUTSIDE_INPUT_UNMARK = "host-tools:outside-input:unmark";
export type OutsideInputMenuId = typeof OUTSIDE_INPUT_MARK | typeof OUTSIDE_INPUT_UNMARK;

/** Short enough that a title in wide letters still leaves the label its full width. */
const TITLE_MAX = 13;

function shortTitle(title: string): string {
  const letters = Array.from(title);
  return letters.length <= TITLE_MAX ? title : `${letters.slice(0, TITLE_MAX - 1).join("")}…`;
}

function throughText(through: Exclude<OutsideInputThrough, { _tag: "NotLoaded" }>): string {
  if (through._tag === "Every") return 'Every thread is marked ("*")';
  return through.title === null
    ? "Marked by a thread above, not loaded"
    : `Marked by "${shortTitle(through.title)}"`;
}

/**
 * What a click does, or why it does nothing. Kept to a few words: the web menu never shrinks the
 * detail, so a long one squeezes the label away, and the desktop menu puts it in the label.
 */
function outsideInputDetail(state: OutsideInputMenuState): string {
  const { through } = state;
  const byThread = through !== null && through._tag !== "NotLoaded";
  if (state.marked) {
    if (!state.canWrite) return "Marked";
    if (!byThread) return "Marked. Click to remove the mark";
    return `Click to remove; ${through._tag === "Every" ? '"*" still marks it' : "still marked above"}`;
  }
  if (byThread) return throughText(through);
  if (state.full) return `${HOST_TOOLS_OUTSIDE_INPUT_MAX} marks taken: remove old ones`;
  if (through !== null) return `May be marked above${state.canWrite ? ". Click to mark" : ""}`;
  return state.canWrite ? "Click to mark: host tools only read" : "Not marked";
}

/** The thread menu's item: checked while the thread counts as marked. */
export function outsideInputMenuItems(
  state: OutsideInputMenuState | undefined,
): ReadonlyArray<ContextMenuItem<OutsideInputMenuId>> {
  if (state === undefined) return [];
  const byThread = state.through !== null && state.through._tag !== "NotLoaded";
  // Only the thread's own mark can be changed here; a new one is refused past the 500 marks.
  const canClick = state.canWrite && (state.marked || (!byThread && !state.full));
  return [
    {
      id: state.marked ? OUTSIDE_INPUT_UNMARK : OUTSIDE_INPUT_MARK,
      label: "Outside input",
      detail: outsideInputDetail(state),
      checked: state.marked || byThread,
      ...(canClick ? {} : { disabled: true }),
    },
  ];
}

/** True for this item's ids. */
export const isOutsideInputMenuAction = (id: string): id is OutsideInputMenuId =>
  id === OUTSIDE_INPUT_MARK || id === OUTSIDE_INPUT_UNMARK;

/** The save a click sends: the direction the item showed, for the thread's own mark only. */
export const outsideInputMenuPatch = (
  threadId: string,
  action: OutsideInputMenuId,
): ServerSettingsPatch => ({
  hostToolsOutsideInput: { [threadId]: action === OUTSIDE_INPUT_MARK ? true : null },
});
