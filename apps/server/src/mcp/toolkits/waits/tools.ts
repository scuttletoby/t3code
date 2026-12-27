/**
 * Fork (waits): the agent tools over the wait service. Registered in `layerForkTools`, outside
 * upstream's measured `layerTools`; `ForkAgentContextBudget.test.ts` measures them. A deferring
 * client lists them only after `tool_search` finds them.
 */
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import {
  PlaytestFailure,
  PlaytestToolInput,
  PlaytestToolResult,
} from "@t3tools/contracts/settings";
import {
  WaitCancelInput,
  WaitCancelResult,
  WaitForInput,
  WaitForResult,
  WaitListInput,
  WaitListResult,
  WaitToolFailure,
} from "@t3tools/contracts/waitFor";
import * as Schema from "effect/Schema";
import * as McpSchema from "effect/ai/McpSchema";
import * as Tool from "effect/ai/Tool";
import * as Toolkit from "effect/ai/Toolkit";

import * as ThreadManagementService from "../../../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../../../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../../../peer/RemoteDelegation.ts";
import { Playtest } from "../../../playtest/PlaytestLayer.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import * as McpInvocationContext from "../../McpInvocationContext.ts";
import {
  LensStartToolInput,
  LensStartToolResult,
} from "../../../fork/reviewRules/lensStartTool.ts";
import {
  LensReportToolInput,
  LensReportToolResult,
} from "../../../fork/reviewRules/lensReportTool.ts";
import * as ProviderRegistry from "../../../provider/ProviderRegistry.ts";
import * as ProjectService from "../../../project/ProjectService.ts";
import * as ServerSettings from "../../../serverSettings.ts";
import * as SessionStore from "../../../auth/SessionStore.ts";
import * as BackgroundPolicy from "../../../background/BackgroundPolicy.ts";
import { OwnerDeviceToolResult } from "../../../fork/ownerDevice/ownerDeviceTool.ts";
import { ThreadRolesToolResult } from "../../../fork/threadRolesTool.ts";
import { LensArmToolInput, LensArmToolResult } from "../../../fork/reviewRules/lensArmTool.ts";
import { RolePassToolInput, RolePassToolResult } from "../../../fork/threadRolePassTool.ts";
import {
  LaneBoardResult,
  LaneClaimInput,
  LaneClaimResult,
  LaneReleaseInput,
  LaneReleaseResult,
  LaneStartInput,
  LaneStartResult,
  LaneStopInput,
  LaneStopResult,
  LaneToolsFailure,
} from "../../../fork/lanes/laneTools.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import {
  HostListToolInput,
  HostListToolResult,
  HostReadToolInput,
  HostReadToolResult,
  HostStatToolInput,
  HostStatToolResult,
  hostToolsCallersOnly,
} from "../../../hostTools/hostReadTools.ts";
import { receiveOptions } from "../../../fork/linkedAttachmentTool.ts";
import { HandoffNowToolResult } from "./handoffNow.ts";
import { StateNowToolResult } from "./stateNow.ts";
import {
  NeedsYouStepToolInput,
  NeedsYouStepToolResult,
} from "../../../fork/needsYou/needsYouTool.ts";
import { TaskListInput, TaskListResult } from "./taskList.ts";
import { CODEX_SAFE_POINT_TOOL, SafePointToolResult } from "../../../fork/codexSafePoint.ts";

const dependencies = [
  McpInvocationContext.McpInvocationContext,
  ThreadManagementService.ThreadManagementService,
  Waits,
];

const WaitsToolFailure = Schema.Union([WaitToolFailure, OrchestratorMcpFailure]);

