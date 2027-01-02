/**
 * Fork: every setting this fork adds, so a new one touches no upstream file. Add its field, patch
 * field, patch rule and a forkDefaults.ts row here. Never import settings.ts; `automaticUpdates`
 * alone stays inline there ({@link FORK_INLINE_SERVER_KEYS}). See docs/fork/updates.md.
 */
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { NonNegativeInt, TrimmedString } from "./baseSchemas.ts";
import {
  DEFAULT_HANDOFF_SETTINGS,
  HandoffSettingsFromSettingsFile,
  HandoffSettingsPatch,
} from "./handoff.ts";
import {
  HOST_TOOLS_OUTSIDE_INPUT_MAX,
  HostToolsOutsideInputFromSettingsFile,
  HostToolsOutsideInputPatch,
  HostToolsSettingsFromSettingsFile,
  HostToolsSettingsPatch,
} from "./forkHostTools.ts";
import {
  MCP_CARRIED_PROFILES_APPLY,
  MCP_PROFILE_ALL,
  MCP_SUBAGENT_INHERIT,
  MCP_THREAD_PROFILES_MAX,
  McpCarriedProfiles,
  McpCarriedProfilesFromSettingsFile,
  McpProfileName,
  McpProfilePatch,
  McpProfileRef,
  McpProfilesFromSettingsFile,
  McpProfilesPatch,
  McpProjectProfileRefPatch,
  McpThreadProfiles,
  McpThreadProfilesPatch,
} from "./mcpProfile.ts";
import {
  DEFAULT_MODEL_POLICY,
  ModelPolicyFromSettingsFile,
  ModelPolicyPatch,
} from "./modelPolicy.ts";
import {
  DEFAULT_PLACEMENT_SETTINGS,
  PlacementNeedsFromSettingsFile,
  PlacementNeedsPatch,
  PlacementNeedsProjectPatch,
  PLACEMENT_WEIGHTS_MAX,
  PlacementSettingsFromSettingsFile,
  PlacementSettingsPatch,
} from "./placement.ts";
import { PlaytestSettingsFromSettingsFile, PlaytestSettingsPatch } from "./playtest.ts";
import { ProviderInstanceId } from "./providerInstance.ts";
import {
  HiddenUsageWindows,
  HiddenUsageWindowsFromSettingsFile,
  USAGE_PLAN_LABELS_MAX,
  UsagePlanLabelsFromSettingsFile,
  UsagePlanLabelsPatch,
} from "./forkUsageLimitsDisplay.ts";
import {
  RemovedBuiltInProviderInstances,
  RemovedBuiltInProviderInstancesFromSettingsFile,
} from "./forkRemovedProviderInstances.ts";
import {
  DEFAULT_REVIEW_RULES,
  ReviewRulesFromSettingsFile,
  ReviewRulesPatch,
  ReviewRulesProjectPatch,
  ReviewRulesRepoFromSettingsFile,
} from "./reviewRules.ts";
import {
  PullRequestHoldFromSettingsFile,
  PullRequestHoldProjectPatch,
} from "./forkPullRequestHold.ts";
import { ThreadRolesFromSettingsFile, ThreadRolesPatch } from "./threadRoles.ts";
import { AssistantSettingsFromSettingsFile, AssistantSettingsPatch } from "./assistant.ts";
import { ArmedSweepSettingsFromSettingsFile, ArmedSweepSettingsPatch } from "./forkArmedSweep.ts";
import {
  CheckoutCleanupCommand,
  CheckoutCleanupCommandFromSettingsFile,
} from "./forkCheckoutCleanup.ts";
import {
  DEFAULT_ORCHESTRATOR_STATE_SETTINGS,
  OrchestratorStateSettingsFromSettingsFile,
  OrchestratorStateSettingsPatch,
} from "./forkOrchestratorState.ts";
import {
  StopFinishedChildrenSettingsFromSettingsFile,
  StopFinishedChildrenSettingsPatch,
} from "./stopFinishedChildren.ts";
import { LanesSettingsFromSettingsFile, LanesSettingsPatch } from "./forkLanes.ts";
import {
  ACCOUNT_THREAD_RULES_MAX,
  AccountThreadRulesFromSettingsFile,
  AccountThreadRulesPatch,
} from "./forkAccountThreadRules.ts";
import {
  AccountOrder,
  AccountOrderFromSettingsFile,
  DEFAULT_USAGE_PACING_INSTANCE_SETTINGS,
  UsagePacingFromSettingsFile,
  UsagePacingGateMode,
  UsagePacingInstanceSettingsPatch,
  UsagePacingExempt,
  UsagePacingExemptPatch,
  UsagePacingLowerEffort,
} from "./usagePacing.ts";
import {
  AgentSlotsSettings,
  AgentSlotsSettingsPatch,
  DEFAULT_AGENT_SLOTS_SETTINGS,
  WaitChecks,
  WaitChecksFromSettingsFile,
  WaitForSettings,
  WaitForSettingsPatch,
} from "./waitFor.ts";

