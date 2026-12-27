/**
 * Fork: which MCP profile a thread gets. The pure resolver lives in
 * packages/contracts/src/mcpProfileResolve.ts (re-exported here). This file keeps what only the
 * server needs: each T3 toolkit's group and the drivers that apply a profile's outside servers.
 * The adapters, the turn check and the T3 tool filter (mcpT3ToolRule.ts) use it.
 */
import {
  MCP_BUILTIN_TOOLS_NONE,
  MCP_PROFILE_ALL,
  MCP_T3_UNGROUPED_TOOLS,
  type McpProfileResolved,
  type McpT3ToolGroup,
  ProviderDriverKind,
} from "@t3tools/contracts";

export {
  MCP_PROFILE_MAX_LINEAGE,
  carryMcpProfile,
  isEveryMcpTool,
  isWithinMcpProfile,
  mcpProfileWiderParts,
  mcpStarterPickWithin,
  readCarried,
  resolveMcpProfile,
  type CarriedLookup,
  type McpProfileCannotApply,
  type McpProfileCarried,
  type McpProfileProblem,
  type McpProfileResolution,
  type McpProfileResolved,
  type McpProfileSet,
  type McpProfileSettings,
  type McpProfileSource,
  type McpProfileThread,
  type McpStarterPickCheck,
} from "@t3tools/contracts";

/**
 * Each T3 toolkit's group, by its folder under src/mcp/toolkits; `null` for a toolkit that holds
 * only tools of `MCP_T3_UNGROUPED_TOOLS`. The T3 tool filter (mcpT3ToolRule.ts) uses it. The test
 * in personOnlySettings.test.ts fails when a toolkit or tool maps to nothing.
 */
export const MCP_T3_TOOLKIT_GROUPS: Readonly<Record<string, McpT3ToolGroup | null>> = {
  orchestrator: "orchestration",
  preview: "preview",
  previewControls: "preview",
  pullRequests: "pull-requests",
  issues: "issues",
  thread: "threads",
  project: "projects",
  device: "device",
  worktree: "worktree",
  attachment: "attachments",
  environment: "environment",
  theme: "theme",
  html: "html",
  waits: "waits",
  workflow: "workflows",
  feedback: "feedback",
  homeWidgets: "widgets",
  message: null,
  toolSearch: null,
};

/**
 * The toolkit each of `MCP_T3_UNGROUPED_TOOLS` lives in. A tool of the same name in another toolkit
 * is not ungrouped: it is in that toolkit's group. The test in personOnlySettings.test.ts checks
 * each row against the toolkit files.
 */
export const MCP_T3_UNGROUPED_TOOL_KITS: Readonly<Record<string, string>> = {
  request_secret: "orchestrator",
  send_to_user: "message",
  // Fork (seamless prompts, issue 808): a step only a person at the machine can take.
  needs_you_step: "waits",
  tool_search: "toolSearch",
};

/**
 * Tools in a group other than their toolkit's, each pinned to the toolkit that has it: `playtest`
 * claims a shared test target and runs build and deploy steps, so keeping `waits` (to wait and
 * list tasks) does not give it; `lens_start` starts delegated children, so it needs `orchestration`, and
 * `lens_report` and `lens_arm` go with it; `role_pass` moves the orchestrator role. The test in personOnlySettings.test.ts checks each row against the toolkit files.
 */
export const MCP_T3_TOOL_OWN_GROUPS: Readonly<
  Record<string, { readonly toolkit: string; readonly group: McpT3ToolGroup }>
