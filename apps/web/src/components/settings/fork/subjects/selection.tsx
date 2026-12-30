import { Children, createContext, isValidElement, useContext, type ReactNode } from "react";
import { showBlock, showRow, type Selection, type Subject } from "./places";

export const Inside = createContext(false);
export const Part = createContext<Selection | null>(null);
export function useBlock(id?: string) {
  const part = useContext(Part);
  if (!part) return "whole";
  if (!showBlock(part, id)) return "skip";
  return part.subject === "start" ? "rows" : "whole";
}
export function useIncludeRow(id?: string) {
  const part = useContext(Part);
  return !part || showRow(part, id);
}

const advanced: Partial<Record<Subject, string>> = {
  agents: "Agent limits, model rules, waits & handoffs",
  limits: "Plan reserves & spending rules",
  upkeep: "Update commands",
  machines: "Where delegated work runs",
  projects: "Playtests",
  tools: "Tool profiles & host access",
};

export function useNestedPanel(children: ReactNode, hash: string) {
  const part = useContext(Part);
  const inside = useContext(Inside);
  if (!inside) return null;
  if (!part) return { content: children };
  if (part.source !== "fork") return { content: children };
  const summary = advanced[part.subject];
  // The legacy advanced group is a single collapsed boundary across subjects.
  // Its children are existing sections, with their own permission and save logic.
  const content = Children.map(children, (child) => {
    if (
      !isValidElement<{
        summary?: string;
        targetIds?: readonly string[];
        children?: ReactNode;
        problems?: readonly string[];
      }>(child) ||
      !child.props.targetIds ||
      !child.props.summary
    )
      return child;
    if (!summary) return null;
    const open =
      child.props.targetIds.includes(hash) ||
      Boolean(child.props.problems?.length) ||
      part.subject === "tools" ||
      part.subject === "machines";
    return (
      <details key={hash} open={open} className="group rounded-xl border px-4 py-3">
        <summary className="cursor-pointer text-sm font-medium">{summary}</summary>
        {child.props.problems?.map((message) => (
          <p role="status" className="mt-2 text-xs text-warning-foreground" key={message}>
            {message}
          </p>
        ))}
        <div className="mt-4 flex flex-col gap-5">{child.props.children}</div>
      </details>
    );
  });
  return { content };
}