// Fork modules settings.ts re-exports, so each is in settings.ts's import closure: one that imports a
// value from an upstream module that itself imports settings.ts (orchestrationV2.ts does, through
// assets, server, resourceTelemetry and ipc) makes a cycle that crashes at load. Those go in
// forkContracts.ts.
export * from "./assistant.ts";
export * from "./forkAccountThreadRules.ts";
export * from "./forkArmedSweep.ts";
export * from "./forkCheckoutCleanup.ts";
export * from "./forkEnvironmentFileLinks.ts";
export * from "./forkFeatures.ts";
export * from "./forkFleetUsage.ts";
export * from "./forkRemoteTaskProvider.ts";
export * from "./forkGuardApprovals.ts";
export * from "./forkHostTools.ts";
export * from "./forkIssuesConfig.ts";
export * from "./forkMcpProfileFacts.ts";
export * from "./forkNeedsYouSteps.ts";
export * from "./forkOwnerQuestionList.ts";
export * from "./forkOrchestratorState.ts";
export * from "./forkOwnerQuestions.ts";
export * from "./forkPromptMirror.ts";
export * from "./forkPullRequestHold.ts";
export * from "./forkRemovedProviderInstances.ts";
export * from "./forkSupervisor.ts";
export * from "./forkUsageLimitsDisplay.ts";
export * from "./handoff.ts";
export * from "./mcpProfile.ts";
export * from "./mcpProfileResolve.ts";
export * from "./mcpProfileDrivers.ts";
export * from "./modelPolicy.ts";
export * from "./placement.ts";
export * from "./playtest.ts";
export * from "./reviewRules.ts";
export * from "./stopFinishedChildren.ts";
export * from "./forkAssistantSender.ts";
export * from "./forkLanes.ts";
export * from "./threadRoles.ts";
export * from "./usagePacing.ts";

/** How often usage limits refresh while no client watches; 0 turns it off. */
const DEFAULT_HEADLESS_USAGE_REFRESH_INTERVAL = Duration.minutes(10);
const DEFAULT_LIMIT_RESUME_CHILD_MAX_AGE = Duration.hours(24);
const DEFAULT_LIMIT_RESUMES_PER_ACCOUNT = 3;

/** `roleQuestionsWait` read leniently: anything but `false` waits (upstream's behaviour). */
const RoleQuestionsWaitFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.Boolean,
    SchemaTransformation.transform({
      decode: (raw: unknown): boolean => raw !== false,
      encode: (wait: boolean): unknown => wait,
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed(true)),
);

export const PiFolderLimit = Schema.Literals(["anywhere", "ask", "only"]);
/** Why no project gets a folder now. Clients show it in the person's language. */
export const PI_LIMITS_UNREADABLE =
  "T3 cannot read the saved Pi folder limits: repair or restore its settings file, or choose a limit in Settings → Threads → Pi folder limit, then try again.";

export interface PiFolderPolicy {
  readonly limit: typeof PiFolderLimit.Type;
  readonly roots: readonly string[];
  /** T3's own data. Asks even where the project contains it. */
  readonly t3Folders?: readonly string[];
  /** T3's settings file, wherever a link puts it. Asks even inside a project. */
  readonly t3Files?: readonly string[];
  /** Where the agent accounts in T3's settings keep their own settings, hooks and skills. */
  readonly agentFolders?: readonly string[];
  /** Why Pi must not run, when a chosen limit cannot be read. */
  readonly stopped?: string;
}

