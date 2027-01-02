/**
 * Fork: the fork's own service layers, wired into upstream's server.ts in one place each, so that
 * file keeps as few fork lines as it can (.github/fork-seams.json). Each export says where it goes;
 * moving it keeps the same layers, built in the same places, as when they were inline there.
 */
import { Effect, Layer } from "effect";

import * as ServerAutoUpdate from "../cloud/autoUpdate.ts";
import type * as CloudLink from "../cloud/CloudLink.ts";
import * as HoldWorkConnect from "../cloud/holdWorkConnect.ts";
import type * as ServerConfig from "../config.ts";
import type * as AgentAwarenessRelay from "../relay/AgentAwarenessRelay.ts";
import * as LinkedAttachmentForwarding from "./linkedAttachmentForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import * as RemoteDelegation from "../peer/RemoteDelegation.ts";
import type * as ThreadHandoff from "../peer/handoff/ThreadHandoff.ts";
import * as PlaytestRoutes from "../playtest/playtestRoutes.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as HeadlessUsageRefresher from "../usage/HeadlessUsageRefresher.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import * as UsageReadingsHistory from "../usage/UsageReadingsHistory.ts";
import * as WorkAdmission from "../workAdmission.ts";
import * as ActivityProbe from "./activityProbe.ts";
import * as AgentMemory from "./agentMemory.ts";
import * as AgentSlotsCountFile from "./agentSlotsCountFile.ts";
import * as ArmedSweep from "./armedSweep/ArmedSweepLayer.ts";
import * as PrSteps from "./armedSweep/prStepsRoute.ts";
import * as AssistantKeeper from "./assistantKeeper.ts";
import * as AssistantSenderRole from "./assistantSenderRole.ts";
import * as CheckoutCleanup from "./checkoutCleanup.ts";
import * as ChildPullRequestWatch from "./childPullRequestWatch.ts";
import * as ForkCodexHome from "./codexInstanceHome.ts";
import * as DelegatedOrphanScan from "./delegatedResults/DelegatedOrphanScan.ts";
import * as DelegatedResultReminder from "./delegatedResults/DelegatedResultReminder.ts";
import * as FactsCommands from "./factsCommand.ts";
import * as FillerDelegate from "./fillerDelegate.ts";
import * as FreeTimeSide from "./freeTimeSide.ts";
import * as FleetUsage from "./fleetUsage/fleetUsage.ts";
import * as UsagePaceFile from "./fleetUsage/usagePace.ts";
import * as WeeklyCost from "./fleetUsage/weeklyCost.ts";
import * as ForkFeatures from "./forkFeatures.ts";
import * as HandoffOwner from "./handoff/handoffOwner.ts";
import * as HandoffRoutes from "./handoff/handoffRoutes.ts";
import * as HandoffService from "./handoff/HandoffService.ts";
import * as HeldMessages from "./heldMessages.ts";
import * as OwnHandoffRead from "./handoff/ownHandoffRead.ts";
import * as KernelFiles from "./kernelFiles.ts";
import * as LaneStore from "./lanes/LaneStore.ts";
import * as LimitResumeAccount from "./limitResumeAccount.ts";
import * as McpProfileSwitchCheckLayer from "./mcpProfileSwitchCheckLayer.ts";
import * as McpProfileTurnCheck from "./mcpProfileTurnCheck.ts";
import * as ModelPolicyRoutesMarker from "./modelPolicyRoutesMarker.ts";
import * as NoticeDigestShadow from "./noticeDigest/noticeDigestShadow.ts";
import * as OrchestratorEffortNotice from "./orchestratorEffortNotice.ts";
import * as ProtectedAccountCheck from "./protectedAccountCheck.ts";
import * as GatedStarts from "./gatedStarts.ts";
import * as ProtectedGate from "./protectedGate.ts";
import * as PullRequestHold from "./pullRequestHold.ts";
import * as PullRequestWatchSlot from "./pullRequestWatchSlot.ts";
import * as RemoteTaskPrompts from "./remoteTaskPrompts.ts";
import * as LocalTaskPromptWakes from "./localTaskPromptWakes.ts";
import * as LostBackgroundRuns from "./lostBackgroundRuns.ts";
import * as PromptIndex from "./promptIndex.ts";
import * as PromptMirror from "./promptMirror.ts";
import * as QueuedRunsAtReady from "./queuedRunsAtReady.ts";
import * as RemoteTaskMachineLost from "./remoteTaskMachineLost.ts";
import * as NeedsYouRoutes from "./needsYou/needsYouRoutes.ts";
import * as WaitingFacts from "./waitingFacts.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import * as RemoteTaskPromptWakes from "./remoteTaskPromptWakes.ts";
import * as RoleQuestionRoutes from "./roleQuestionRoutes.ts";
import * as RunRecorder from "./runRecords/RunRecorder.ts";
import * as OutsideInputMarks from "./outsideInputMarks.ts";
import * as OverseerProviders from "./overseerProviders.ts";
import * as OrchestratorStateSources from "./orchestratorStateSources.ts";
import * as OwnerQuestionThreadEnd from "./ownerQuestionThreadEnd.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";
import * as SteerIn from "./steerIn.ts";
import * as TaskBudget from "./budgets/taskBudget.ts";
import * as Supervisor from "./supervise/Supervisor.ts";
import * as FinishedPullRequests from "./finishedPullRequests.ts";
import * as SpentAccountHold from "./spentAccountHold.ts";
import * as StopFinishedChildren from "./stopFinishedChildren.ts";
import * as CacheKeepWarm from "./cacheKeepWarm.ts";
import * as ThreadRoleTargets from "./threadRoleTargetsLayer.ts";
import * as ThreadStarters from "./threadStarters.ts";
import * as MachineDrain from "./machineDrain.ts";
import * as MachineRoom from "./machineRoom.ts";
import * as UpdateBarrier from "./updateBarrier.ts";
import * as WorkerWakeSlots from "./workerWakeSlots.ts";
import * as WorktreesDisk from "./worktreesDisk.ts";

