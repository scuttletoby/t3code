/**
 * Fork (calm sidebar): the calm view (calmSidebar.logic.ts), one seam line per part: `sidebarInput`
 * (list input without calm's rows, role rows as `forkTop`; `{}` while off), `topRows` and
 * `dragsOut` (a role row drops only on the composer). Calm off or on, a kept assistant is not in the list.
 */
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";
import { filterVisibleThreadListThreads } from "@t3tools/client-runtime/state/thread-list";
import { useAtomValue } from "@effect/atom-react";
import * as Schema from "effect/Schema";
import type { ReactNode } from "react";

import { useLocalStorage } from "../../../hooks/useLocalStorage";
import { useClientSettings } from "../../../hooks/useSettings";
import { useDelegatedUnderParent } from "../../../state/entities";
import { CalmSidebarTop, type CalmRowSection } from "./CalmSidebarTop";
import {
  calmHiddenKeys,
  calmListRows,
  calmSidebarView,
  calmThreadKey,
  includeKeptAssistants,
  type CalmSidebarView,
} from "./calmSidebar.logic";
import type { Top } from "./calmSidebarList";
import { forkAssistantOnAtom, forkThreadRolesAtom } from "./threadRolesAtom";
import { useAssistantHomeSync } from "./useAssistantHomeSync";
// Installs the Role entry's reads and saves for both thread menus (threadRoleMenu.ts).
import "./threadRoleMenuRuntime";
// Installs the "Account rule" entry's reads and saves for both thread menus (fork issue 881).
import "../accountRule/threadAccountRuleMenuRuntime";

/** Whether "Other threads" is open, per device; closed by default. */
export const CALM_OTHER_EXPANDED_KEY = "t3code:fork:calm-sidebar:other-expanded";

const EMPTY_THREADS: ReadonlyArray<EnvironmentThreadShell> = [];

export type RenderCalmRow = (thread: EnvironmentThreadShell, section: CalmRowSection) => ReactNode;

export interface ForkCalmSidebar {
  readonly view: CalmSidebarView;
  readonly sidebarInput: (routeRowThreadKey: string | null) => {
    readonly threads?: ReadonlyArray<EnvironmentThreadShell>;
    /** The role rows, in drawn order, for upstream's list data (calmSidebarList.ts). */
    readonly forkTop?: Top;
  };
  readonly topRows: (render: RenderCalmRow) => ReadonlyArray<ReactNode>;
  /**
   * Whether the dragged row is a role row: it drops nowhere in the list, only on the composer, and
   * the drag is not cancelled as one whose row left the list (role rows are drawn above it).
   */
  readonly dragsOut: (activeKey: string | undefined) => boolean;
}

export function useForkCalmSidebar(input: {
  readonly listedThreads: ReadonlyArray<EnvironmentThreadShell>;
  readonly scopedProjectKeys: ReadonlySet<string> | null;
  readonly isSearchingThreads: boolean;
}): ForkCalmSidebar {
  const enabled = useClientSettings((settings) => settings.calmSidebarEnabled);
  const roles = useAtomValue(forkThreadRolesAtom);
  const assistantOn = useAtomValue(forkAssistantOnAtom);
  useAssistantHomeSync();
  const delegatedUnderParent = useDelegatedUnderParent();
  const [expanded, setExpanded] = useLocalStorage(CALM_OTHER_EXPANDED_KEY, false, Schema.Boolean);
  const view = calmSidebarView({
    visible: enabled
      ? includeKeptAssistants(
          filterVisibleThreadListThreads(input.listedThreads, {
            scopedProjectKeys: input.scopedProjectKeys,
            delegatedUnderParent,
          }),
          input.listedThreads,
          roles,
          assistantOn,
        )
      : assistantOn.size === 0
        ? EMPTY_THREADS
        : input.listedThreads,
    roles,
    assistantOn,
    enabled,
    searching: input.isSearchingThreads,
  });
  return {
    view,
    sidebarInput: (routeRowThreadKey) => {
      const hidden = calmHiddenKeys(view, expanded, routeRowThreadKey);
      return hidden.size === 0
        ? {}
        : {
            threads: input.listedThreads.filter((thread) => !hidden.has(calmThreadKey(thread))),
            forkTop: calmListRows(view),
          };
    },
    topRows: (render) =>
      view.kind === "off" || view.kind === "assistant"
        ? []
        : [
            <CalmSidebarTop
              key="fork-calm-sidebar"
              view={view}
              expanded={expanded}
              onToggle={() => setExpanded((value) => !value)}
              render={render}
            />,
          ],
    dragsOut: (activeKey) =>
      activeKey !== undefined &&
      calmListRows(view).some((row) => calmThreadKey(row.thread) === activeKey),
  };
}
