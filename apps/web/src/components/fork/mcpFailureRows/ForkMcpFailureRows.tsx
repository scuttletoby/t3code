/**
 * Fork (issue 2101): the two calls ToolsSettingsPanel.tsx's "Needs attention" list calls, one row
 * per failed agent-config server with its projects listed. Logic in mcpFailureRows.logic.ts.
 */
import { projectsOf } from "./mcpFailureRows.logic";

export { onePerServer } from "./mcpFailureRows.logic";

/** A merged row's projects, styled like upstream's project label; nothing for other rows. */
export function projects(...args: Parameters<typeof projectsOf>) {
  const label = projectsOf(...args);
  return label === null ? null : (
    <span className="min-w-0 break-all text-xs text-muted-foreground">{label}</span>
  );
}