/** The server settings file's fork fields; each carries its default. */
export const ForkServerSettingsFields = {
  /** Optional executable asked before an automatic update; a non-zero exit means "not now". */
  automaticUpdatesQuietCommand: TrimmedString.pipe(Schema.withDecodingDefault(Effect.succeed(""))),
  /** Optional executable that runs every server update instead of T3's own launcher handoff (the
   * Update button, a client's request, automatic updates); exit 0 means it took the update over. */
  updateCommand: TrimmedString.pipe(Schema.withDecodingDefault(Effect.succeed(""))),
  /** Answers "is T3 busy?" read-only on loopback (GET /api/fork/activity); off by default. */
  activityProbe: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(false))),
  /** Usage pacing per provider instance; an instance without an entry has no reserve. */
  usagePacing: UsagePacingFromSettingsFile.pipe(Schema.withDecodingDefault(Effect.succeed({}))),
  /** The usage pacing gate on agent-delegated tasks; `advise` by default (`off` keeps upstream's behaviour). */
  usagePacingGate: UsagePacingGateMode.pipe(Schema.withDecodingDefault(Effect.succeed("advise"))),
  /** Effort levels the gate may lower to; empty never lowers one. */
  usagePacingLowerEffort: UsagePacingLowerEffort.pipe(
    Schema.withDecodingDefault(Effect.succeed({})),
  ),
  /** Starts the gate lets through while ahead of pace; both off by default. */
  usagePacingExempt: UsagePacingExempt.pipe(
    Schema.withDecodingDefault(Effect.succeed({ lenses: false, issueLabels: [] })),
  ),
  /** Automatically move to another account of the same provider when one is spent and no hand-written order is set. */
  accountFailover: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Accounts new delegated work moves through when its own is spent; empty uses accountFailover when on. */
  accountOrder: AccountOrderFromSettingsFile.pipe(Schema.withDecodingDefault(Effect.succeed([]))),
  /** The owner's rule per thread for the order: `follow` (no entry), `pin` or `pause`. */
  accountThreadRules: AccountThreadRulesFromSettingsFile,
  /** Tell agents they may delegate without an explicit request. */
  proactiveDelegation: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Waits are on for fresh installs. Saved sparse blocks keep their old field defaults. */
  waitFor: WaitForSettings.pipe(
    Schema.withDecodingDefault(
      Effect.succeed(Schema.decodeSync(WaitForSettings)({ enabled: true })),
    ),
  ),
  /** Named check commands for waits; only settings can add one. Bad entries are dropped on read. */
  waitChecks: WaitChecksFromSettingsFile.pipe(Schema.withDecodingDefault(Effect.succeed({}))),
  /** Agent slot limits on `delegate_task`; on in `observe` mode with typed defaults on fresh installs. */
  agentSlots: AgentSlotsSettings.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_AGENT_SLOTS_SETTINGS)),
  ),
  /** Never more often than `providerHealthRefreshInterval`; 0 turns it off. */
  headlessUsageRefreshInterval: Schema.DurationFromMillis.pipe(
    Schema.withDecodingDefault(
      Effect.succeed(Duration.toMillis(DEFAULT_HEADLESS_USAGE_REFRESH_INTERVAL)),
    ),
  ),
  /** Antigravity limits from the CLI's own `/usage` report (Google account instances). */
  antigravityUsageLimits: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Named MCP profiles besides the built-in `all` and `t3-only`; each checked when used. */
  mcpProfiles: McpProfilesFromSettingsFile,
  /** The MCP profile a thread gets; `all` (or empty) is today's behaviour. Read leniently. */
  mcpProfile: McpProfileRef.pipe(Schema.withDecodingDefault(Effect.succeed(MCP_PROFILE_ALL))),
  /** The MCP profile of a delegated child thread; `inherit` (or empty) follows `mcpProfile`. */
  mcpSubagentProfile: McpProfileRef.pipe(
    Schema.withDecodingDefault(Effect.succeed(MCP_SUBAGENT_INHERIT)),
  ),
  /** The owner's MCP profile pick per thread; it wins over the defaults above. */
  mcpThreadProfiles: McpThreadProfiles,
  /** What a task a linked machine delegates here gets of the profile it carries; `apply` cuts it. */
  mcpCarriedProfiles: McpCarriedProfilesFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(MCP_CARRIED_PROFILES_APPLY)),
  ),
  /** Playtest sessions and their adapter's steps; off by default. A bad value reads as off. */
  playtest: PlaytestSettingsFromSettingsFile.pipe(Schema.withDecodingDefault(Effect.succeed({}))),
  /** Handoff instead of compaction for long threads; ordinary and role threads hand off without a writing turn on fresh installs. A bad value reads as off. */
  handoff: HandoffSettingsFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_HANDOFF_SETTINGS)),
  ),
  piFolderLimit: PiFolderLimit.pipe(
    Schema.withDecodingDefault(Effect.succeed("anywhere" as const)),
  ),
  /** How this machine runs a review lens; off until configured. A bad value reads as off, kept as written. */
  reviewRules: ReviewRulesFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_REVIEW_RULES)),
  ),
  /** Which models agents may pick; `advise` with general defaults on fresh installs. A bad value reads as enforce, nothing allowed. */
  modelPolicy: ModelPolicyFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_MODEL_POLICY)),
  ),
  /** What this machine has and how it places work on linked machines; `enforce` on fresh installs (does nothing until a machine is linked). A bad value reads as off, kept as written. */
  placement: PlacementSettingsFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_PLACEMENT_SETTINGS)),
  ),
  /**
   * Labels a machine must have to take a project's work, for projects without their own; none. A bad
   * value fits no machine, kept as written.
   */
  placementNeeds: PlacementNeedsFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed([])),
  ),
  /** Which thread is the assistant and each project's orchestrator; none. A bad entry drops alone. */
  threadRoles: ThreadRolesFromSettingsFile,
  /** T3 makes and keeps the assistant's thread; off by default. A bad value reads as off. */
  assistant: AssistantSettingsFromSettingsFile,
  /** Stops a finished delegated child's provider session after a grace time; on for fresh installs. A bad value reads as off. */
  stopFinishedChildren: StopFinishedChildrenSettingsFromSettingsFile,
  autoUnlinkFinishedPullRequests: Schema.Boolean.pipe(
    Schema.withDecodingDefault(Effect.succeed(true)),
  ),
  /** A pull request a delegated child links is watched for its parent (issue 851); on for fresh installs. */
  childPullRequestWatch: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Told which threads and pull requests ended, to remove their checkouts. Empty: off. */
  checkoutCleanupCommand: CheckoutCleanupCommandFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed([])),
  ),
  /** Commands whose output state_now and the handoff add under their names (issue 851); none. A bad value reads as none. */
  orchestratorState: OrchestratorStateSettingsFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_ORCHESTRATOR_STATE_SETTINGS)),
  ),
  /** A delegated task's usage-limit stop is reported to its parent once per account and window (issue 881); on for fresh installs. */
  limitReportOnce: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** A delegated child stopped on a usage limit longer ago than this asks its parent instead of resuming (issue 2542); 0 resumes all. */
  limitResumeChildMaxAge: Schema.DurationFromMillis.pipe(
    Schema.withDecodingDefault(
      Effect.succeed(Duration.toMillis(DEFAULT_LIMIT_RESUME_CHILD_MAX_AGE)),
    ),
  ),
  /** Threads stopped on a usage limit resume only while fewer agents than this are live on their account (issue 3169); 0 resumes all at once. */
  limitResumesPerAccount: NonNegativeInt.pipe(
    Schema.withDecodingDefault(Effect.succeed(DEFAULT_LIMIT_RESUMES_PER_ACCOUNT)),
  ),
  /** Lanes under a project's orchestrator (issue 1156); off. A bad value reads as off, a bad lane drops alone. */
  lanes: LanesSettingsFromSettingsFile,
  /** The armed pull request sweep (issue 880); off. A bad value reads as off. */
  armedSweep: ArmedSweepSettingsFromSettingsFile,
  /**
   * Host tools (issue 885): which linked computers are off and which projects may use them; no
   * project. A bad value reads as every computer off and no project, kept as written.
   */
  hostTools: HostToolsSettingsFromSettingsFile,
  /**
   * Host tools (issue 885): threads marked outside input, which get the read tools at most, as do
   * the threads they start; none. A value written another way reads so that no thread loses its mark.
   */
  hostToolsOutsideInput: HostToolsOutsideInputFromSettingsFile,
  /**
   * A role thread's question call waits for the owner, as upstream's does (issue 808). `false` keeps
   * it as an open owner question and the call returns "not answered yet" at once.
   */
  roleQuestionsWait: RoleQuestionsWaitFromSettingsFile,
  /**
   * Built-in default provider instances (such as `codex`) removed for good: not added back on start,
   * not listed, not started; none. A bad entry drops alone (forkRemovedProviderInstances.ts).
   */
  removedBuiltInProviderInstances: RemovedBuiltInProviderInstancesFromSettingsFile.pipe(
    Schema.withDecodingDefault(Effect.succeed([])),
  ),
  /** Usage · Limits windows hidden by id, label, or bucket prefix; empty hides nothing. */
  hiddenUsageWindows: HiddenUsageWindowsFromSettingsFile,
  /** Optional per-provider-instance plan label overrides shown on Usage · Limits; empty overrides none. */
  usagePlanLabels: UsagePlanLabelsFromSettingsFile,
};

