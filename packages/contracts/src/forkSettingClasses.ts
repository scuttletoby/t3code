/**
 * Fork: one class per setting, file and setup step: how it spreads over linked machines (`sync`), how an
 * agent may change it (`safety`) and the T3 tool that changes it today (`agentPath`). Pure data; the
 * test renders it to docs/fork/settings/INVENTORY.md.
 */
import type { ClientSettingsSchema, ProjectSettingsOverrides, ServerSettings } from "./settings.ts";

/**
 * `machine-meaning`: one shared rule or prefix each machine resolves from its own facts. `machine-name`:
 * this machine's name or its own records, never synced. `device`: one browser, app or OS setup.
 * `secret`: never sent over a link. `state`: bookkeeping T3 writes itself, never shown as a setting.
 */
export type ForkSettingSync =
  | "fleet"
  | "machine-meaning"
  | "machine-name"
  | "device"
  | "secret"
  | "state";

/**
 * An agent's change: `harmless` at once; `risky` at once, then a check that rolls it back; `guard`
 * (security, guards, exposure, updates, deploys) after the person agrees; `person` (sign-in, payment,
 * pairing, secret) a card for the person, never chat.
 */
export type ForkSettingSafety = "harmless" | "risky" | "guard" | "person";

/** The T3 tools that change a setting today. */
export type ForkSettingTool =
  | "t3_environment_preferences_update"
  | "t3_mcp_server_update"
  | "t3_theme_set"
  | "t3_environment_link"
  | "request_secret";

/**
 * Which T3 tool changes a setting today: a tool, `none` with the issue that gives it one, or `self` for
 * bookkeeping T3 writes itself (only `state` rows, and every `state` row).
 */
export type ForkSettingAgentPath =
  | { readonly tool: ForkSettingTool }
  | { readonly none: `#${number}` }
  | "self";

export interface ForkSettingClass {
  readonly sync: ForkSettingSync;
  readonly safety: ForkSettingSafety;
  readonly agentPath: ForkSettingAgentPath;
}

/** No tool yet: the issue that gives every setting one. */
const NO_TOOL = { none: "#2400" } as const;
const tool = (name: ForkSettingTool) => ({ tool: name }) as const;

const row = (
  sync: Exclude<ForkSettingSync, "state">,
  safety: ForkSettingSafety,
  agentPath: Exclude<ForkSettingAgentPath, "self"> = NO_TOOL,
): ForkSettingClass => ({ sync, safety, agentPath });

const fleet = (
  safety: ForkSettingSafety = "harmless",
  agentPath?: Exclude<ForkSettingAgentPath, "self">,
) => row("fleet", safety, agentPath);
const machineMeaning = (safety: ForkSettingSafety) => row("machine-meaning", safety);
const machineName = (safety: ForkSettingSafety = "harmless") => row("machine-name", safety);
const device = (safety: ForkSettingSafety = "harmless") => row("device", safety);
const STATE: ForkSettingClass = { sync: "state", safety: "harmless", agentPath: "self" };

const PREFERENCES = tool("t3_environment_preferences_update");
const THEME = tool("t3_theme_set");
const MCP_SERVERS = tool("t3_mcp_server_update");

type Rows<Fields> = { readonly [Key in keyof Fields]: ForkSettingClass };