/**
 * What the host report reads through: its worktrees disk, and the kernel's small files without the
 * thread pool. The server's other services above it in the chain get the same file system.
 */
export const hostReport = Layer.merge(WorktreesDisk.layer, KernelFiles.layer);

/** Use the orchestrator's event sink and command lock for automatic PR unlinking. */
export const finishedPullRequests = FinishedPullRequests.startup.pipe(
  Layer.provideMerge(FinishedPullRequests.layer),
  Layer.provide(RuntimeLayer.layerEventSink),
);

/** What the MCP tools read through: linked attachments, and a self-read without its own handoff. */
export const linkedAttachmentForwarding = Layer.merge(
  LinkedAttachmentForwarding.layer,
  OwnHandoffRead.layer,
);

/**
 * Wraps upstream's agent activity relay: a held server (`serve --hold-work`) publishes none. A
 * completed handoff run does not alert through upstream's own shell read (fork/handoff/handoffShell.ts).
 */
export const holdWorkAgentActivity = <E, R>(
  relayLayer: Layer.Layer<AgentAwarenessRelay.AgentAwarenessRelay, E, R>,
) => HoldWorkConnect.agentActivityLayer(relayLayer);

/**
 * Upstream's Connect link with its reachability merged in, as server.ts had it, except that a held
 * server starts, registers and releases no tunnel.
 */
export const holdWorkCloudLink = <E, R, ROut2, E2, R2>(
  cloudLinkLayer: Layer.Layer<CloudLink.CloudLink, E, R>,
  reachabilityLayer: Layer.Layer<ROut2, E2, R2>,
) => HoldWorkConnect.layer(cloudLinkLayer).pipe(Layer.provideMerge(reachabilityLayer));

/**
 * In server.ts's `layerRuntimeCoreDependenciesBase`: usage pacer, history and pace file, slot
 * gate, usage refresher, handoff, run records, result reminder, finished children's session stop, parked
 * person steers, `threadRoles` (save check, sender note, the assistant's keeper), `factsCommand`
 * runs, shared runs read, fleet usage round, orchestrator effort notice and thread starters.
 */