> = {
  t3_thread_receive_attachments: { toolkit: "waits", group: "attachments" },
  playtest: { toolkit: "waits", group: "playtest" },
  // Fork (review rules): it starts delegated children, so it goes with delegate_task, not with waits.
  lens_start: { toolkit: "waits", group: "orchestration" },
  // Fork (review rules): lens_start's children call it; they carry the profile of the thread that had lens_start.
  lens_report: { toolkit: "waits", group: "orchestration" },
  // Fork (assistant): it reads threads (the role pointers), so it goes with the thread tools.
  t3_thread_roles: { toolkit: "waits", group: "threads" },
  // Fork (review rules): it can merge a pull request, so it goes with lens_start, never with waits.
  lens_arm: { toolkit: "waits", group: "orchestration" },
  // Fork (calm sidebar CAL6): an orchestrator hands its role on, so it goes with the orchestrator's tools.
  role_pass: { toolkit: "waits", group: "orchestration" },
  // Fork (lanes, issue 1156): switching lanes and claiming items is its own grant, not waiting.
  lane_start: { toolkit: "waits", group: "lanes" },
  lane_stop: { toolkit: "waits", group: "lanes" },
  lane_board: { toolkit: "waits", group: "lanes" },
  lane_claim: { toolkit: "waits", group: "lanes" },
  lane_release: { toolkit: "waits", group: "lanes" },
  // Fork (host tools, issue 885): they act on a linked computer, so they go with the environment tools.
  host_read: { toolkit: "waits", group: "environment" },
  host_stat: { toolkit: "waits", group: "environment" },
  host_list: { toolkit: "waits", group: "environment" },
};

/**
 * Each narrow group's tools (`MCP_T3_NARROW_GROUPS`), by toolkit; each also stays in its own group.
 * A tool not named here (a new one too) is in no narrow group. Nothing that deletes, stops, moves,
 * configures, schedules or links is named. personOnlySettings.test.ts checks every row.
 */
export const MCP_T3_NARROW_GROUP_TOOLS: Readonly<
  Record<"read" | "start" | "message", Readonly<Record<string, ReadonlyArray<string>>>>
> = {
  read: {
    orchestrator: [
      "orchestrator_capabilities",
      "task_status",
      "t3_background_wait",
      "list_scheduled_tasks",
      "t3_thread_list",
      "t3_thread_read",
      "t3_thread_wait",
      "t3_environment_links",
    ],
    thread: ["t3_thread_search", "t3_submit_output"],
    project: ["t3_project_list", "t3_project_read"],
    environment: ["t3_environment_read", "t3_mcp_servers_read"],
    waits: ["t3_thread_roles", "task_list", "wait_list", "lane_board", "state_now"],
    pullRequests: [
      "list_thread_pull_requests",
      "pull_request_list",
      "pull_request_read",
      "read_pull_request_guide",
      "ci_logs",
    ],
    issues: ["list_issues", "read_issue", "list_thread_issues"],
    worktree: ["t3_worktree_status", "t3_worktree_list"],
    homeWidgets: ["t3_widget_list"],
  },
  start: {
    orchestrator: ["delegate_task", "create_threads"],
    project: ["t3_thread_launch"],
  },
  message: {
    orchestrator: ["t3_thread_send"],
  },
};

/** The narrow groups a T3 tool is in, besides its own group; none for most tools. */
export function mcpT3ToolNarrowGroups(
  toolkit: string,
  tool: string,
): ReadonlyArray<McpT3ToolGroup> {
  return (
    Object.keys(MCP_T3_NARROW_GROUP_TOOLS) as Array<keyof typeof MCP_T3_NARROW_GROUP_TOOLS>
  ).filter((group) => {
    const kits = MCP_T3_NARROW_GROUP_TOOLS[group];
    return Object.hasOwn(kits, toolkit) && kits[toolkit]!.includes(tool);
  });
}

/** {@link mcpT3ToolGroup}'s answer for a tool no profile may keep. */
export const MCP_T3_TOOL_NOT_ALLOWED = "not-allowed";

/**
 * A T3 tool's group: its row in {@link MCP_T3_TOOL_OWN_GROUPS} when it is in that toolkit, else its
 * toolkit's; `"ungrouped"` for one of `MCP_T3_UNGROUPED_TOOLS` in its own toolkit, which every
 * profile keeps; {@link MCP_T3_TOOL_NOT_ALLOWED} for a tool this build does not know (its
 * toolkit has no row in {@link MCP_T3_TOOLKIT_GROUPS}, or it is an ungrouped toolkit's other tool).
 */