/** The server's `settings.json`. */
export const SERVER_SETTING_CLASSES = {
  automaticUpdatesQuietCommand: machineMeaning("guard"),
  updateCommand: machineMeaning("guard"),
  activityProbe: fleet(),
  usagePacing: fleet(),
  usagePacingGate: fleet(),
  usagePacingLowerEffort: fleet(),
  usagePacingExempt: fleet(),
  accountOrder: fleet(),
  accountThreadRules: fleet(),
  proactiveDelegation: fleet("person"),
  waitFor: fleet(),
  waitChecks: machineMeaning("risky"),
  agentSlots: machineMeaning("risky"),
  headlessUsageRefreshInterval: fleet(),
  antigravityUsageLimits: fleet(),
  mcpProfiles: fleet("guard"),
  mcpProfile: fleet("guard"),
  mcpSubagentProfile: fleet("guard"),
  mcpThreadProfiles: fleet("guard"),
  mcpCarriedProfiles: fleet("guard"),
  playtest: machineMeaning("risky"),
  handoff: machineMeaning("risky"),
  reviewRules: fleet("guard"),
  modelPolicy: fleet("guard"),
  placement: machineMeaning("risky"),
  placementNeeds: fleet(),
  threadRoles: machineName(),
  assistant: fleet(),
  stopFinishedChildren: fleet(),
  autoUnlinkFinishedPullRequests: fleet(),
  childPullRequestWatch: fleet(),
  orchestratorState: machineMeaning("risky"),
  limitReportOnce: fleet(),
  limitResumeChildMaxAge: fleet(),
  lanes: fleet(),
  armedSweep: fleet(),
  hostTools: fleet("guard"),
  hostToolsOutsideInput: fleet("guard"),
  roleQuestionsWait: fleet(),
  removedBuiltInProviderInstances: fleet("risky"),
  hiddenUsageWindows: fleet(),
  usagePlanLabels: fleet(),
  favorites: fleet(),
  providerModelPreferences: fleet(),
  worktreeCleanup: fleet("risky"),
  storageCleanup: fleet("risky"),
  worktreesDirectory: machineMeaning("risky"),
  fastWorktreeCheckout: fleet(),
  deleteOldToolCalls: fleet("risky"),
  previousWorktreesDirectories: STATE,
  responseStreamingMode: fleet(),
  agentFeedback: fleet(),
  enableProviderUpdateChecks: fleet("harmless", PREFERENCES),
  autoUpdateProviders: fleet("risky"),
  automaticUpdates: fleet("guard"),
  continueThreadsAfterServerUpdate: fleet(),
  keepAwakeWhileAgentsWork: fleet(),
  requireConnectDeviceApproval: fleet("guard"),
  enableAgentBrowserAccess: fleet("guard"),
  enablePreviewTunnel: fleet("guard"),
  cloudSpeechCredentials: row("secret", "person"),
  speechModelId: fleet(),
  speechAcceleration: machineMeaning("harmless"),
  speechModelUnloadTimeout: fleet(),
  speechProjectCustomWords: fleet(),
  speechPostProcessingModelSelection: fleet(),
  projectAgentBrowserAccessOverrides: fleet("guard"),
  defaultAutoPull: fleet(),
  defaultProjectScripts: fleet(),
  projectScriptOverrides: fleet(),
  projectAutoPullOverrides: fleet(),
  defaultModelSelection: fleet(),
  fallbackModelSelection: fleet(),
  defaultRuntimeMode: fleet("guard"),
  projectSettingsOverrides: fleet("guard"),
  projectSettingsFolded: STATE,
  providerDisplayNamesMigrated: STATE,
  enableAgentDeviceAccess: fleet("guard"),
  enableDeviceSupport: fleet(),
  deviceOnboardingCompleted: STATE,
  githubStarPromptDismissed: STATE,
  deviceHosts: fleet("guard"),
  easDeviceHosts: fleet("guard"),
  simlockDeviceHosts: fleet("guard"),
  // Upstream's telemetry choice of this host, set only through its lock-checking call.
  telemetryTier: machineName("guard"),
  telemetryTierUpdatedAt: STATE,
  sidebarAutoSettleAfterDays: fleet(),
  compactIdleThreads: fleet(),
  idleCompaction: fleet(),
  snoozeLimitedThreads: fleet(),
  autoResumeLimitedThreads: fleet(),
  snoozePresets: fleet(),
  hiddenThreadTags: fleet(),
  hideTaggedThreads: fleet(),
  guestSharingEnabled: fleet("guard"),
  threadGroupsEnabled: fleet(),
  workflowsEnabled: fleet(),
  workflowSkippedRunsKept: fleet(),
  promptSuggestionsEnabled: fleet(),
  backgroundCompactionEnabled: fleet(),
  eagerMcpServers: fleet(),
  dismissedMcpSignIns: STATE,
  disabledAgentMcpServers: fleet(),
  sidebarAutoSettleKeepPullRequests: fleet(),
  sidebarAutoSettleOnMerge: fleet(),
  backgroundActivity: fleet("harmless", PREFERENCES),
  automaticGitFetchInterval: fleet(),
  providerHealthRefreshInterval: fleet(),
  backgroundActivityProfile: fleet(),
  defaultTheme: fleet("harmless", THEME),
  defaultThemeSetAt: STATE,
  defaultAppearance: fleet("harmless", THEME),
  defaultAppearanceSetAt: STATE,
  defaultSidebarRowLayout: fleet("harmless", THEME),
  defaultSidebarRowLayoutSetAt: STATE,
  environmentIcon: machineName(),
  environmentName: machineName(),
  defaultThreadEnvMode: fleet("harmless", PREFERENCES),
  newWorktreesStartFromOrigin: fleet("harmless", PREFERENCES),
  worktreeSubmodules: fleet(),
  addProjectBaseDirectory: machineMeaning("harmless"),
  ghqCloneLayout: fleet(),
  textGenerationModelSelection: fleet(),
  threadTitleInstructions: fleet(),
  branchNamingMode: fleet(),
  branchNamePrefix: fleet(),
  branchNameInstructions: fleet(),
  removeAgentCreditsOnMerge: fleet(),
  sourceControlWritingStyle: fleet("harmless", PREFERENCES),
  sourceControlWriterModelSelection: fleet(),
  reviewGuidesEnabled: fleet(),
  reviewGuideModelSelection: fleet(),
  reviewGuideInstructions: fleet(),
  pullRequestMergeMethod: fleet(),
  providerInstances: machineMeaning("risky"),
  observability: fleet("risky"),
  sourceControlHosts: fleet("risky"),
  offeredSourceControlProviders: fleet(),
  usageLimitSources: fleet(),
  textGenerators: fleet("risky"),
  secretProviders: fleet("risky"),
  usageHistoryRetentionDays: fleet("risky"),
  usagePriceOverrides: fleet(),
  usageModelAliases: fleet(),
  usageModelFilter: fleet(),
  mcpServers: fleet("risky", MCP_SERVERS),
  codexMcpToolApprovals: fleet("guard"),
  disabledSkills: fleet(),
} as const satisfies Rows<typeof ServerSettings.fields>;