export const layerRuntimeServices = Layer.mergeAll(
  // usage-pace.json in the state folder at each usage read, for the gardener (issue 871).
  // What a 5-hour window costs of the week, for the clients' usage bars (issue 2781).
  Layer.mergeAll(UsagePaceFile.layer, WeeklyCost.layer).pipe(
    Layer.provideMerge(UsagePacer.layer.pipe(Layer.provideMerge(UsageReadingsHistory.layer))),
  ),
  // The one slot gate; its count is also written beside server-runtime.json for the agent-slots
  // hook (agentSlotsCountFile.ts, fork issue 849).
  AgentSlotsCountFile.layer.pipe(Layer.provideMerge(SlotGate.layer)),
  // Messages that found no free slot, sent by the server once one is: /mcp and the filler's routes.
  HeldMessages.layer,
  // A delegated child's end rewrites agent-ended.json there, which wakes the slot filler (issue 882).
  AgentSlotsCountFile.endedLayer,
  CheckoutCleanup.layer,
  // overseer-threads.json there: the role threads and their Codex sessions, for overseer-guard on
  // Codex and Antigravity (overseerProviders.ts, issue 1510 S4).
  OverseerProviders.layer,
  // Shadow of a notice digest (one wake per decision): counts, holds nothing.
  NoticeDigestShadow.layer,
  HeadlessUsageRefresher.layer,
  // The orchestratorState sources: part 1 of a handoff and the state_now tool run them (issue 851).
  HandoffService.layer.pipe(Layer.provideMerge(OrchestratorStateSources.layer)),
  // A thread stopped at its account's limit, its resume armed, resumes now on the next account
  // in the order with room (issue 881), instead of waiting for the reset.
  LimitResumeAccount.layer,
  // The lane store tells run records which lane a run worked for, and serves the lane tools
  // (issue 1156; off by default). One store, so one lock, for both.
  RunRecorder.layer.pipe(Layer.provideMerge(LaneStore.layer)),
  DelegatedResultReminder.layer,
  StopFinishedChildren.layer,
  // An idle delegated child with an open wait gets a one-line turn before its prompt cache expires.
  CacheKeepWarm.layer,
  // A person's steer parked for an earlier run joins the thread's next steerable turn (issue 1499).
  SteerIn.layer,
  // A delegated task past its `[run-budget: tokens=N]` is stopped, its parent told why (issue 860).
  TaskBudget.layer,
  // A queue that only the restart held, on a thread with nothing cut, starts once the server is ready.
  QueuedRunsAtReady.layer,
  // Host tools: the outside input marks of deleted threads move to their live children (issue 885).
  OutsideInputMarks.layer,
  // An open owner question whose thread is deleted is withdrawn (fork issue 808).
  OwnerQuestionThreadEnd.layer,
  // A message the threadRoles.assistant thread sent says the user's assistant sent it.
  AssistantSenderRole.layer,
  // With assistant.enabled on, T3 makes and keeps the assistant's thread; provided ThreadRoleTargets
  // so its pointer save passes `threadRolesSaveProblem`, and merged so the routes still read it.
  AssistantKeeper.layer.pipe(Layer.provideMerge(ThreadRoleTargets.layer)),
  FactsCommands.layer,
  // fork.fleetUsage: the fleet's usage round, shared by every reader for a minute (fork issue 1146).
  // Layers memoize by reference, so these are the links and client Settings and agents use.
  FleetUsage.layer.pipe(
    Layer.provide(PeerMcpClient.layer.pipe(Layer.provideMerge(PeerLinks.layer))),
  ),
  // fork.ownerRead / fork.ownerAct: each owner view's route layer registers its read and act here,
  // so /ws answers them with the same stores and locks (fork issue 2269).
  AgentMemory.layer.pipe(Layer.provideMerge(OwnerViews.layer)),
  // model-guard leaves the routes this marker names to this server (modelPolicyRoutesMarker.ts).
  ModelPolicyRoutesMarker.layer,
  // An orchestrator turn that names no effort: one notice in its thread (fork issue 876).
  OrchestratorEffortNotice.layer,
  // Which thread started a launched, created, forked or scheduled thread (fork issue 808).
  ThreadStarters.layer,
  // A removed Codex provider's sign-in folder is deleted, and old ones no provider owns (issue 2256).
  ForkCodexHome.removedProviderHomesLayer,
);

/**
 * For the runtime's own workers only (first in server.ts's `layerRuntimeCoreDependenciesBase`):
 * idle compaction skips a thread the handoff service owns, automatic settlement skips the kept
 * assistant thread, and a run into an idle thread from a pull request watch, idle compaction or a
 * delegated task's question takes an agent slot.
 */
export const handoffThreadsSkipIdleCompaction = Layer.merge(
  PullRequestWatchSlot.layer.pipe(
    Layer.provide(AssistantKeeper.skipAutoSettleLayer),
    Layer.provide(HandoffOwner.layer),
    Layer.provide(WorkerWakeSlots.layer),
  ),
  PullRequestHold.layer,
);