export function mcpT3ToolGroup(
  toolkit: string,
  tool: string,
): McpT3ToolGroup | "ungrouped" | typeof MCP_T3_TOOL_NOT_ALLOWED {
  if (
    MCP_T3_UNGROUPED_TOOLS.includes(tool) &&
    Object.hasOwn(MCP_T3_UNGROUPED_TOOL_KITS, tool) &&
    MCP_T3_UNGROUPED_TOOL_KITS[tool] === toolkit
  ) {
    return "ungrouped";
  }
  const own = Object.hasOwn(MCP_T3_TOOL_OWN_GROUPS, tool)
    ? MCP_T3_TOOL_OWN_GROUPS[tool]
    : undefined;
  if (own !== undefined && own.toolkit === toolkit) return own.group;
  const group = Object.hasOwn(MCP_T3_TOOLKIT_GROUPS, toolkit)
    ? MCP_T3_TOOLKIT_GROUPS[toolkit]
    : undefined;
  return group ?? MCP_T3_TOOL_NOT_ALLOWED;
}

/**
 * The drivers that apply a profile's outside servers: Claude (fork/claudeMcpProfile.ts) and Codex
 * (fork/codexMcpProfile.ts). Any other provider would give a thread every outside MCP server, so a
 * turn there whose profile leaves one out is refused as it starts (fork/mcpProfileTurnCheck.ts).
 * T3 tool groups apply on every driver (mcpT3ToolRule.ts).
 */
export const MCP_PROFILE_DRIVERS: ReadonlySet<ProviderDriverKind> = new Set([
  ProviderDriverKind.make("claudeAgent"),
  ProviderDriverKind.make("codex"),
]);

/**
 * The refusal of a turn whose profile has `builtinTools: "none"` on a driver that cannot drop its
 * built-in tools: only Claude does (claudeMcpProfile.ts), so every other driver refuses, never
 * runs the thread with its shell, file and web tools.
 */
export const builtinToolsNoneRefusal = (profileName: string, driver: string): string =>
  `This thread's MCP profile "${profileName}" has builtinTools "${MCP_BUILTIN_TOOLS_NONE}" (no shell, file or web tools), and ${driver} cannot run a thread without its built-in tools (only Claude can), so this turn was not started. Switch the thread to a Claude instance, or pick a profile without builtinTools "${MCP_BUILTIN_TOOLS_NONE}" (such as "${MCP_PROFILE_ALL}") for this thread in Settings.`;

const outsideServersRefusal = (
  resolved: McpProfileResolved,
  driver: ProviderDriverKind,
  instanceId: string,
): string => {
  // A parent's profile (here, or the one another machine carried) can cut even `all` down.
  const profile = resolved.narrowedByParent
    ? `("${resolved.name}", cut down to its parent thread's)`
    : `"${resolved.name}"`;
  return `This thread's MCP profile ${profile} leaves out some outside MCP servers, and ${driver} (provider instance ${instanceId}) does not apply a profile's outside servers (only Claude and Codex do), so this turn was not started: it would get every outside MCP server. Switch the thread to a Claude or Codex instance, or pick "${MCP_PROFILE_ALL}" (or a profile whose servers are "all") for this thread in Settings.`;
};

/**
 * Why a turn of a thread with this profile cannot run on `driver`, or null when it can. One rule
 * for the turn check (mcpProfileTurnCheck.ts) and the handoff's pick of a new session's provider
 * (handoff/handoffOwner.ts), so a handoff never moves a thread where every turn is refused.
 */
export function mcpProfileDriverRefusal(
  resolved: McpProfileResolved,
  driver: ProviderDriverKind,
  instanceId: string,
): string | null {
  if (
    resolved.profile.builtinTools === MCP_BUILTIN_TOOLS_NONE &&
    driver !== ProviderDriverKind.make("claudeAgent")
  ) {
    return builtinToolsNoneRefusal(resolved.name, driver);
  }
  if (MCP_PROFILE_DRIVERS.has(driver) || resolved.profile.servers === "all") return null;
  return outsideServersRefusal(resolved, driver, instanceId);
}

/**
 * The drivers a delegation sends a narrower profile to on another machine
 * (fork/remoteMcpProfile.ts): Claude only, since a machine that carries profiles may run a T3
 * from before Codex applied them.
 */
export const MCP_PROFILE_REMOTE_DRIVERS: ReadonlySet<ProviderDriverKind> = new Set([
  ProviderDriverKind.make("claudeAgent"),
]);