/** One project's overrides (`projectSettingsOverrides`): as the server key of the same name. */
export const PROJECT_OVERRIDE_CLASSES = {
  waitChecks: machineMeaning("risky"),
  mcpProfile: fleet("guard"),
  mcpSubagentProfile: fleet("guard"),
  playtest: machineMeaning("risky"),
  handoff: machineMeaning("risky"),
  reviewRules: fleet("guard"),
  placementNeeds: fleet(),
  accountOrder: fleet(),
  reviewRulesRepo: fleet("guard"),
  pullRequestHold: fleet("guard"),
  worktreeCleanup: fleet("risky"),
  defaultModelSelection: fleet(),
  defaultRuntimeMode: fleet("guard"),
  defaultThreadEnvMode: fleet(),
  newWorktreesStartFromOrigin: fleet(),
  worktreeSubmodules: fleet(),
  defaultAutoPull: fleet(),
  defaultProjectScripts: fleet(),
  enableAgentBrowserAccess: fleet("guard"),
  enableAgentDeviceAccess: fleet("guard"),
  textGenerationModelSelection: fleet(),
  threadTitleInstructions: fleet(),
  sourceControlWriterModelSelection: fleet(),
  reviewGuideModelSelection: fleet(),
  reviewGuideInstructions: fleet(),
  sourceControlWritingStyle: fleet(),
  removeAgentCreditsOnMerge: fleet(),
  branchNamingMode: fleet(),
  branchNamePrefix: fleet(),
  branchNameInstructions: fleet(),
  pullRequestMergeMethod: fleet(),
  sidebarAutoSettleOnMerge: fleet(),
  sidebarAutoSettleAfterDays: fleet(),
  sidebarAutoSettleKeepPullRequests: fleet(),
  continueThreadsAfterServerUpdate: fleet(),
  responseStreamingMode: fleet(),
  speechProjectCustomWords: fleet(),
  providerInstances: machineMeaning("risky"),
  mcpServers: fleet("risky", MCP_SERVERS),
  disabledSkills: fleet(),
} as const satisfies Rows<typeof ProjectSettingsOverrides.fields>;

