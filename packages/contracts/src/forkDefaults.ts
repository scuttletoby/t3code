// Fork: every setting this fork adds, with its default, the reason and where it was decided. Fresh
// installs use these values. The server preserves earlier choices on upgrade.
// forkDefaults.test.ts fails while a fork setting in forkSettings.ts (or the inline
// `automaticUpdates`) has no row here, or a row's default is not the code's. See docs/fork/updates.md.

import * as Schema from "effect/Schema";

import { ClientSettingsSchema, ProjectSettingsOverrides, ServerSettings } from "./settings.ts";

/** Which settings object holds the key: the server's file, one project's overrides, or a client. */
export type ForkSettingScope = "server" | "projectOverride" | "client";

export interface ForkSettingDefault {
  readonly scope: ForkSettingScope;
  readonly key: string;
  /**
   * The default as the settings file writes it (a duration in milliseconds); `undefined` when the
   * key is absent by default. With `fields`, only the fields named here are pinned.
   */
  readonly default: unknown;
  /**
   * For a settings group with an `enabled` switch: pin only the fields in `default` (the switch),
   * since the group's other fields are tuning that does nothing while it is off.
   */
  readonly fields?: true;
  /** True when the default leaves the machine as upstream's would be; false says why not in `reason`. */
  readonly off: boolean;
  readonly reason: string;
  /** The fork pull request or issue that decided it. */
  readonly decidedIn: string;
}