/**
 * Right below upstream's orchestration layer in server.ts, so every turn reads its adapter from it
 * (fork/mcpProfileTurnCheck.ts): off Claude it refuses a profile that leaves out an outside server
 * and fixes the turn's T3 tool groups. holdWork.boot.test.ts checks the reads go through it. The
 * provider switch plan built there reads the switch check (fork/mcpProfileSwitchCheck.ts) too.
 */
export const mcpProfileTurnCheck = Layer.mergeAll(
  // Nearest upstream's registry: a protected project's sessions, on its picked account only.
  McpProfileTurnCheck.layer.pipe(Layer.provide(ProtectedAccountCheck.layer)),
  McpProfileSwitchCheckLayer.layer,
  // The record learns which folder a project has, and a change of it stops this server.
  ProtectedGate.layerProjects,
  ProtectedGate.layerWatch,
);

/** The terminals' way to a shell, behind the gate of a protected project. */
export const gatedPty = ProtectedGate.gatedPty;

/** The server's way to start a program, with the gate of a protected project in front of git. */
export const gatedStarts = GatedStarts.layerServer;

const layerUpdateBarrier = UpdateBarrier.layer.pipe(
  Layer.provide(
    // The runtime's own sink: the wait for a busy run must see the events its turns commit.
    Layer.mergeAll(ProjectionStore.layer, EffectOutbox.layer, RuntimeLayer.layerEventSink),
  ),
);

/** In the routes, after upstream's follower of tasks in linked environments. */
export const layerRoutes = Layer.mergeAll(
  // /mcp reads the usage pacer and the slot gate only if they are there (the usage pacing gate,
  // agentSlots). Asking for them beside /mcp makes a server wired without one a type error
  // instead of a silent gate. The span shows every boot found both (holdWork.boot.test.ts): a
  // server.ts that lost this layer and layerRuntimeServices together still type-checks and boots.
  Layer.effectDiscard(
    Effect.gen(function* () {
      yield* UsagePacer.UsagePacer;
      yield* SlotGate.SlotGate;
      yield* HeldMessages.HeldMessages;
    }).pipe(Effect.withSpan("ForkLayers.mcpGatesPresent")),
  ),
  // Runs when nothing is busy and no updateCommand is set; shares ServerSelfUpdate in server.ts.
  ServerAutoUpdate.layer.pipe(
    Layer.provide(Layer.merge(layerUpdateBarrier, ProjectionStore.layer)),
  ),
  // GET /api/fork/activity: 404 unless activityProbe is on; local programs on this machine only.
  ActivityProbe.layer,
  // GET /api/fork/update-barrier and POST .../raise, .../lift, .../ended: the update pause barrier (issue 886);
  // local programs with the home's token only.
  UpdateBarrier.layerRoute.pipe(Layer.provide(layerUpdateBarrier)),
  // While the barrier is up, a Claude run's next tool call waits before it starts (issue 886 B4).
  UpdateBarrier.layerSafePoint,
  // GET /api/fork/machine-drain and POST .../start, .../end: drain this machine (issue 884 S3);
  // local programs with the home's token only.
  MachineDrain.layerRoute.pipe(
    Layer.provide(MachineDrain.layer),
    Layer.provide(ProjectionStore.layer),
  ),
  // POST /api/fork/machine-room: a linked machine's slot filler makes room here (issue 2855); its token only.
  MachineRoom.layer.pipe(Layer.provide(ProjectionStore.layer)),
  // POST /api/fork/free-time in the T3 of Free time, and Work's keeper of it: only with a protected project.
  FreeTimeSide.layer,
  // GET /api/fork/features: what this version does for a linked machine; its token only.
  ForkFeatures.layer,
  // GET /api/fork/playtest/state and POST /api/fork/playtest/end: the thread's playtest chip and
  // its End button (playtest F5); a signed-in session only.
  PlaytestRoutes.layer,
  // GET /api/fork/handoff/state and POST /api/fork/handoff/now: the thread menu's "Hand off now"
  // and the "handoff waiting on" chip; a signed-in session only.
  HandoffRoutes.layer,
  // Linked threads a parent here launched but whose task the last stop lost: one reminder each.
  DelegatedOrphanScan.layer,
  // GET /api/fork/task-prompts: a task's open prompts here, for its parent's machine; its token only.
  RemoteTaskPrompts.layer,
  // A parent here whose task on a linked machine waits there on a prompt: woken once per prompt.
  RemoteTaskPromptWakes.layer,
  // A parent here whose task's linked machine has not answered for 10 minutes: told once, and once
  // when it answers again (placement P10).
  RemoteTaskMachineLost.layer,
  // A session that ended with the agent's own background work open: its thread and the thread that
  // waits for it are each told once what was lost (issue 2824).
  LostBackgroundRuns.layer,
  // POST/GET /api/fork/delegate: the slot filler starts and counts a thread's children; a session token only.
  // Also GET /api/fork/guard-approvals and POST .../decide (issue 1824): a person approves a command
  // an agent guard refused, and the thread is woken through the filler's notify.
  FillerDelegate.layer,
  // A parent here whose task's thread here waits on an approval, secret or pairing card.
  LocalTaskPromptWakes.layer,
  // GET /api/fork/prompt-mirror: what a parent's open tasks wait on, here and on linked machines,
  // and the open prompts of every thread whose reading thread it is (the prompt index, issue 808).
  PromptMirror.layer.pipe(Layer.provide([PromptIndex.layer, SpentAccountHold.layer])),
  // GET /api/fork/prompt-index (the "Waiting on you" rows; a session) and
  // /api/fork/prompt-index-peer (a linked machine's index; its token only). One reader with the mirror.
  PromptIndex.layerRoutes.pipe(Layer.provide(PromptIndex.layer)),
  // The starter records of deleted threads: swept a minute after start, then daily (issue 808).
  ThreadStarters.sweepLayer,
  // GET /api/fork/needs-you-steps and POST .../done: steps only a person at this machine can take,
  // for the Waiting on you page; a signed-in session only.
  NeedsYouRoutes.layer,
  // Since when things wait here and the daily check's flags, for that page (issue 3290).
  WaitingFacts.layer,
  // GET /api/fork/role-questions and POST .../answer, .../dismiss: the answer card of a role
  // thread's kept questions (issue 808); a signed-in session only.
  RoleQuestionRoutes.layer.pipe(Layer.provide(OwnerQuestionStore.layer)),
  // A pull request a delegated child links is watched for its parent (childPullRequestWatch; off).
  ChildPullRequestWatch.layer,
  // Armed pull requests that cannot merge by themselves: their thread woken once per head and reason.
  ArmedSweep.layer,
  // The supervisor in dry run (issue 1627): judges the wait graph every minute and writes what it
  // would send for wait_list; sends nothing. With server.waitFor.
  Supervisor.layer,
  // POST /api/fork/pr-steps: each open pull request's next step, for the slot filler; a session token only.
  PrSteps.layer,
);

