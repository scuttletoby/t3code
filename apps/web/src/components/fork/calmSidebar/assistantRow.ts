/**
 * Fork (assistant): the assistant's own look for its row on top of the sidebar. Upstream's card
 * starts with the project's icon and name and ends with the provider's logo. The assistant lives in
 * Scratch, so its card read as a "No project" folder holding it, and Claude's still logo as a
 * spinner (fork issue 1597); one assistant for all devices (1598) names no machine either.
 */
import { cloneElement, isValidElement, type ComponentProps, type ReactNode } from "react";

import { SortableThreadRow } from "../../sidebar/SidebarThreadRow";
import type { SidebarRowLayout, SidebarRowToken } from "../../sidebar/sidebarRowLayout";

const NOT_SHOWN: ReadonlySet<SidebarRowToken["id"]> = new Set([
  "projectIcon",
  "projectName",
  "agents",
  "environment",
]);

/** The rows are memoized on their props, so one sidebar layout always gives the same row layout. */
const rowLayouts = new WeakMap<SidebarRowLayout, SidebarRowLayout>();

/** `layout` without the project and the provider; the name leads the first line in their place. */
function assistantRowLayout(layout: SidebarRowLayout): SidebarRowLayout {
  const known = rowLayouts.get(layout);
  if (known !== undefined) return known;
  const kept = (tokens: ReadonlyArray<SidebarRowToken>) =>
    tokens.filter((token) => !NOT_SHOWN.has(token.id) && token.id !== "title");
  const title = [...layout.top, ...layout.middle, ...layout.bottom].filter(
    (token) => token.id === "title",
  );
  const row: SidebarRowLayout = {
    ...layout,
    top: [...title, ...kept(layout.top)],
    middle: kept(layout.middle),
    bottom: kept(layout.bottom),
  };
  rowLayouts.set(layout, row);
  return row;
}

/** The sidebar's row component, or upstream's `memo` of it (`{ type: SortableThreadRow }`). */
const isThreadRow = (type: unknown) =>
  type === SortableThreadRow ||
  (typeof type === "object" && type !== null && "type" in type && type.type === SortableThreadRow);

/** The list's own row for the assistant's thread, drawn with the assistant's layout. */
export function assistantRow(row: ReactNode): ReactNode {
  if (!isValidElement<ComponentProps<typeof SortableThreadRow>>(row) || !isThreadRow(row.type)) {
    return row;
  }
  return cloneElement(row, {
    layout: assistantRowLayout(row.props.layout),
    // Also read out in the row's label.
    projectDisplayName: null,
  });
}