/** One client's settings (a browser's or the desktop app's). */
export const CLIENT_SETTING_CLASSES = {
  calmSidebarEnabled: fleet(),
  ownerQuestionsPage: fleet(),
  assistantChatView: fleet(),
  desktopUpdatesOncePerDay: fleet(),
  notificationMode: fleet(),
  hostRequestNotificationsEnabled: fleet(),
  inAppNotificationsEnabled: fleet(),
  notificationsOnlyWhenNeeded: fleet(),
  diffColorScheme: fleet(),
  chatWidth: fleet(),
  htmlPreviewWidth: fleet(),
  usageLimitsShowUsed: fleet(),
  effortDisplay: fleet(),
  loadBalancingEnabled: fleet(),
  loadBalancingWeights: fleet(),
  appearanceContrast: fleet(),
  panelAnimationDurationMs: fleet(),
  browserDefaultViewport: fleet(),
  browserDefaultZoomFactor: fleet(),
  browserDefaultAppearance: fleet(),
  browserRecordingFrameRate: fleet(),
  browserRecordingShowKeyPresses: fleet(),
  browserRecordingShowMousePresses: fleet(),
  browserLinkTarget: fleet(),
  browserSearchEngine: fleet(),
  browserCustomSearchUrl: fleet(),
  browserAutoShowFloatingPreview: fleet(),
  browserProfiles: fleet(),
  browserDefaultProfileId: fleet(),
  confirmQuit: fleet(),
  keepRunningInTray: device(),
  confirmThreadArchive: fleet(),
  confirmTerminalClose: fleet(),
  confirmThreadDelete: fleet(),
  confirmThreadUnpin: fleet(),
  diffFilesCollapsed: fleet(),
  diffIgnoreWhitespace: fleet(),
  diffLayout: fleet(),
  environmentIdentificationMode: fleet(),
  glassOpacity: fleet(),
  fontSizeInterface: fleet(),
  fontSizePrompt: fleet(),
  fontSizeCode: fleet(),
  fontSizeTerminal: fleet(),
  fontFamilyCode: fleet(),
  fontFamilyComposer: fleet(),
  fontFamilySans: fleet(),
  fontFamilyTerminal: fleet(),
  fontSmoothing: fleet(),
  onboardingCompletedAt: device(),
  githubStarPromptDismissed: STATE,
  labsWarningAccepted: STATE,
  persistComposerContextStrip: fleet(),
  sharedPanelWidth: fleet(),
  // Moved to the server's settings; the client only migrates old values up.
  favorites: STATE,
  providerModelPreferences: STATE,
  pullRequestMergeMethodOverrides: fleet(),
  pullRequestLinksOpenInApp: fleet(),
  composerRichTextEnabled: fleet(),
  sendShortcut: fleet(),
  followUpBehavior: fleet(),
  sideThreadOpenTarget: fleet(),
  fileLinkOpenTarget: fleet(),
  proactivePanelsEnabled: fleet(),
  showSkillsInSlashMenu: fleet(),
  boringSidebarEnabled: fleet(),
  boringSidebarMultilineRows: fleet(),
  threadPopoutWindowsEnabled: fleet(),
  toolCallVisibility: fleet(),
  foldBackgroundUpdates: fleet(),
  openThreadsAtLastUserMessage: fleet(),
  screenReaderAnnouncements: fleet(),
  screenReaderWindowTitle: fleet(),
  threadDetailsUsageEnabled: fleet(),
  threadDetailsItems: fleet(),
  threadDetailsOrder: fleet(),
  sidebarRowLayout: fleet("harmless", THEME),
  sidebarRowLayoutSetAt: STATE,
  sidebarWorkingShelfEnabled: fleet(),
  sidebarThreadGroupTint: fleet(),
  sidebarProjectGroupingMode: fleet(),
  sidebarProjectGroupingOverrides: fleet(),
  sidebarProjectSortOrder: fleet(),
  sidebarThreadSortOrder: fleet(),
  timestampFormat: fleet(),
  voiceMicrophone: device(),
  voiceMicrophones: device(),
  voiceShortcutMode: fleet(),
  readAloud: fleet(),
  speechLanguage: fleet(),
  speechTranslateToEnglish: fleet(),
  speechCustomWords: fleet(),
  speechSilenceFiltering: fleet(),
  speechStreaming: fleet(),
  speechRemoveFillerWords: fleet(),
  speechPostProcessingPrompt: fleet(),
  speechCorrectionWord: fleet(),
  language: fleet(),
  snapShotEnabled: fleet(),
  snapShotIncludeAccessibility: fleet(),
  snapShotShortcut: fleet(),
  snapShotPlaySound: fleet(),
  snapShotSound: fleet(),
  snapShotFlash: fleet(),
  snapShotAnimations: fleet(),
  wordWrap: fleet(),
  broadcastMode: fleet(),
  mathRenderingEnabled: fleet(),
  // This device's telemetry choice; never spread to other machines.
  telemetryTier: device("guard"),
  telemetryTierUpdatedAt: STATE,
} as const satisfies Rows<typeof ClientSettingsSchema.fields>;

