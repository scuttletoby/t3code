/**
 * Fork (calm sidebar): the top of the sidebar list in the calm view. The orchestrators under their
 * heading (the badge), drawn with the list's own row so they act like every other row, then the
 * "Other threads (N)" group heading with its waiting count. With calm on and no role held: a hint.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";
import * as Schema from "effect/Schema";
import type { ReactNode } from "react";

import { useLocalStorage } from "../../../hooks/useLocalStorage";
import { Badge } from "../../ui/badge";
import { CollapsibleSectionHeader } from "../../ui/collapsible-section-header";
import {
  CALM_HINT_KEY,
  calmGroupText,
  calmListRows,
  type CalmRowSection,
  type CalmSidebarView,
} from "./calmSidebar.logic";

export type { CalmRowSection } from "./calmSidebar.logic";

function RoleHeading(props: { readonly children: ReactNode }) {
  return (
    <li
      role="presentation"
      data-thread-selection-safe
      className="flex list-none items-center gap-1.5 px-2.5 pt-1 text-2xs font-medium uppercase tracking-wide text-sidebar-foreground/60"
    >
      {props.children}
    </li>
  );
}

export function CalmSidebarTop(props: {
  readonly view: Exclude<CalmSidebarView, { kind: "off" | "assistant" }>;
  readonly expanded: boolean;
  readonly onToggle: () => void;
  readonly render: (thread: EnvironmentThreadShell, section: CalmRowSection) => ReactNode;
}) {
  const { view } = props;
  const [showHint] = useLocalStorage(CALM_HINT_KEY, false, Schema.Boolean);
  if (view.kind === "no-roles") {
    if (!showHint) return null;
    return (
      <li
        role="presentation"
        data-testid="fork-calm-no-roles"
        className="mx-0.5 list-none rounded-md px-2 py-1.5 text-xs text-sidebar-foreground/70"
      >
        Calm view is on, but no thread holds a role yet. Turn on the assistant in Settings → How
        agents work, or open a thread&apos;s menu and pick Role to make it its project&apos;s
        orchestrator.
      </li>
    );
  }
  const orchestrators = calmListRows(view);
  const group = calmGroupText(view);
  return (
    <>
      {orchestrators.length > 0 ? (
        <RoleHeading>{orchestrators.length === 1 ? "Orchestrator" : "Orchestrators"}</RoleHeading>
      ) : null}
      {orchestrators.map((row) => props.render(row.thread, row.section))}
      <li
        role="presentation"
        data-thread-selection-safe
        data-testid="fork-calm-other"
        className="relative mx-0.5 h-8 list-none"
      >
        <CollapsibleSectionHeader
          expanded={props.expanded}
          onClick={props.onToggle}
          data-testid="fork-calm-other-toggle"
          accessory={
            group.waiting === null ? null : (
              <Badge variant="warning" size="sm">
                {group.waiting}
              </Badge>
            )
          }
        >
          {group.label}
        </CollapsibleSectionHeader>
      </li>
    </>
  );
}