/** A key of {@link ForkServerSettingsFields}. */
export type ForkServerSettingKey = keyof typeof ForkServerSettingsFields;

/** The settings patch's fork fields: one per server field, how a client may change it. */
export const ForkServerSettingsPatchFields = {
  automaticUpdatesQuietCommand: Schema.optionalKey(TrimmedString),
  updateCommand: Schema.optionalKey(TrimmedString),
  activityProbe: Schema.optionalKey(Schema.Boolean),
  usagePacing: Schema.optionalKey(
    Schema.Record(ProviderInstanceId, Schema.NullOr(UsagePacingInstanceSettingsPatch)),
  ),
  usagePacingGate: Schema.optionalKey(UsagePacingGateMode),
  usagePacingLowerEffort: Schema.optionalKey(UsagePacingLowerEffort),
  usagePacingExempt: Schema.optionalKey(UsagePacingExemptPatch),
  accountFailover: Schema.optionalKey(Schema.Boolean),
  /** Strict: a save refuses an id that is not an instance id, or one listed twice. */
  accountOrder: Schema.optionalKey(AccountOrder),
  /** Strict: a save refuses a value that is not a rule; `null` removes a thread's rule. */
  accountThreadRules: Schema.optionalKey(AccountThreadRulesPatch),
  proactiveDelegation: Schema.optionalKey(Schema.Boolean),
  waitFor: Schema.optionalKey(WaitForSettingsPatch),
  /** Strict: a save refuses a bad check (reading the file drops it with a warning). */
  waitChecks: Schema.optionalKey(WaitChecks),
  agentSlots: Schema.optionalKey(AgentSlotsSettingsPatch),
  headlessUsageRefreshInterval: Schema.optionalKey(Schema.DurationFromMillis),
  antigravityUsageLimits: Schema.optionalKey(Schema.Boolean),
  /** Strict: a save refuses a bad profile or a built-in name (reading the file keeps it as is). */
  mcpProfiles: Schema.optionalKey(McpProfilesPatch),
  /** A profile name, not `inherit`; the server also refuses a name no profile has. */
  mcpProfile: Schema.optionalKey(McpProfilePatch),
  /** `inherit` or a profile name; the server also refuses a name no profile has. */
  mcpSubagentProfile: Schema.optionalKey(McpProfileName),
  mcpThreadProfiles: Schema.optionalKey(McpThreadProfilesPatch),
  /** Strict: `apply` or `refuse`. */
  mcpCarriedProfiles: Schema.optionalKey(McpCarriedProfiles),
  /** Strict: a save refuses a bad step, an unknown field, or `enabled` without all four steps. */
  playtest: Schema.optionalKey(PlaytestSettingsPatch),
  /** Strict: a save refuses a bad value, an unknown field, or `source: command` without a command. */
  handoff: Schema.optionalKey(HandoffSettingsPatch),
  piFolderLimit: Schema.optionalKey(PiFolderLimit),
  /** Strict: a save refuses a bad field, an unknown key, or a value without `preset`. */
  reviewRules: Schema.optionalKey(ReviewRulesPatch),
  /**
   * Strict: a save refuses a bad row, a `defaultEffort` not in its row's `efforts`, an unknown key,
   * or a value without both `mode` and `allow` (it replaces the stored value whole).
   */
  modelPolicy: Schema.optionalKey(ModelPolicyPatch),
  /** Strict: a save refuses a bad field or an unknown key; a field left out keeps its value. */
  placement: Schema.optionalKey(PlacementSettingsPatch),
  /** Strict: a save refuses a bad label; it replaces a kept bad value. */
  placementNeeds: Schema.optionalKey(PlacementNeedsPatch),
  /** Strict ids; the server also refuses a pointer to a thread that cannot hold the role. */
  threadRoles: Schema.optionalKey(ThreadRolesPatch),
  /** Strict: a save refuses a bad value or an unknown field. */
  assistant: Schema.optionalKey(AssistantSettingsPatch),
  /** Strict: a save refuses a bad value or an unknown field. */
  stopFinishedChildren: Schema.optionalKey(StopFinishedChildrenSettingsPatch),
  autoUnlinkFinishedPullRequests: Schema.optionalKey(Schema.Boolean),
  childPullRequestWatch: Schema.optionalKey(Schema.Boolean),
  checkoutCleanupCommand: Schema.optionalKey(CheckoutCleanupCommand),
  /** Strict: a save refuses a bad source, a name listed twice or an unknown field. */
  orchestratorState: Schema.optionalKey(OrchestratorStateSettingsPatch),
  limitReportOnce: Schema.optionalKey(Schema.Boolean),
  limitResumeChildMaxAge: Schema.optionalKey(Schema.DurationFromMillis),
  limitResumesPerAccount: Schema.optionalKey(NonNegativeInt),
  /** Strict: a save refuses a bad lane name or definition; `null` removes one lane. */
  lanes: Schema.optionalKey(LanesSettingsPatch),
  /** Strict: a save refuses a bad value, an unknown field or an interval below 60 seconds. */
  armedSweep: Schema.optionalKey(ArmedSweepSettingsPatch),
  /** Strict: both fields, a bad time or id, a project listed twice or an unknown key is refused. */
  hostTools: Schema.optionalKey(HostToolsSettingsPatch),
  /** Strict ids; `true` marks a thread, `null` removes its mark. */
  hostToolsOutsideInput: Schema.optionalKey(HostToolsOutsideInputPatch),
  roleQuestionsWait: Schema.optionalKey(Schema.Boolean),
  /** Strict: a save refuses an id that is not an instance id, or one listed twice. */
  removedBuiltInProviderInstances: Schema.optionalKey(RemovedBuiltInProviderInstances),
  /** Strict: non-blank unique entries up to HIDDEN_USAGE_WINDOWS_MAX. */
  hiddenUsageWindows: Schema.optionalKey(HiddenUsageWindows),
  /** Strict: provider instance id to non-blank plan label; `null` removes an override. */
  usagePlanLabels: Schema.optionalKey(UsagePlanLabelsPatch),
} satisfies Record<ForkServerSettingKey, unknown>;