const WaitForTool = Tool.make("wait_for", {
  description:
    'Wait without polling for: a pull request\'s checks or merge, a file, a systemd unit ending, a configured check, or a free agent slot. Set `kind` and its field. Returns at once. End your turn; one message starting with [wait <id>] wakes this thread when it is met, times out or fails; the deadline counts from registration. A unit systemd does not know is refused (it has not started, or ended and was forgotten); unit.missing "ended" counts it as ended at once (a separate wait from one without it).',
  parameters: WaitForInput,
  success: WaitForResult,
  failure: WaitsToolFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Wait for a condition")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // The same condition twice is the same wait.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const WaitListTool = Tool.make("wait_list", {
  description:
    'List this thread\'s waits (scope "project": every wait in the project), the configured checks, agent slot use and, while the armed PR sweep runs, its pull requests that are not green (`armedSweep`). Supervisor rows are only counted; `supervisor: true` lists them.',
  parameters: WaitListInput,
  success: WaitListResult,
  failure: WaitsToolFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "List waits")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const WaitCancelTool = Tool.make("wait_cancel", {
  description:
    "Cancel one wait by id, or every wait of a thread, including waits it handed to its parent. A cancelled wait never sends a message.",
  parameters: WaitCancelInput,
  success: WaitCancelResult,
  failure: WaitsToolFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Cancel waits")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, true)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false);

// Fork (issue 386): the caller's delegated tasks with unread results and live slot use.
const TaskListTool = Tool.make("task_list", {
  description:
    "List this thread's delegated tasks with unread results and live child counts per place. Read only; task_status marks read.",
  parameters: TaskListInput,
  success: TaskListResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
    RemoteDelegation.RemoteDelegation,
    PeerForwarding.PeerForwarding,
  ],
})
  .annotate(Tool.Title, "List delegated tasks")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (playtest): one tool, four actions, on the calling thread's session (docs/fork/playtest.md).
const PlaytestTool = Tool.make("playtest", {
  description:
    "Let a person try this thread's work on a test target, round by round. start (target, optional note) claims it; push runs one round of the project's steps on this thread's worktree and returns when it ends; status shows the session; end releases the target. One session per thread; only a person can switch playtest on.",
  parameters: PlaytestToolInput,
  success: PlaytestToolResult,
  failure: Schema.Union([PlaytestFailure, OrchestratorMcpFailure]),
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
    Playtest,
  ],
})
  .annotate(Tool.Title, "Playtest session")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, true)
  .annotate(Tool.Idempotent, false)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (review rules, issue 888): one read-only review child per lens the head still needs, through
// delegate_task; the server writes each prompt. In the orchestration group; hidden while review rules are off.
const LensStartTool = Tool.make("lens_start", {
  description:
    "Start the review lenses a PR head still needs (project review config, changed paths, lens comments): one read-only review child per lens; the server writes each prompt. A repeat returns running children.",
  parameters: LensStartToolInput,
  success: LensStartToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
    Waits,
  ],
})
  .annotate(Tool.Title, "Start review lenses")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // The same head twice returns the same children.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const LensReportTool = Tool.make("lens_report", {
  description:
    "Post a lens child's report on a PR it reads: T3 writes the first line (lens, reviewer, head) and posts it while the head is the one read. A repeat posts nothing new.",
  parameters: LensReportToolInput,
  success: LensReportToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Post a lens report")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // The same report twice is posted once.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (assistant, issue 879): the role pointers, so the assistant finds each orchestrator. In the
// threads group and the narrow read group (fork/mcpProfile.ts), so the assistant keeps it.
const ThreadRolesTool = Tool.make("t3_thread_roles", {
  description:
    "Threads that hold a role on this server: the assistant, each orchestrator and sub-orchestrator. A row with a problem holds no role now.",
  // No `parameters`: Tool.EmptyParams serializes to `type: "object"`; an empty Schema.Struct({})
  // does not, and clients then reject the whole server (worktree/tools.ts).
  success: ThreadRolesToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
    ProjectService.ProjectService,
    ServerSettings.ServerSettingsService,
    // The catalog says which models have an effort control (fork/orchestratorEffort.ts).
    ProviderRegistry.ProviderRegistry,
  ],
})
  .annotate(Tool.Title, "List role threads")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (calm sidebar CAL6, an owner decision; marks: issue 2098): a project's orchestrator passes its
// role on, or marks its sub-orchestrators and gardener, without a person's click. Only the thread holding it; the save is compare-and-set (fork/threadRolePass.ts).
const RolePassTool = Tool.make("role_pass", {
  description:
    "Pass this thread's role as its project's orchestrator to another top-level thread of the project, such as the one replacing it (your marked threads move with it), or mark one with role. Only the thread holding the role can.",
  parameters: RolePassToolInput,
  success: RolePassToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
    ServerSettings.ServerSettingsService,
  ],
})
  .annotate(Tool.Title, "Pass or mark orchestrator roles")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // A repeat after a pass changes nothing.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (review rules T5, issue 888): arm a PR head only if the gate would pass it; T3 posts its override once and
