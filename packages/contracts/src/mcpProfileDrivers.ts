/**
 * Fork: which providers can run a thread's MCP profile. One rule for the server's turn check, its
 * handoff and provider switch, and the web and phone model pickers, so a picker never offers a
 * provider the server then refuses (fork issue 879).
 */
import { MCP_BUILTIN_TOOLS_NONE, MCP_PROFILE_ALL } from "./mcpProfile.ts";
import type { McpProfileResolved, McpProfileSet } from "./mcpProfileResolve.ts";

const CLAUDE = "claudeAgent";

/**
 * The drivers that apply a profile's outside servers: Claude (server fork/claudeMcpProfile.ts) and
 * Codex (fork/codexMcpProfile.ts). Any other provider would give a thread every outside MCP server.
 * T3 tool groups apply on every driver (fork/mcpT3ToolRule.ts).
 */
export const MCP_PROFILE_DRIVERS: ReadonlySet<string> = new Set([CLAUDE, "codex"]);

/**
 * Why a thread with this profile cannot run on `driver`: it has `builtinTools: "none"` and only
 * Claude drops its built-in tools, or it leaves out an outside server and the driver does not apply
 * a profile's servers. Null when it can.
 */
export type McpProfileDriverLimit = "builtin-tools" | "outside-servers";

export function mcpProfileDriverLimit(
  profile: McpProfileSet,
  driver: string,
): McpProfileDriverLimit | null {
  if (profile.builtinTools === MCP_BUILTIN_TOOLS_NONE && driver !== CLAUDE) return "builtin-tools";
  if (MCP_PROFILE_DRIVERS.has(driver) || profile.servers === "all") return null;
  return "outside-servers";
}

/** What the server says it did not do: a turn it did not start, or a switch it did not make. */
export type McpProfileRefusedStep = "turn" | "switch";

const NOT_DONE: Record<McpProfileRefusedStep, string> = {
  turn: "this turn was not started",
  switch: "the thread was not moved there and stays on its current provider",
};

/**
 * The refusal of a thread whose profile has `builtinTools: "none"` on a driver that cannot drop
 * its built-in tools, never a run with its shell, file and web tools.
 */
export const builtinToolsNoneRefusal = (
  profileName: string,
  driver: string,
  step: McpProfileRefusedStep = "turn",
): string =>
  `This thread's MCP profile "${profileName}" has builtinTools "${MCP_BUILTIN_TOOLS_NONE}" (no shell, file or web tools), and ${driver} cannot run a thread without its built-in tools (only Claude can), so ${NOT_DONE[step]}. Switch the thread to a Claude instance, or pick a profile without builtinTools "${MCP_BUILTIN_TOOLS_NONE}" (such as "${MCP_PROFILE_ALL}") for this thread in Settings.`;

/** Why a thread with this profile cannot run on `driver` (instance `instanceId`), or null. */
export function mcpProfileDriverRefusal(
  resolved: McpProfileResolved,
  driver: string,
  instanceId: string,
  step: McpProfileRefusedStep = "turn",
): string | null {
  const limit = mcpProfileDriverLimit(resolved.profile, driver);
  if (limit === null) return null;
  if (limit === "builtin-tools") return builtinToolsNoneRefusal(resolved.name, driver, step);
  // A parent's profile (here, or the one another machine carried) can cut even `all` down.
  const profile = resolved.narrowedByParent
    ? `("${resolved.name}", cut down to its parent thread's)`
    : `"${resolved.name}"`;
  return `This thread's MCP profile ${profile} leaves out some outside MCP servers, and ${driver} (provider instance ${instanceId}) does not apply a profile's outside servers (only Claude and Codex do), so ${NOT_DONE[step]}: it would get every outside MCP server. Switch the thread to a Claude or Codex instance, or pick "${MCP_PROFILE_ALL}" (or a profile whose servers are "all") for this thread in Settings.`;
}

/** A model picker's short reason for a provider this thread cannot run on, or null. */
export function mcpProfilePickReason(
  resolved: Pick<McpProfileResolved, "name" | "profile">,
  driver: string,
): string | null {
  const limit = mcpProfileDriverLimit(resolved.profile, driver);
  if (limit === null) return null;
  return limit === "builtin-tools"
    ? `Not available: this thread's MCP profile "${resolved.name}" runs only on Claude.`
    : `Not available: this thread's MCP profile "${resolved.name}" runs only on Claude or Codex.`;
}