/**
 * `replace` whole; `merge-fields` the named fields; `fields` each named field by its own rule. Per
 * entry (`null` removes): `mergeEntries` merges, starting from defaults; `replaceEntries` replaces
 * whole, newest last. A save leaving more than `maxEntries` (and more than before) is refused.
 */
export type ForkPatchRule =
  | "replace"
  | "merge-fields"
  | { readonly mergeEntries: Readonly<Record<string, unknown>> }
  | { readonly replaceEntries: { readonly maxEntries?: number; readonly emptyClears?: true } }
  | { readonly fields: Readonly<Record<string, ForkPatchRule>> };

/** One rule per fork patch field. */
export const FORK_PATCH_RULES: { readonly [K in ForkServerSettingKey]: ForkPatchRule } = {
  automaticUpdatesQuietCommand: "replace",
  updateCommand: "replace",
  activityProbe: "replace",
  usagePacing: { mergeEntries: DEFAULT_USAGE_PACING_INSTANCE_SETTINGS },
  usagePacingGate: "replace",
  // A level left out of the patch is removed.
  usagePacingLowerEffort: "replace",
  // A field left out keeps its value; the label list is one field, replaced whole.
  usagePacingExempt: "merge-fields",
  accountFailover: "replace",
  // The order is one list: a save replaces it whole.
  accountOrder: "replace",
  // One rule per thread, so two saves for different threads keep both; a save past the cap is refused.
  accountThreadRules: { replaceEntries: { maxEntries: ACCOUNT_THREAD_RULES_MAX } },
  proactiveDelegation: "replace",
  waitFor: "merge-fields",
  // A check left out of the patch is removed.
  waitChecks: "replace",
  // `maxPerAccount` is one field, so a patch that names it replaces the whole map.
  agentSlots: "merge-fields",
  headlessUsageRefreshInterval: "replace",
  antigravityUsageLimits: "replace",
  // One profile per entry, so two people editing different profiles keep both.
  mcpProfiles: { replaceEntries: {} },
  mcpProfile: "replace",
  mcpSubagentProfile: "replace",
  // One pick per thread, so two picks at once keep both; a save past the cap is refused.
  mcpThreadProfiles: { replaceEntries: { maxEntries: MCP_THREAD_PROFILES_MAX } },
  mcpCarriedProfiles: "replace",
  // Whole, so a step left out is removed and the strict check sees the value that is saved.
  playtest: "replace",
  // Whole, so the strict check (thread cap included) sees the value that is saved.
  handoff: "replace",
  piFolderLimit: "replace",
  // Whole, so the strict check sees the value that is saved; two saves at once, the last one wins.
  reviewRules: "replace",
  // Whole, as playtest, so the strict check sees the value that is saved; two saves at once, the last
  // one wins. The patch has no defaults, so a save that leaves out `mode` or `allow` is refused.
  modelPolicy: "replace",
  // A field left out keeps its value. Over a kept unreadable value only a save of every field is
  // taken (it replaces the text); the save check refuses a partial one, and a save whose
  // `unreadable` is not the stored text (a stale window's, forkSettingsPatch.ts). One weight per
  // machine, so two windows setting different machines keep both (`null` removes one, `{}` all).
  placement: {
    fields: {
      weights: { replaceEntries: { maxEntries: PLACEMENT_WEIGHTS_MAX, emptyClears: true } },
    },
  },
  placementNeeds: "replace",
  // One orchestrator per project entry, so two people setting different projects keep both; two
  // saves of the same project, the last one wins.
  threadRoles: {
    fields: {
      assistant: "replace",
      orchestrators: { replaceEntries: {} },
      subOrchestrators: { replaceEntries: {} },
      gardeners: { replaceEntries: {} },
    },
  },
  assistant: "merge-fields",
  stopFinishedChildren: "merge-fields",
  autoUnlinkFinishedPullRequests: "replace",
  childPullRequestWatch: "replace",
  checkoutCleanupCommand: "replace",
  // One list: a save replaces it whole, so the strict check sees the value that is saved.
  orchestratorState: "replace",
  limitReportOnce: "replace",
  limitResumeChildMaxAge: "replace",
  limitResumesPerAccount: "replace",
  // One lane per entry, so two saves for different lanes keep both.
  lanes: { fields: { enabled: "replace", definitions: { replaceEntries: {} } } },
  armedSweep: "merge-fields",
  // Whole, as modelPolicy, so a save over a kept unreadable value replaces it and the strict check
  // sees the value that is saved; two saves at once, the last one wins.
  hostTools: "replace",
  // One mark per entry, so two saves for different threads keep both: a stale whole-value save
  // could otherwise remove a mark, which gives its thread the write tools back.
  hostToolsOutsideInput: { replaceEntries: { maxEntries: HOST_TOOLS_OUTSIDE_INPUT_MAX } },
  roleQuestionsWait: "replace",
  // One list: a save replaces it whole.
  removedBuiltInProviderInstances: "replace",
  // One list: a save replaces it whole.
  hiddenUsageWindows: "replace",
  // One override per provider instance, so two saves for different instances keep both; `null` clears one, `{}` clears all.
  usagePlanLabels: { replaceEntries: { maxEntries: USAGE_PLAN_LABELS_MAX, emptyClears: true } },
};