// pins auto-merge to the head. In the orchestration group; hidden while review rules are off.
const LensArmTool = Tool.make("lens_arm", {
  description:
    "Turn on auto-merge for a PR only if the review gate passes its head. `why`: first post T3's override for a nit-only fix no lens read.",
  parameters: LensArmToolInput,
  success: LensArmToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Arm a reviewed PR")
  .annotate(Tool.Readonly, false)
  // It can merge a pull request.
  .annotate(Tool.Destructive, true)
  // A repeat finds T3's override, posts none again, and arms the same head.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (lanes, issue 1156): the lane tools, in their own group `lanes`; hidden while lanes are off.
const laneDependencies = [
  McpInvocationContext.McpInvocationContext,
  ThreadManagementService.ThreadManagementService,
  LaneStore,
  ServerSettings.ServerSettingsService,
];

// Each lane tool repeats safely: the same start, stop, claim or release twice changes nothing.
const LaneStartTool = Tool.make("lane_start", {
  description:
    "Start a settings-defined lane with a thread of this project acting for it. Returns the generation that thread passes to lane_claim and lane_release.",
  parameters: LaneStartInput,
  success: LaneStartResult,
  failure: LaneToolsFailure,
  failureMode: "return",
  dependencies: laneDependencies,
})
  .annotate(Tool.Title, "Start a lane")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const LaneStopTool = Tool.make("lane_stop", {
  description: "Stop a lane and release its claims.",
  parameters: LaneStopInput,
  success: LaneStopResult,
  failure: LaneToolsFailure,
  failureMode: "return",
  dependencies: laneDependencies,
})
  .annotate(Tool.Title, "Stop a lane")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, true)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const LaneBoardTool = Tool.make("lane_board", {
  description: "This project's lanes, their threads, claims, escalations and recent notes.",
  // No `parameters`: an empty Schema.Struct serializes to a schema MCP clients reject (worktree/tools.ts).
  success: LaneBoardResult,
  failure: LaneToolsFailure,
  failureMode: "return",
  dependencies: laneDependencies,
})
  .annotate(Tool.Title, "Lane board")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const LaneClaimTool = Tool.make("lane_claim", {
  description: "From a lane's thread: claim an item. One lane per item.",
  parameters: LaneClaimInput,
  success: LaneClaimResult,
  failure: LaneToolsFailure,
  failureMode: "return",
  dependencies: laneDependencies,
})
  .annotate(Tool.Title, "Claim an item")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const LaneReleaseTool = Tool.make("lane_release", {
  description: "From a lane's thread: release its claim on an item.",
  parameters: LaneReleaseInput,
  success: LaneReleaseResult,
  failure: LaneToolsFailure,
  failureMode: "return",
  dependencies: laneDependencies,
})
  .annotate(Tool.Title, "Release an item")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (handoff, issue 877): the calling thread asks to hand itself off once this turn ends.
const HandoffNowTool = Tool.make("handoff_now", {
  description:
    "Hand this thread off to a fresh session with a written handoff, once this turn ends and the thread is quiet, instead of a compaction. Only where a person turned handoff on.",
  success: HandoffNowToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Hand off this thread")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // A second call in the same turn asks for the same handoff.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (issue 851): the calling thread's live state, read now, instead of a hand-kept list.
const StateNowTool = Tool.make("state_now", {
  description:
    "This thread's open child tasks, waits, scheduled tasks and linked PRs (watched or not), read now from T3.",
  success: StateNowToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Show this thread's state now")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (seamless prompts, issue 808 row 7): a step only a person at this machine can take, shown
// to the owner on Waiting on you. In no group (fork/mcpProfile.ts), as request_secret: any agent
// may meet an operating system's prompt. Its description is also the guidance to avoid them.
const NeedsYouStepTool = Tool.make("needs_you_step", {
  description:
    "Only if a person at this machine must act (OS permission or password dialog, local sign-in window): record `step`; it shows to the owner. Avoid causing such prompts; use request_secret for passwords/tokens. Never waits: read later with `id`; `withdraw` removes it.",
  parameters: NeedsYouStepToolInput,
  success: NeedsYouStepToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagementService.ThreadManagementService,
  ],
})
  .annotate(Tool.Title, "Record a step that needs a person here")
  .annotate(Tool.Readonly, false)
  .annotate(Tool.Destructive, false)
  // The same open step again records nothing new.
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (owner asks in one place, issue 2269): which connected T3 app the person is using now.
const OwnerDeviceTool = Tool.make("owner_device", {
  description:
    "Which connected T3 app (machine) the owner is using now, from its activity reports. Read only.",
  // No `parameters`: see t3_thread_roles.
  success: OwnerDeviceToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    BackgroundPolicy.BackgroundPolicy,
    SessionStore.SessionStore,
  ],
})
  .annotate(Tool.Title, "Show the owner's app in use")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

// Fork (host tools, issue 885): Stage 1's read tools on a linked computer (docs/fork/host-tools.md §9). Listed only for
// a thread whose project may use host tools here (hostToolsVisibility.ts) and to a linked machine, whose call reaches
// the computer with no thread; any other outside client is not offered them.
const hostReadDependencies = [
  McpInvocationContext.McpInvocationContext,
  ThreadManagementService.ThreadManagementService,
  ServerSettings.ServerSettingsService,
];

const HostReadTool = Tool.make("host_read", {
  description:
    "Read a file on a linked computer (environmentId), 1 MB a page: read on from nextOffset while truncated. Secrets and areas the computer's policy keeps are refused with the reason.",
  parameters: HostReadToolInput,
  success: HostReadToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: hostReadDependencies,
})
  .annotate(Tool.Title, "Read a file on a linked computer")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, hostToolsCallersOnly);

const HostStatTool = Tool.make("host_stat", {
  description: "What a path on a linked computer (environmentId) is: kind, size, modified time.",
  parameters: HostStatToolInput,
  success: HostStatToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: hostReadDependencies,
})
  .annotate(Tool.Title, "Stat a path on a linked computer")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, hostToolsCallersOnly);

const HostListTool = Tool.make("host_list", {
  description:
    "List a folder on a linked computer (environmentId), 2,000 names a page: list again with after: next. A secret shows as its name only.",
  parameters: HostListToolInput,
  success: HostListToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies: hostReadDependencies,
})
  .annotate(Tool.Title, "List a folder on a linked computer")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, true)
  .annotate(McpSchema.EnabledWhen, hostToolsCallersOnly);