export const FORK_SETTING_DEFAULTS: ReadonlyArray<ForkSettingDefault> = [
  {
    scope: "server",
    key: "automaticUpdates",
    default: false,
    off: true,
    reason:
      "A machine never updates itself unless its owner turned this on. Upstream's setting of the same name defaults on; the fork keeps false through every sync.",
    decidedIn: "#41",
  },
  {
    scope: "server",
    key: "automaticUpdatesQuietCommand",
    default: "",
    off: true,
    reason: "No command is run before an automatic update.",
    decidedIn: "#5",
  },
  {
    scope: "server",
    key: "updateCommand",
    default: "",
    off: true,
    reason:
      "T3 installs its own updates. A machine whose updates another tool runs (the go-live kit) names that tool's command here.",
    decidedIn: "#1656",
  },
  {
    scope: "server",
    key: "activityProbe",
    default: false,
    off: true,
    reason: "Local programs need permission to read running thread titles and commands.",
    decidedIn: "#2955",
  },
  {
    scope: "server",
    key: "usagePacing",
    default: {},
    off: true,
    reason: "No provider instance keeps a reserve, so pacing holds nothing back.",
    decidedIn: "#52",
  },
  {
    scope: "server",
    key: "usagePacingGate",
    default: "advise",
    off: false,
    reason:
      "On in `advise` mode by default: warns (never refuses) when delegating ahead of pace, matching the working setup.",
    decidedIn: "#1556",
  },
  {
    scope: "server",
    key: "usagePacingLowerEffort",
    default: {},
    off: true,
    reason: "The pacing gate never lowers a task's effort.",
    decidedIn: "#73",
  },
  {
    scope: "server",
    key: "usagePacingExempt",
    default: { lenses: false, issueLabels: [] },
    off: true,
    reason: "The pacing gate paces every delegated task; none is let through as exempt.",
    decidedIn: "#1638",
  },
  {
    scope: "server",
    key: "accountOrder",
    default: [],
    off: true,
    reason:
      "A delegated task stays on its account when that account is spent; none moves by order.",
    decidedIn: "#881",
  },
  {
    scope: "server",
    key: "accountThreadRules",
    default: {},
    off: true,
    reason: "No thread has its own rule; with no account order nothing moves anyway.",
    decidedIn: "#881",
  },
  {
    scope: "server",
    key: "waitFor",
    default: { enabled: true },
    fields: true,
    off: false,
    reason:
      "On by default: agents can use `wait_for` instead of polling, matching the working setup.",
    decidedIn: "#1556",
  },
  {
    scope: "server",
    key: "waitChecks",
    default: {},
    off: true,
    reason: "No named check commands; only the settings file can add one.",
    decidedIn: "#84",
  },
  {
    scope: "server",
    key: "playtest",
    default: { enabled: false },
    fields: true,
    off: true,
    reason:
      "No playtest sessions and no adapter steps until a person sets them and switches it on.",
    decidedIn: "#260",
  },
  {
    scope: "server",
    key: "handoff",
    default: { mode: "off", roles: "handoff", source: "none" },
    fields: true,
    off: false,
    reason:
      "Role threads hand off with recent context and state. Writing a note costs an extra model turn and requires opt-in.",
    decidedIn: "#2955",
  },
  {
    scope: "server",
    key: "reviewRules",
    default: { preset: "off" },
    off: true,
    reason: "Enable the review tools after setting up GitHub and choosing a reviewer.",
    decidedIn: "#2955",
  },
  {
    scope: "server",
    key: "modelPolicy",
    default: { mode: "off", allow: [] },
    off: true,
    reason: "Agents pick any model, as upstream's do, until a person sets the policy's mode.",
    decidedIn: "#268",
  },
  {
    scope: "server",
    key: "placement",
    default: { mode: "off" },
    fields: true,
    off: true,
    reason:
      "No delegated task is placed on another machine by rule; an agent picks a machine as upstream's do. A bad value reads as off.",
    decidedIn: "#134",
  },
  {
    scope: "server",
    key: "placementNeeds",
    default: [],
    off: true,
    reason: "No project's work needs a label, and nothing reads it while placement is off.",
    decidedIn: "#134",
  },
  {
    scope: "server",
    key: "agentSlots",
    default: { enabled: true, mode: "observe", maxPerMachine: 10, minFreeMemoryMb: 1024 },
    fields: true,
    off: false,
    reason:
      "On fresh installs, on in `observe` mode (10 agents/machine, 1024 MB free memory floor): the typed limits refuse new starts when reached while the dynamic capacity rule only observes without refusing; saved sparse profiles keep legacy mode and zero limits.",
    decidedIn: "#1556",
  },
  {
    scope: "server",
    key: "headlessUsageRefreshInterval",
    default: 600_000,
    off: false,
    reason:
      "On by default: usage limits are read every 10 minutes while no client watches, so pacing has current numbers. Read-only: it changes no thread, setting or install. 0 turns it off.",
    decidedIn: "#42",
  },
  {
    scope: "server",
    key: "antigravityUsageLimits",
    default: true,
    off: false,
    reason:
      "On by default: a Google account Antigravity instance shows its limits from the CLI's own `/usage` report, which spends no model turn and calls no Google API. Read-only, and only as often and when the headless usage refresh may run. false turns it off.",
    decidedIn: "#1149",
  },
  {
    scope: "server",
    key: "mcpProfiles",
    default: {},
    off: true,
    reason: "No named MCP profiles; only the built-in `all` and `t3-only` exist.",
    decidedIn: "#145",
  },
  {
    scope: "server",
    key: "mcpProfile",
    default: "all",
    off: true,
    reason: "Every thread gets every outside MCP server and every T3 tool, as upstream's does.",
    decidedIn: "#145",
  },
  {
    scope: "server",
    key: "mcpSubagentProfile",
    default: "inherit",
    off: true,
    reason: "A delegated child follows `mcpProfile` like any other thread.",
    decidedIn: "#145",
  },
  {
    scope: "server",
    key: "mcpThreadProfiles",
    default: {},
    off: true,
    reason: "No thread has its own MCP profile pick.",
    decidedIn: "#145",
  },
  {
    scope: "server",
    key: "mcpCarriedProfiles",
    default: "apply",
    off: true,
    reason:
      "A task a linked machine delegates here is cut down to the profile it carries, which with no profiles set anywhere is `all`: nothing changes.",
    decidedIn: "#640",
  },
  {
    scope: "server",
    key: "threadRoles",
    default: { assistant: null, orchestrators: {} },
    off: true,
    reason: "No thread holds a role, so every thread is shown as upstream shows it.",
    decidedIn: "#138",
  },
  {
    scope: "server",
    key: "assistant",
    default: { enabled: true },
    off: false,
    reason:
      "On by default: T3 makes and keeps one assistant thread, matching the working setup. No `home` is named by default: the sidebar names the always-on server once it is clear (#1598).",
    decidedIn: "#1556",
  },
  {
    scope: "server",
    key: "stopFinishedChildren",
    default: { enabled: false },
    fields: true,
    off: true,
    reason:
      "A finished delegated child keeps its provider process until upstream's own idle release.",
    decidedIn: "#925",
  },
  {
    scope: "server",
    key: "autoUnlinkFinishedPullRequests",
    default: true,
    off: false,
    reason:
      "Keep finished pull requests out of active lists after any final watch notification reaches the thread.",
    decidedIn: "#3168",
  },
  {
    scope: "server",
    key: "childPullRequestWatch",
    default: false,
    off: true,
    reason:
      "A pull request a delegated child links is not watched for its parent unless the parent calls watch_pull_request, as upstream.",
    decidedIn: "#851",
  },
  {
    scope: "server",
    key: "limitReportOnce",
    default: false,
    off: true,
    reason:
      "Every delegated task that stops on a usage limit wakes its parent with its result, as upstream.",
    decidedIn: "#881",
  },
  {
    scope: "server",
    key: "limitResumeChildMaxAge",
    default: 86_400_000,
    off: false,
    reason:
      "On by default: a delegated child that stopped on a usage limit more than 24 hours before its reset asks its parent to resume or cancel it instead of resuming by itself; its work may have been done another way since. Threads a person started resume as upstream. 0 resumes every child as upstream.",
    decidedIn: "#2542",
  },
  {
    scope: "server",
    key: "lanes",
    default: { enabled: false },
    fields: true,
    off: true,
    reason: "No lane can be switched on; the project's orchestrator works alone, as today.",
    decidedIn: "#1156",
  },
  {
    scope: "server",
    key: "armedSweep",
    default: { mode: "off" },
    fields: true,
    off: true,
    reason:
      "No armed pull request is listed or judged; a red or conflicted one wakes no thread by itself.",
    decidedIn: "#880",
  },
  {
    scope: "server",
    key: "orchestratorState",
    default: { sources: [] },
    off: true,
    reason:
      "No command runs when a thread reads its state; state_now and the handoff show only what T3 itself knows.",
    decidedIn: "#851",
  },
  {
    scope: "server",
    key: "hostTools",
    default: { computers: {}, projects: [] },
    off: true,
    reason: "No project may use host tools, so no agent reaches a linked computer through them.",
    decidedIn: "#885",
  },
  {
    scope: "server",
    key: "hostToolsOutsideInput",
    default: {},
    off: true,
    reason: "No thread is marked outside input; host tools are still off for every project.",
    decidedIn: "#885",
  },
  {
    scope: "server",
    key: "roleQuestionsWait",
    default: true,
    off: true,
    reason:
      "A question from the assistant or an orchestrator thread holds its turn until the owner answers, as upstream's does.",
    decidedIn: "#808",
  },
  {
    scope: "server",
    key: "removedBuiltInProviderInstances",
    default: [],
    off: true,
    reason:
      "No built-in provider instance is removed: each driver's default instance comes back on start, as upstream's does.",
    decidedIn: "#2264",
  },
  {
    scope: "server",
    key: "hiddenUsageWindows",
    default: [],
    off: true,
    reason:
      "No usage window is hidden on Usage · Limits until the owner lists its id, label, or bucket prefix.",
    decidedIn: "#2748",
  },
  {
    scope: "server",
    key: "usagePlanLabels",
    default: {},
    off: true,
    reason:
      "No provider instance plan label is overridden until the owner sets one for Usage · Limits.",
    decidedIn: "#2748",
  },
  {
    scope: "projectOverride",
    key: "mcpProfile",
    default: undefined,
    off: true,
    reason: "A project without its own MCP profile uses the server's.",
    decidedIn: "#145",
  },
  {
    scope: "projectOverride",
    key: "mcpSubagentProfile",
    default: undefined,
    off: true,
    reason: "A project without its own sub-agent rule uses the server's.",
    decidedIn: "#145",
  },
  {
    scope: "projectOverride",
    key: "waitChecks",
    default: undefined,
    off: true,
    reason: "A project without its own list uses the server's checks.",
    decidedIn: "#84",
  },
  {
    scope: "projectOverride",
    key: "playtest",
    default: undefined,
    off: true,
    reason: "A project without its own adapter uses the server's playtest settings.",
    decidedIn: "#260",
  },
  {
    scope: "projectOverride",
    key: "handoff",
    default: undefined,
    off: true,
    reason: "A project without its own handoff settings uses the server's.",
    decidedIn: "#215",
  },
  {
    scope: "projectOverride",
    key: "reviewRules",
    default: undefined,
    off: true,
    reason: "A project without its own review rules uses the server's.",
    decidedIn: "#291",
  },
  {
    scope: "projectOverride",
    key: "placementNeeds",
    default: undefined,
    off: true,
    reason: "A project without its own needs uses the server's.",
    decidedIn: "#134",
  },
  {
    scope: "projectOverride",
    key: "accountOrder",
    default: undefined,
    off: true,
    reason: "A project without its own account order uses the server's.",
    decidedIn: "#881",
  },
  {
    scope: "projectOverride",
    key: "reviewRulesRepo",
    default: undefined,
    off: true,
    reason:
      "Not set: the lens tools use the workspace's GitHub remote, and refuse in a project without one, as before.",
    decidedIn: "#1731",
  },
  {
    scope: "projectOverride",
    key: "pullRequestHold",
    default: undefined,
    off: true,
    reason:
      "Not set: watched pull requests report every failed check as today, with no hold check or skip labels.",
    decidedIn: "#3058",
  },
  {
    scope: "client",
    key: "calmSidebarEnabled",
    default: false,
    off: true,
    reason: "Each device shows upstream's thread list until its owner turns the calm view on.",
    decidedIn: "#139",
  },
  {
    scope: "client",
    key: "sidebarMemoryEnabled",
    default: false,
    off: true,
    reason:
      "The sidebar stays upstream's until its owner turns the Memory section on (right-click the sidebar).",
    decidedIn: "#2167",
  },
  {
    scope: "client",
    key: "desktopUpdatesOncePerDay",
    default: true,
    off: false,
    reason:
      "This fork publishes many builds a day, so a new install's desktop app is offered at most one in 24 hours. An app that already ran a fork build saves it off and keeps being offered every build.",
    decidedIn: "#3009",
  },
  {
    scope: "client",
    key: "ownerQuestionsPage",
    default: true,
    off: false,
    reason:
      "On by default (the owner's decision): Issues opens Waiting on you, the open owner questions of every project, instead of upstream's Issues page. It changes which page the Issues entry opens, nothing else; turn it off in Settings > Fork for upstream's page.",
    decidedIn: "#828",
  },
  {
    scope: "client",
    key: "assistantChatView",
    default: true,
    off: true,
    reason:
      "On, but it changes only the thread holding the assistant role, and no thread holds it until `threadRoles.assistant` is set; so an untouched machine looks as upstream's.",
    decidedIn: "#879",
  },
];

const FIELDS: Readonly<Record<ForkSettingScope, Readonly<Record<string, Schema.Top>>>> = {
  server: ServerSettings.fields,
  projectOverride: ProjectSettingsOverrides.fields,
  client: ClientSettingsSchema.fields,
};

/** A decoded value of the row's setting as the settings file writes it. */
export function forkSettingAsSaved(row: ForkSettingDefault, value: unknown): unknown {
  const field = FIELDS[row.scope][row.key];
  if (field === undefined || value === undefined) return undefined;
  return Schema.encodeUnknownSync(field as Schema.Codec<unknown, unknown>)(value);
}

/** The part of a saved value the row pins: the whole value, or only the fields `default` names. */
export function pinnedPart(row: ForkSettingDefault, saved: unknown): unknown {
  if (row.fields !== true || typeof saved !== "object" || saved === null) return saved;
  const record = saved as Readonly<Record<string, unknown>>;
  return Object.fromEntries(
    Object.keys(row.default as object).map((field) => [field, record[field]]),
  );
}