/**
 * The client settings' fork fields (stored on each device, not on the server). A save may name any
 * of them: upstream's `ClientSettingsPatch` is part of the settings these are spread into.
 */
export const ForkClientSettingsFields = {
  /** Calm sidebar: role threads on top, every other thread folded into one group; on for fresh installs. */
  calmSidebarEnabled: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /**
   * Issues opens the fork's "Waiting on you" page (owner questions of every project); off gives
   * upstream's Issues page back. On (owner decision, fork issue 828).
   */
  ownerQuestionsPage: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /** Assistant chat view: the assistant's thread drawn as text bubbles with its face; on. */
  assistantChatView: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true))),
  /**
   * Desktop app: automatic checks offer at most one update in 24 hours; off for a new install
   * (every new version is offered at once).
   */
  desktopUpdatesOncePerDay: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(false))),
};

/** Fork settings a project may override; listed in `PROJECT_SCOPED_SERVER_SETTING_KEYS`. */
export const FORK_PROJECT_SCOPED_KEYS = [
  // A project lists every check it uses; its map replaces the server's.
  "waitChecks",
  "mcpProfile",
  "mcpSubagentProfile",
  // A project's adapter replaces the server's whole, `enabled` included.
  "playtest",
  // A project's value replaces the server's whole.
  "handoff",
  "piFolderLimit",
  // A project's value replaces the server's whole, `preset` included.
  "reviewRules",
  // A project's needs replace the server's whole.
  "placementNeeds",
  // A project's order replaces the server's whole, not per provider (a Claude-only one leaves its
  // Codex tasks with no order); an empty one moves nothing by order there.
  "accountOrder",
] as const satisfies ReadonlyArray<ForkServerSettingKey>;