// Fork (update barrier, issue 886 B6): what Codex's PreToolUse hook calls (fork/codexSafePoint.ts).
// The T3 tool rule never lists it and lets every thread call it (mcpT3ToolRule.ts).
const UpdateBarrierSafePointTool = Tool.make(CODEX_SAFE_POINT_TOOL, {
  description: "T3's own hook: returns at once, or after an update while one is pausing T3.",
  success: SafePointToolResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
  dependencies,
})
  .annotate(Tool.Title, "Wait at the update barrier")
  .annotate(Tool.Readonly, true)
  .annotate(Tool.Destructive, false)
  .annotate(Tool.Idempotent, true)
  .annotate(Tool.OpenWorld, false)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients);

const ReceiveAttachmentsTool = Tool.make("t3_thread_receive_attachments", receiveOptions)
  .annotate(Tool.Title, "Receive attachments")
  .annotate(Tool.Destructive, true)
  .annotate(McpSchema.EnabledWhen, McpInvocationContext.linkedCallersOnly);

export const WaitsToolkit = Toolkit.make(
  WaitForTool,
  WaitListTool,
  WaitCancelTool,
  TaskListTool,
  PlaytestTool,
  LensStartTool,
  LensReportTool,
  ThreadRolesTool,
  LensArmTool,
  RolePassTool,
  LaneStartTool,
  LaneStopTool,
  LaneBoardTool,
  LaneClaimTool,
  LaneReleaseTool,
  HandoffNowTool,
  StateNowTool,
  NeedsYouStepTool,
  OwnerDeviceTool,
  HostReadTool,
  HostStatTool,
  HostListTool,
  UpdateBarrierSafePointTool,
  ReceiveAttachmentsTool,
);