/**
 * The desktop app's own settings file (`DesktopAppSettings.ts` in apps/desktop, which checks its keys
 * against these in `forkSettingClasses.test.ts` there).
 */
export const DESKTOP_SETTING_CLASSES = {
  customFrontend: device("guard"),
  localEnvironmentEnabled: device(),
  linuxPasswordStore: device(),
  mainWindowBounds: device(),
  mainWindowMaximized: device(),
  serverExposureMode: device("guard"),
  tailscaleServeEnabled: device("guard"),
  tailscaleServePort: device("guard"),
  updateChannel: fleet("guard"),
  updateChannelConfiguredByUser: STATE,
  wslBackendEnabled: device(),
  wslDistro: device(),
  wslOnly: device(),
} as const satisfies Record<string, ForkSettingClass>;

/** Files next to `settings.json` and setup steps that are not a settings key. */
const SETUP_CLASSES = {
  keybindings: fleet(),
  publishedThemes: fleet("harmless", THEME),
  secretsStore: row("secret", "person", tool("request_secret")),
  providerSignIn: row("secret", "person"),
  providerAccountAdd: fleet("person"),
  machineLink: row("machine-name", "person", tool("t3_environment_link")),
} as const satisfies Record<string, ForkSettingClass>;

/** The sections of the kit's machine file (`/etc/fork-kit/machine.json`, root-owned). */
const KIT_MACHINE_FILE_CLASSES = {
  "agent-guards": fleet("guard"),
  cleaner: machineMeaning("risky"),
  clock: machineMeaning("risky"),
  desk: machineName(),
  disk: machineMeaning("risky"),
  "fork-align": fleet("risky"),
  gardener: fleet("risky"),
  golive: machineMeaning("guard"),
  "golive-host": machineMeaning("guard"),
  heavy: machineMeaning("risky"),
  homelab: machineName("risky"),
  "model-guard": fleet("guard"),
  "pc-agents": machineMeaning("risky"),
  "provider-hooks": fleet("guard"),
  "unit-watch": machineMeaning("risky"),
  "update-policy": fleet("guard"),
} as const satisfies Record<string, ForkSettingClass>;

