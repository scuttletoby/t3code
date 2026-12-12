/**
 * Fork (host tools, fork issue 885, host-tools.md §4.3 rule 9): the thread menu's "Outside input"
 * item. A click marks or unmarks that one thread in `hostToolsOutsideInput` (a one-thread save, so
 * another window's marks stay). The item shows a mark the thread gets from a thread above it or from
 * `"*"`, which only that mark's own removal lifts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type ContextMenuItem,
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  HOST_TOOLS_OUTSIDE_INPUT_MAX,
  type HostToolsOutsideInput,
  type HostToolsSettings,
  MCP_PROFILE_MAX_LINEAGE,
  type OrchestrationV2ThreadShell,
  type ServerSettingsPatch,
} from "@t3tools/contracts";

/** What the item reads of a thread shell (the client's shells of one environment). */
export type OutsideInputShell = Pick<OrchestrationV2ThreadShell, "id" | "title" | "lineage">;

/** What the item reads of the server settings. */
export interface OutsideInputSettings {
  readonly hostTools: Pick<HostToolsSettings, "projects">;
  readonly hostToolsOutsideInput: HostToolsOutsideInput;
}

/** A mark the thread gets from elsewhere: `*`, a thread above it, or one above it not loaded here. */
export type OutsideInputThrough =
  | { readonly _tag: "Every" }
  | { readonly _tag: "Above"; readonly title: string }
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
  let parentId = byId.get(threadId)?.lineage.parentThreadId ?? null;
  // The server counts a parent it cannot read, a repeat or one past the limit as marked.
  for (let depth = 1; parentId !== null; depth++) {
    const parent = byId.get(parentId);
    if (parent === undefined || seen.has(parentId) || depth > MCP_PROFILE_MAX_LINEAGE) {
      return { _tag: "NotLoaded" };
    }
    if (Object.hasOwn(marks, parentId)) return { _tag: "Above", title: parent.title };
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

const OUTSIDE_INPUT_MENU = "host-tools:outside-input";
export type OutsideInputMenuId = typeof OUTSIDE_INPUT_MENU;

const OUTSIDE_INPUT_NOTE =
  "For a thread that mostly reads outside text (outside contributions, public issues, web research): it and the threads it starts get only the host tools that read.";

function throughText(through: OutsideInputThrough): string {
  switch (through._tag) {
    case "Every":
      return 'Every thread is marked ("*" in settings.json), this one too.';
    case "Above":
      return `Marked through "${through.title}", a thread above it: remove the mark there.`;
    case "NotLoaded":
      return "A thread above it is not loaded here, so its mark cannot be shown; the server counts a thread above it that it cannot read as marked.";
  }
}

/** One line on what a click does, or why it does nothing. */
function outsideInputDetail(state: OutsideInputMenuState): string {
  const through = state.through === null ? null : throughText(state.through);
  const byThread = through !== null && state.through?._tag !== "NotLoaded";
  if (state.marked) {
    const left = byThread ? ` It stays marked: ${through}` : "";
    const click = state.canWrite ? ` Click to remove its mark.${left}` : "";
    return `Marked. ${OUTSIDE_INPUT_NOTE}${click}`;
  }
  if (byThread) return `${through} ${OUTSIDE_INPUT_NOTE}`;
  if (state.full) {
    return `${HOST_TOOLS_OUTSIDE_INPUT_MAX} threads are marked already: remove old marks in settings.json first.`;
  }
  const notLoaded = through === null ? "" : ` ${through}`;
  return `${OUTSIDE_INPUT_NOTE}${state.canWrite ? " Click to mark it." : ""}${notLoaded}`;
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
      id: OUTSIDE_INPUT_MENU,
      label: "Outside input",
      detail: outsideInputDetail(state),
      checked: state.marked || byThread,
      ...(canClick ? {} : { disabled: true }),
    },
  ];
}

/** True for this item's id. */
export const isOutsideInputMenuAction = (id: string): id is OutsideInputMenuId =>
  id === OUTSIDE_INPUT_MENU;

/** The save a click sends, from the marks as they are at the click: the thread's own mark only. */
export const outsideInputMenuPatch = (
  marks: HostToolsOutsideInput,
  threadId: string,
): ServerSettingsPatch => ({
  hostToolsOutsideInput: { [threadId]: Object.hasOwn(marks, threadId) ? null : true },
});