/**
 * Upstream's start of the follower of delegated tasks in linked environments, except that a held
 * server (`serve --hold-work`) neither follows nor stops them. What it owes them stays owed for
 * the next start without the flag.
 */
export const startRemoteDelegation = Effect.gen(function* () {
  const remote = yield* RemoteDelegation.RemoteDelegation;
  if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) {
    return yield* Effect.logInfo("Remote delegated task follower held (--hold-work)");
  }
  yield* remote.start();
});

/** Leave pending and departing thread moves for the next boot without `--hold-work`. */
export const startThreadHandoff = Effect.fnUntraced(function* (
  handoff: ThreadHandoff.ThreadHandoff["Service"],
) {
  if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) {
    return yield* Effect.logInfo("Thread handoff worker held (--hold-work)");
  }
  yield* handoff.start_();
});

/**
 * One gate for the whole server: automatic updates hold new work until the restart. Made where
 * server.ts makes its activation, before any layer is built; a held boot says so in the log.
 * Untraced, as it was inline: no span of its own.
 */
export const makeWorkAdmissionLayer = Effect.fnUntraced(function* (
  config: Pick<ServerConfig.ServerConfig["Service"], "baseDir" | "holdWork">,
) {
  const layer = Layer.succeed(
    WorkAdmission.WorkAdmission,
    yield* WorkAdmission.makeWorkAdmissionGate({
      marker: yield* WorkAdmission.makeFileUpdateHoldStore(config.baseDir),
      drainStore: yield* WorkAdmission.makeFileDrainStore(config.baseDir),
      heldFromBoot: config.holdWork === true,
    }),
  );
  if (config.holdWork === true) {
    yield* Effect.logWarning(WorkAdmission.HOLD_WORK_BOOT_MESSAGE);
  }
  return layer;
});