/**
 * Fork keys only a project has, never the server: a project's fact, not a setting it overrides.
 * `reviewRulesRepo`: the GitHub repo its lens tools act on when its workspace has no GitHub remote.
 * `pullRequestHold`: a project's skip labels and hold check name for watched PRs put on hold.
 */
export const FORK_PROJECT_ONLY_KEYS = ["reviewRulesRepo", "pullRequestHold"] as const;

/** Drops a `null`: it is a save's "clear", never a project's own value. */
const dropNull = <A>(raw: Option.Option<A>): Option.Option<A> =>
  Option.filter(raw, (entry): boolean => entry !== null);

/**
 * A clear-by-`null` project key in the file: a `null` reads as left out (the server's) and is never
 * written. `Schema.Null` first, as the lenient file schemas take any value. The patch has its own
 * schema (`ForkProjectOverridePatchFields`), so a client's clear still keeps its `null`.
 */
const nullReadsAsUnset = <S extends Schema.Top>(value: S) =>
  Schema.optionalKey(Schema.Union([Schema.Null, value])).pipe(
    Schema.decodeTo(
      Schema.optionalKey(Schema.Union([Schema.Null, Schema.toType(value)])),
      SchemaTransformation.transformOptional({ decode: dropNull, encode: dropNull }),
    ),
  );

/** A project's overrides of fork settings, as the settings file holds them. */
export const ForkProjectOverrideFields = {
  /** A hand-written `null` still stops Pi: its limits are read from the file by themselves. */
  piFolderLimit: nullReadsAsUnset(PiFolderLimit),
  /** Bad entries are dropped on read; the settings patch refuses them. */
  waitChecks: Schema.optionalKey(WaitChecksFromSettingsFile),
  /** Absent or empty: the server's `mcpProfile`. Read leniently, as the server's. */
  mcpProfile: Schema.optionalKey(McpProfileRef),
  /** Absent or empty: the server's `mcpSubagentProfile`. Read leniently, as the server's. */
  mcpSubagentProfile: Schema.optionalKey(McpProfileRef),
  /**
   * A bad value reads as off for that project, never as the server's adapter. `null` is a save's
   * "clear", which the save removes; a hand-written one means the same: it reads as left out, so
   * the project uses the server's (`nullReadsAsUnset`).
   */
  playtest: nullReadsAsUnset(PlaytestSettingsFromSettingsFile),
  /** As `playtest`: a bad value reads as off for that project, never as the server's. */
  handoff: nullReadsAsUnset(HandoffSettingsFromSettingsFile),
  /** As `playtest`; a bad value is also kept as written (reviewRules.ts). */
  reviewRules: nullReadsAsUnset(ReviewRulesFromSettingsFile),
  /**
   * As `playtest`, but a bad value fits no machine for that project (never no needs, never the
   * server's), kept as written.
   */
  placementNeeds: nullReadsAsUnset(PlacementNeedsFromSettingsFile),
  /**
   * Read leniently, as the server's: a bad entry or a repeat is dropped, and a value that is not a
   * list reads as empty (nothing moves by order there), never as the server's. `null` reads as left
   * out, so the project uses the server's order.
   */
  accountOrder: nullReadsAsUnset(AccountOrderFromSettingsFile),
  /**
   * Its own key, not in `reviewRules`, so naming it never replaces the server's review rules. A bad
   * value is kept as written and only the lens tools' repo lookup refuses (reviewRules.ts).
   */
  reviewRulesRepo: nullReadsAsUnset(ReviewRulesRepoFromSettingsFile),
  /**
   * A project's pull request hold check and skip labels (issue 3058). A bad value reads as off,
   * kept as written; `null` reads as left out (unset).
   */
  pullRequestHold: nullReadsAsUnset(PullRequestHoldFromSettingsFile),
} satisfies Record<
  (typeof FORK_PROJECT_SCOPED_KEYS)[number] | (typeof FORK_PROJECT_ONLY_KEYS)[number],
  unknown
>;

/**
 * Fork project keys a project save keeps when the project's entry leaves them out, each with the
 * value that clears it: upstream replaces a project's entry whole, and a client that does not know a
 * key (an older one) leaves it out, which would quietly switch that project to the server's MCP
 * profile or playtest adapter. (`waitChecks` keeps upstream's rule: left out is removed.)
 */
export const FORK_PROJECT_KEYS_KEPT_WHEN_LEFT_OUT = {
  mcpProfile: "",
  mcpSubagentProfile: "",
  playtest: null,
  handoff: null,
  piFolderLimit: null,
  reviewRules: null,
  placementNeeds: null,
  accountOrder: null,
  reviewRulesRepo: null,
  pullRequestHold: null,
} as const satisfies Partial<Record<keyof typeof ForkProjectOverrideFields, "" | null>>;