/** Every table, by the prefix the inventory writes before a key. */
const FORK_SETTING_CLASS_TABLES = {
  server: SERVER_SETTING_CLASSES,
  projectOverride: PROJECT_OVERRIDE_CLASSES,
  client: CLIENT_SETTING_CLASSES,
  desktop: DESKTOP_SETTING_CLASSES,
  setup: SETUP_CLASSES,
  kit: KIT_MACHINE_FILE_CLASSES,
} as const satisfies Record<string, Readonly<Record<string, ForkSettingClass>>>;

const TABLE_TITLES: { readonly [Prefix in keyof typeof FORK_SETTING_CLASS_TABLES]: string } = {
  server: "Server (`settings.json`)",
  projectOverride: "Project overrides",
  client: "Client (each browser or desktop app)",
  desktop: "Desktop app",
  setup: "Files and setup steps",
  kit: "Kit machine file (`machine.json` sections)",
};

const agentPathText = (path: ForkSettingAgentPath) =>
  path === "self" ? "T3 itself" : "tool" in path ? `\`${path.tool}\`` : `none (${path.none})`;

/** A Markdown table with its columns padded, as the repository's formatter writes it. */
function markdownTable(rows: ReadonlyArray<ReadonlyArray<string>>): ReadonlyArray<string> {
  const all = [["Setting", "Sync", "Safety", "Agent path"], ...rows];
  const widths = all[0]!.map((_, column) => Math.max(...all.map((cells) => cells[column]!.length)));
  const line = (cells: ReadonlyArray<string>) =>
    `| ${cells.map((cell, column) => cell.padEnd(widths[column]!)).join(" | ")} |`;
  return [line(all[0]!), line(widths.map((width) => "-".repeat(width))), ...rows.map(line)];
}

/** docs/fork/settings/INVENTORY.md: the tables above as Markdown, rows sorted by key. */
export function renderForkSettingInventory(): string {
  const lines = [
    "# Settings inventory",
    "",
    "Fork only. Generated from `packages/contracts/src/forkSettingClasses.ts`; do not edit. After a change",
    "there, write it again with `vp test run packages/contracts/src/forkSettingClasses.test.ts -u`.",
    "",
    "- **Sync**: `fleet` one value for every machine; `machine-meaning` one rule each machine resolves",
    "  from its own facts; `machine-name` this machine's name or its own records; `device` one browser,",
    "  app or OS setup; `secret` never sent over a link; `state` bookkeeping T3 writes itself.",
    "- **Safety** (for an agent's change): `harmless` at once; `risky` at once, then a check that rolls it",
    "  back; `guard` after the person agrees; `person` a card for the person.",
    "- **Agent path**: the T3 tool that changes it today, or the issue that adds one.",
  ];
  for (const [prefix, table] of Object.entries(FORK_SETTING_CLASS_TABLES)) {
    const entries: ReadonlyArray<[string, ForkSettingClass]> = Object.entries(table);
    const cells = [...entries]
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
      .map(([key, { sync, safety, agentPath }]) => [
        `\`${prefix}.${key}\``,
        sync,
        safety,
        agentPathText(agentPath),
      ]);
    lines.push(
      "",
      `## ${TABLE_TITLES[prefix as keyof typeof TABLE_TITLES]}`,
      "",
      ...markdownTable(cells),
    );
  }
  return `${lines.join("\n")}\n`;
}