/** A project's overrides of fork settings in a patch (each project's set is replaced whole). */
export const ForkProjectOverridePatchFields = {
  piFolderLimit: Schema.optionalKey(Schema.NullOr(PiFolderLimit)),
  /** A save refuses a bad check. */
  waitChecks: Schema.optionalKey(WaitChecks),
  /**
   * Any text, as reading keeps it: clients resend a project's whole entry when they save its other
   * settings. The server refuses only a changed value that names no profile (forkSettingsPatch.ts).
   */
  mcpProfile: Schema.optionalKey(McpProjectProfileRefPatch),
  mcpSubagentProfile: Schema.optionalKey(McpProjectProfileRefPatch),
  /**
   * A save refuses a bad step, an unknown field, or `enabled` without all four steps. Left out keeps
   * the stored value; `null` clears it (the project then uses the server's).
   */
  playtest: Schema.optionalKey(Schema.NullOr(PlaytestSettingsPatch)),
  /** As `playtest`: left out keeps the stored value; `null` clears it. */
  handoff: Schema.optionalKey(Schema.NullOr(HandoffSettingsPatch)),
  /**
   * Strict, but a kept unreadable value passes back as clients resend it. Left out keeps the stored
   * value; `null` clears it (the project then uses the server's).
   */
  reviewRules: Schema.optionalKey(Schema.NullOr(ReviewRulesProjectPatch)),
  /**
   * A save refuses a bad label, but takes the kept bad value back unchanged (the server checks it is
   * the stored one). Left out keeps the stored value; `null` clears it.
   */
  placementNeeds: Schema.optionalKey(Schema.NullOr(PlacementNeedsProjectPatch)),
  /**
   * Strict, as the server's: a repeat or an id that is not an instance id is refused. Left out
   * keeps the stored value; `null` clears it (the project then uses the server's order).
   */
  accountOrder: Schema.optionalKey(Schema.NullOr(AccountOrder)),
  /**
   * Any text, as reading keeps it: clients resend a project's whole entry. The server refuses only a
   * changed value that is not `owner/name` (forkSettingsPatch.ts). Left out keeps it; `null` clears it.
   */
  reviewRulesRepo: Schema.optionalKey(Schema.NullOr(Schema.String)),
  /**
   * Strict, but a kept unreadable value passes back as clients resend it. Left out keeps the stored
   * value; `null` clears it.
   */
  pullRequestHold: Schema.optionalKey(Schema.NullOr(PullRequestHoldProjectPatch)),
} satisfies Record<keyof typeof ForkProjectOverrideFields, unknown>;

/**
 * Upstream server boolean settings whose fork new-install default differs. Spread after
 * upstream's fields in `ServerSettings` so upstream's single-line declarations stay untouched.
 */
const enabledByDefault = Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(true)));
// Only override fields that upstream already defines. Its declarations determine the field types.
type DefaultOn<K extends string> = Partial<Record<K, typeof enabledByDefault>>;
export const ForkServerDefaultOverrides: DefaultOn<
  "autoUpdateProviders" | "autoResumeLimitedThreads"
> = {
  autoUpdateProviders: enabledByDefault,
  autoResumeLimitedThreads: enabledByDefault,
};

/**
 * Upstream client boolean settings whose fork new-install default differs. Spread after
 * upstream's fields in `ClientSettingsSchema` so upstream's single-line declarations stay untouched.
 */
export const ForkClientDefaultOverrides: DefaultOn<"inAppNotificationsEnabled"> = {
  inAppNotificationsEnabled: enabledByDefault,
};

/**
 * Fork settings an agent's tool may write. Empty: every fork setting is the person's to change.
 * An entry needs its reason in the pull request that adds it.
 */
export const FORK_AGENT_WRITABLE_KEYS: ReadonlyArray<ForkServerSettingKey> = [];

/**
 * Fork settings written inline in settings.ts, not here: `automaticUpdates` has the name and place
 * of upstream's pending setting, whose line replaces the fork's when it lands.
 */
export const FORK_INLINE_SERVER_KEYS = ["automaticUpdates"] as const;

/** Every server fork setting's key: the inline ones and those of {@link ForkServerSettingsFields}. */
export const FORK_SERVER_SETTING_KEYS: ReadonlyArray<string> = [
  ...FORK_INLINE_SERVER_KEYS,
  ...Object.keys(ForkServerSettingsFields),
];

/**
 * Every fork setting only a person may change: each server, project and client fork key but those
 * in {@link FORK_AGENT_WRITABLE_KEYS}. No T3 tool's input may name one (the server's
 * personOnlySettings test). Derived, so a new fork setting is covered without a row.
 */
export const FORK_PERSON_ONLY_KEYS: ReadonlyArray<string> = [
  ...new Set([
    ...FORK_SERVER_SETTING_KEYS,
    ...Object.keys(ForkProjectOverrideFields),
    ...Object.keys(ForkClientSettingsFields),
  ]),
].filter((key) => !(FORK_AGENT_WRITABLE_KEYS as ReadonlyArray<string>).includes(key));
