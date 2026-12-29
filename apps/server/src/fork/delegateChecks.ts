/**
 * Fork: every fork check on the delegation paths, behind three seats, so the upstream
 * `OrchestratorMcpService.ts` keeps only the seat calls (`delegateChecks.test.ts` counts them).
 * A retry of an accepted request passes every seat untouched: it starts no new work.
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ProviderOptionSelection } from "@t3tools/contracts/model";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import {
  type OrchestrationV2Subagent,
  type OrchestrationV2ThreadProjection,
} from "@t3tools/contracts/orchestrationV2";
import {
  type OrchestratorMcpDelegateTaskInput,
  type OrchestratorMcpDelegateTaskResult,
  OrchestratorMcpFailure,
  type OrchestratorMcpCreateThreadRequest,
  type OrchestratorMcpTarget,
} from "@t3tools/contracts/orchestratorMcp";
import { type RuntimeMode } from "@t3tools/contracts/providerPolicy";
import {
  isProviderWorkspaceSnapshotCurrent,
  isProviderWorkspaceSnapshotPending,
  PROVIDER_WORKSPACE_SNAPSHOT_TTL_MS,
  type ServerProvider,
} from "@t3tools/contracts/server";
import { type ServerSettings as ServerSettingsValue } from "@t3tools/contracts/settings";
import { kindOfRole } from "@t3tools/shared/slotObserve";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import type * as Scope from "effect/Scope";

import { resolveRuntimeMode } from "../mcp/delegatedTaskModes.ts";
import * as ThreadLaunchService from "../orchestration-v2/ThreadLaunchService.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as AccountOrder from "../usage/accountOrder.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import * as UsagePacingGate from "../usage/UsagePacingGate.ts";
import * as AgentSlotRoutes from "./agentSlotRoutes.ts";
import { makeAssistantThreadMarks } from "./assistantThreadMarks.ts";
import { makeThreadMcpProfilesById } from "./claudeMcpProfile.ts";
import * as DelegateMcpProfile from "./delegateMcpProfile.ts";
import { FillerStart } from "./fillerParentRun.ts";
import * as LaunchMcpProfile from "./launchMcpProfile.ts";
import { refuseWhileDrained } from "./machineDrain.ts";
import { markAsked } from "./outsideInputMarks.ts";
import * as ModelPolicyCheck from "./modelPolicyCheck.ts";
import * as PlacedWorktree from "./placedWorktree.ts";
import * as PlacementAdvice from "./placementAdvice.ts";
import * as PacingExemption from "./pacingExemption.ts";
import { readPlacementForThisOs } from "./placementRead.ts";
import * as RemoteTaskPrompts from "./remoteTaskPrompts.ts";
import * as SteerIn from "./steerIn.ts";

/** A checked delegation target (the same shape as the service's resolved target). */
export interface DelegateTarget {
  readonly modelSelection: ModelSelection;
  readonly supportedRuntimeModes: ReadonlyArray<RuntimeMode> | undefined;
  /** The slot gate's capacity kind, from the task's `role` (`kindOfRole`); absent: a writer. */
  readonly agentKind?: string;
}

type Parent = Pick<OrchestrationV2ThreadProjection, "thread">;

/** What the checks need from the service that hosts them. */
export interface DelegateChecksHost {
  /** The service's own target resolution, used to check a target the pacer may move to. */
  readonly resolveTarget: (input: {
    readonly parent: Parent;
    readonly target: OrchestratorMcpTarget | undefined;
    readonly providers: ReadonlyArray<ServerProvider>;
  }) => Effect.Effect<DelegateTarget, OrchestratorMcpFailure>;
  /**
   * The service's folder scan for one instance (the project's own provider config), returning the
   * registry after it. The target lookup scans only the requested instance.
   */
  readonly scanWorkspace: (
    instanceId: ServerProvider["instanceId"],
    cwd: string,
  ) => Effect.Effect<ReadonlyArray<ServerProvider>>;
}

export interface BeforeWorkspaceInput {
  /** A retry of a delegation that was accepted: it starts no work, so nothing is checked. */
  readonly isRetry: boolean;
  readonly parent: Parent;
  /** The task's target, with its `role` (the slot gate's kind; the caller may lie about it). */
  readonly requested:
    | (OrchestratorMcpTarget & { readonly role?: OrchestratorMcpDelegateTaskInput["role"] })
    | undefined;
  readonly runtimeMode: OrchestratorMcpDelegateTaskInput["runtimeMode"];
  /** The task's isolation: placement advice is only for a worktree child (a shared one stays). */
  readonly isolation?: OrchestratorMcpDelegateTaskInput["isolation"] | undefined;
  /**
   * The parent's folder, as the target lookup reads it, or none. The checks read the providers
   * themselves, after the lookup, with the models the folder's own provider config adds.
   */
  readonly cwd: string | undefined;
  readonly target: DelegateTarget;
}

export interface BeforeWorkspaceResult {
  readonly target: DelegateTarget;
  /** Text for the reply when a check changed or would change the task. */
  readonly note?: string;
}

export interface AfterWorkspaceInput {
  readonly isRetry: boolean;
  readonly callerThreadId: ThreadId;
  readonly target: DelegateTarget;
  /**
   * The call's command id and input: a narrower MCP profile it names for the sub-agent
   * (`narrowMcpProfile`) is checked and recorded here (`delegateMcpProfile.ts`). Absent: no pick.
   */
  readonly request?: DelegateMcpProfile.DelegateMcpProfileInput["request"];
}

/** What `afterWorkspace` holds for the call (an agent slot), until `release` or the scope ends. */
export interface DelegateHold {
  /** The dispatch named the child thread; it keeps counting until its run shows. */
  readonly started: (childThreadId: ThreadId) => Effect.Effect<void>;
  /** The dispatch is done. Safe to run more than once; the call's scope runs it on every exit. */
  readonly release: Effect.Effect<void>;
}

export interface BeforeCreateThreadInput {
  readonly isRetry: boolean;
  /**
   * The thread to be created: its place in the call's batch. A thread with a prompt starts a run
   * and takes an agent slot; the first one checks the whole batch fits. The caller is the parent.
   */
  readonly child: {
    readonly threadId: ThreadId;
    readonly index: number;
    readonly batch: ReadonlyArray<OrchestratorMcpCreateThreadRequest>;
  };
  readonly parent: Parent;
  /** The target the caller asked for, before the parent's options were laid under it. */
  readonly requested: OrchestratorMcpTarget | undefined;
  /**
   * The resolved target. A retry of an accepted creation has none: upstream resolves no target
   * for it and the thread keeps the model its first try saved.
   */
  readonly target: DelegateTarget | undefined;
}

/** A creation that resolved its target: every one that is not a retry. */
type FreshCreateThreadInput = BeforeCreateThreadInput & { readonly target: DelegateTarget };

/** The target the thread is created on: a later check (model policy, placement) may change it. */
export interface BeforeCreateThreadResult {
  readonly target: DelegateTarget | undefined;
}

export interface DelegateChecks {
  /** `delegate_task`, before the child workspace is planned. May move the task and add a note. */
  readonly beforeWorkspace: (
    input: BeforeWorkspaceInput,
  ) => Effect.Effect<BeforeWorkspaceResult, OrchestratorMcpFailure>;
  /**
   * `delegate_task`, on the final target, last before the dispatch. Its hold lasts until the
   * dispatch and the child's run preparation end, or the call's scope closes.
   */
  readonly afterWorkspace: (
    input: AfterWorkspaceInput,
  ) => Effect.Effect<DelegateHold, OrchestratorMcpFailure, Scope.Scope>;
  /**
   * `create_threads`, per thread before its dispatch: the MCP profile check, the request's own
   * outside input mark (`outsideInputMarks.ts`), the account order
   * (`usage/accountOrder.ts`) for a thread with no named instance, the model policy, and last the
   * agent slot on the final target, refused `slots_full` (`agentSlotRoutes.ts`).
   */
  readonly beforeCreateThread: (
    input: BeforeCreateThreadInput,
  ) => Effect.Effect<BeforeCreateThreadResult, OrchestratorMcpFailure>;
  /**
   * A remote `delegate_task`'s target, before it is sent: {@link remoteTarget} under the policy,
   * then the model policy's check of the pick (`modelPolicyCheck.ts`; a refusal sends nothing).
   */
  readonly remoteTarget: <Target extends OrchestratorMcpTarget>(
    target: Target,
  ) => Effect.Effect<Target, OrchestratorMcpFailure>;
  /**
   * A remote `delegate_task` with `isolation: "worktree"` while placement is on: the parent's
   * pushed commit pinned for the launch there, or `parent_not_pushed` (`placedWorktree.ts`). A
   * retry (the same clientRequestId) gets the first call's pin, unchecked. Spread over the call's
   * input; nothing otherwise.
   */
  readonly remoteWorktree: (
    scope: { readonly thread: { readonly threadId: ThreadId }; readonly requestNamespace: string },
    input: Pick<OrchestratorMcpDelegateTaskInput, "isolation" | "clientRequestId">,
  ) => Effect.Effect<PlacedWorktree.RemoteWorktreeSpread, OrchestratorMcpFailure>;
  /**
   * A remote task's status: what its thread on the linked machine waits on, read from that
   * machine (fork/remoteTaskPrompts.ts). Spread over upstream's fixed `false`/`null`. After a
   * wait a person's steer ended it also says why, ahead of its own `next` (fork/steerIn.ts):
   * upstream returns a remote task's read before the `steerNote` seat.
   */
  readonly remotePrompts: (
    task: OrchestrationV2Subagent,
    status: OrchestratorMcpDelegateTaskResult["status"],
  ) => Effect.Effect<Partial<RemoteTaskPrompts.StatusReport>>;
  /**
   * `delegate_task`'s blocking wait (upstream's `waitForTask`): ends as a timeout does once a
   * person's steer arrives for the waiting thread, which reads it only after the call returns
   * (fork/steerIn.ts).
   */
  readonly steerEndsWait: <A, E, R>(
    scope: { readonly thread: { readonly threadId: ThreadId } },
    taskId: string,
    wait: Effect.Effect<Option.Option<A>, E, R>,
  ) => Effect.Effect<Option.Option<A>, E, R>;
  /** The read after a wait {@link steerEndsWait} ended says so in its `next`. */
  readonly steerNote: <A extends { readonly next?: string | undefined }>(
    scope: { readonly thread: { readonly threadId: ThreadId } },
    taskId: string,
    read: A,
  ) => Effect.Effect<A>;
}

/**
 * Upstream's `endsTaskWait` seat: a pending secret request of a task on a linked machine
 * ends a blocking wait, as a question or approval does. Pure: it reads only the result.
 */
export const promptEndsWait = (
  result: Pick<OrchestratorMcpDelegateTaskResult, "pendingSecretRequests">,
): boolean => (result.pendingSecretRequests?.length ?? 0) > 0;

/** A later thread of a `create_threads` call, as the account order decided it before the slot check. */
interface PlannedThread {
  /** {@link selectionKey} of the target the decision started from. */
  readonly from: string;
  readonly target: DelegateTarget;
  readonly note?: string | undefined;
}

/** A target's model selection as one comparable value (instance, model and options). */
const selectionKey = (target: DelegateTarget) => JSON.stringify(target.modelSelection);

const failure = (code: OrchestratorMcpFailure["code"], message: string) =>
  new OrchestratorMcpFailure({ code, message });

const advertisedModel = (provider: ServerProvider, model: string) =>
  provider.models.find((candidate) => candidate.slug === model) ??
  provider.models.find((candidate) =>
    candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()),
  );

/**
 * The models a folder's own provider config adds, as the target lookup reads them: the same merge
 * as `withWorkspaceModels` in `mcp/OrchestratorMcpService.ts`, which this module cannot import (that
 * file imports this one). `delegateChecks.test.ts` checks that both give the same lists.
 */
export const withFolderModels = (
  providers: ReadonlyArray<ServerProvider>,
  cwd: string | undefined,
): ReadonlyArray<ServerProvider> =>
  cwd === undefined
    ? providers
    : providers.map((provider) => {
        const models = provider.workspaceSnapshots?.find(
          (snapshot) => snapshot.cwd === cwd,
        )?.models;
        return models === undefined ? provider : { ...provider, models };
      });

/**
 * How an instance's last scan of a folder stands. `models`: its model list is an answer (a current
 * snapshot whose models are not pending; only its slash commands may be). Without that, a missing
 * model may only mean the scan failed. `settled`: current and nothing pending, so the registry
 * does not scan it again before it expires (it rescans a pending snapshot on every call).
 */
const folderScan = (
  providers: ReadonlyArray<ServerProvider>,
  instanceId: ServerProvider["instanceId"],
  cwd: string,
  nowMs: number,
) => {
  const snapshot = providers
    .find((provider) => provider.instanceId === instanceId)
    ?.workspaceSnapshots?.find((entry) => entry.cwd === cwd);
  const current = snapshot !== undefined && isProviderWorkspaceSnapshotCurrent(snapshot, nowMs);
  return {
    models: current && snapshot.modelsPending !== true,
    settled: current && !isProviderWorkspaceSnapshotPending(snapshot),
  };
};

/**
 * A folder scan that gave no settled answer is not run again for the same instance and folder for
 * this long (the registry would run its probe again on every call).
 */
const FAILED_SCAN_BACKOFF_MS = PROVIDER_WORKSPACE_SNAPSHOT_TTL_MS;

/**
 * A back-off still runs: its end is ahead, and no further than one back-off ahead. An end further
 * away means the wall clock went back; it then ends now, not after the jump as well.
 */
const backingOff = (retryAtMs: number | undefined, nowMs: number): retryAtMs is number =>
  retryAtMs !== undefined && retryAtMs > nowMs && retryAtMs - nowMs <= FAILED_SCAN_BACKOFF_MS;

/**
 * The option ids a call names: its own, and `ultracode` when it names the old effort `ultracode`,
 * which T3 reads as `xhigh` plus the ultracode option (`withLegacyUltracodeEffort`).
 */
const namedOptionIds = (requested: OrchestratorMcpTarget): ReadonlySet<string> => {
  const options = requested.options ?? [];
  const ids = new Set(options.map((option) => option.id));
  if (options.some((option) => option.id === "effort" && option.value === "ultracode")) {
    ids.add("ultracode");
  }
  return ids;
};

/**
 * The one rule for a child's options on every launch path, applied while a model policy is on: a
 * call that names its model keeps only the options it names, as a policy and the model guard check
 * only the call. A call that names no model keeps the parent's options, as upstream does.
 */
export const ownOptions = (
  options: ReadonlyArray<ProviderOptionSelection> | undefined,
  requested: OrchestratorMcpTarget | undefined,
): ReadonlyArray<ProviderOptionSelection> | undefined => {
  if (requested?.model === undefined || options === undefined) return options;
  const named = namedOptionIds(requested);
  return options.filter((option) => named.has(option.id));
};

/** A model policy is on (`advise` or `enforce`): {@link ownOptions} applies. */
const policyOn = (settings: { readonly modelPolicy: { readonly mode: string } }) =>
  settings.modelPolicy.mode !== "off";

/** `ownOptions` on a resolved target: the same object back when nothing is dropped. */
export const withOwnOptions = (
  target: DelegateTarget,
  requested: OrchestratorMcpTarget | undefined,
): DelegateTarget => {
  const options = ownOptions(target.modelSelection.options, requested);
  return options === undefined || options.length === target.modelSelection.options?.length
    ? target
    : { ...target, modelSelection: { ...target.modelSelection, options } };
};

/**
 * {@link ownOptions} for a remote `delegate_task`, whose `RemoteDelegation.ts` sends a call's own
 * options as given and lays the parent's under none: a call that names its model and no option
 * sends `[]`. Its retry sends the same. The checks' `remoteTarget` applies it under a policy.
 */
export const remoteTarget = <Target extends OrchestratorMcpTarget>(target: Target): Target =>
  target.model === undefined || target.options !== undefined ? target : { ...target, options: [] };

/** The pacer's lowered effort is outside the policy: the task runs at the effort it checked. */
const KEEP_CHECKED = Symbol("keep the checked effort");

const NO_HOLD: DelegateHold = { started: () => Effect.void, release: Effect.void };

/**
 * Builds the checks inside the hosting service. The usage pacer and the slot gate are read if the
 * server runs them; they are optional so no test of the host has to provide them (server.ts
 * refuses to compile without them).
 */
/** Moved to `usage/accountOrder.ts` (the handoff and launches read it too); kept here for its callers. */
export const orderThatApplies = AccountOrder.orderThatApplies;

export const make = Effect.fnUntraced(function* (host: DelegateChecksHost) {
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const threadManagement = yield* ThreadManagementService.ThreadManagementService;
  const providerRegistry = yield* ProviderRegistry.ProviderRegistry;
  const usagePacer = yield* Effect.serviceOption(UsagePacer.UsagePacer);
  const slotGate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const launchMcpProfile = yield* LaunchMcpProfile.makeLaunchMcpProfileCheck;
  const delegateMcpProfile = yield* DelegateMcpProfile.makeDelegateMcpProfile();
  const checkPick = yield* ModelPolicyCheck.makePickCheck;
  const remoteStatus = yield* RemoteTaskPrompts.makeStatusReport();
  const placementAdvice = yield* PlacementAdvice.make();
  /** Issue labels for `usagePacingExempt.issueLabels`, cached (`pacingExemption.ts`). */
  const labelsIn = yield* PacingExemption.makeLabelReader();
  const remoteWorktree = yield* PlacedWorktree.makeRemoteWorktree();
  const steerCuts = SteerIn.makeTaskWaitCuts(threadManagement);
  const profileById = yield* makeThreadMcpProfilesById;
  const assistantMarks = yield* makeAssistantThreadMarks;
  const threadLaunch = yield* ThreadLaunchService.ThreadLaunchService;

  /**
   * A worktree child of a project folder with no Git repository is refused before any child
   * exists; upstream finds out only when the launch fails. `checkWorktreeBase` is
   * upstream's own check: it passes Scratch and a plain folder that tracks repositories.
   */
  const refuseNonGitWorktree = Effect.fn("DelegateChecks.refuseNonGitWorktree")(function* (
    input: BeforeWorkspaceInput,
  ) {
    const projectId = input.parent.thread.projectId;
    if (input.isolation !== "worktree" || !(yield* threadLaunch.isNonGitProject(projectId))) return;
    const notRepository = yield* threadLaunch
      .checkWorktreeBase({ projectId, workspaceStrategy: { type: "worktree", baseRef: "HEAD" } })
      .pipe(
        Effect.as(false),
        Effect.catchTags({ ThreadLaunchNotRepositoryError: () => Effect.succeed(true) }),
        // Any other answer is upstream's to give, from the launch itself.
        Effect.orElseSucceed(() => false),
      );
    if (notRepository) {
      return yield* failure(
        "invalid_request",
        `This project folder is not a Git repository, so isolation "worktree" cannot create a worktree. Use isolation "shared", or delegate from a project that has a Git repository.`,
      );
    }
  });
  /**
   * A sub-agent of the assistant or of a thread it started is marked as the assistant's on itself
   * (`assistantThreadMarks.ts`), so it keeps the owner's rule when its parent is deleted or the
   * role moves. Its id is known only once it is made: until the mark is written, and if it cannot
   * be, the rule reaches it through its parent, so a failure is logged and the task goes on.
   */
  const markDelegated = (callerThreadId: ThreadId, childThreadId: ThreadId) =>
    profileById(callerThreadId).pipe(
      Effect.flatMap((own) =>
        own.assistantLineage ? assistantMarks.mark(childThreadId) : Effect.void,
      ),
      Effect.catch((error) =>
        Effect.logWarning(
          "MCP profiles: a sub-agent of the assistant's could not be recorded as its own; it gets the owner's rule through its parent while that parent is there",
          { childThreadId, cause: typeof error === "string" ? error : error.reason },
        ),
      ),
    );
  /**
   * The model policy's check of the agent's pick on a resolved target (`modelPolicyCheck.ts`): a
   * call that names no model inherits one, which reads as no model.
   */
  const policyCheck = (
    route: ModelPolicyCheck.PolicyRoute,
    target: DelegateTarget,
    requested: OrchestratorMcpTarget | undefined,
    options?: ModelPolicyCheck.PickCheckOptions,
  ) =>
    checkPick(
      route,
      Effect.map(providerRegistry.getProviders, (providers) =>
        ModelPolicyCheck.pickOfSelection(
          providers,
          target.modelSelection,
          requested?.model !== undefined,
        ),
      ),
      options,
    );
  /**
   * Folder scans for a switch target that gave no settled answer: instance and folder -> the time a
   * scan may run again. Memory only: a restart costs one more scan. Entries that no longer back off
   * (expired, or set before the clock went back) are dropped on each write.
   */
  const failedScans = yield* Ref.make<ReadonlyMap<string, number>>(new Map());
  /**
   * Whether {@link ownOptions} applies: a model policy is on. A settings read that fails counts as
   * on, as a policy that cannot be read is enforced (`modelPolicy.ts`), and a child that starts on
   * its model's defaults is the safe side.
   */
  const ownOptionsOn = serverSettings.getSettings.pipe(
    Effect.map(policyOn),
    Effect.orElseSucceed(() => true),
  );
  /** {@link withOwnOptions} while the policy is on; settings are read only when it could drop one. */
  const ownTarget = (target: DelegateTarget, requested: OrchestratorMcpTarget | undefined) =>
    withOwnOptions(target, requested) === target
      ? Effect.succeed(target)
      : Effect.map(ownOptionsOn, (on) => (on ? withOwnOptions(target, requested) : target));
  /** {@link ownTarget} on settings already read (a failed read counts as a policy that is on). */
  const ownTargetOn = (
    target: DelegateTarget,
    requested: OrchestratorMcpTarget | undefined,
    settings: Option.Option<ServerSettingsValue>,
  ) =>
    Option.match(settings, { onNone: () => true, onSome: policyOn })
      ? withOwnOptions(target, requested)
      : target;

  /**
   * The same model, options and runtime mode as `input.target` on another instance this project may
   * use, or why not. `mayScan`: a model the instance does not list may be looked for with a folder
   * scan (`advise` runs none). Shared by the account order and the pacing gate.
   */
  const targetOnFor = (
    input: BeforeWorkspaceInput,
    settings: ServerSettingsValue,
    providers: ReadonlyArray<ServerProvider>,
    nowMs: number,
    mayScan: boolean,
  ) => {
    const { model, options } = input.target.modelSelection;
    const parentMode = input.parent.thread.runtimeMode;
    const modeOn = (target: DelegateTarget) =>
      resolveRuntimeMode(parentMode, input.runtimeMode, target).pipe(Effect.option);
    const sameTaskOn = (
      candidate: ServerProvider["instanceId"],
      list: ReadonlyArray<ServerProvider>,
    ) =>
      host
        .resolveTarget({
          parent: input.parent,
          target: {
            providerInstanceId: candidate,
            model,
            ...(options === undefined ? {} : { options }),
          },
          providers: withFolderModels(list, input.cwd),
        })
        .pipe(Effect.result);
    return Effect.fnUntraced(function* (
      candidate: ServerProvider["instanceId"],
    ): Effect.fn.Return<UsagePacingGate.TargetOn<DelegateTarget>, AccountOrder.SettingsUnreadable> {
      const enabled = yield* AccountOrder.projectAllows(
        threadManagement.isProviderInstanceEnabledForProject({
          projectId: input.parent.thread.projectId,
          instanceId: candidate,
        }),
      );
      if (!enabled) return { cannot: "this project turned it off" };
      let resolved = yield* sameTaskOn(candidate, providers);
      const missing = (result: typeof resolved) =>
        result._tag === "Failure" && result.failure.code === "model_unavailable";
      // The lookup scanned the folder for the requested instance only, and a fresh scan of one
      // instance drops the others' snapshots of it: scan it for this one too, then look again.
      // Only a missing model is worth a scan; any other refusal stands as it is.
      if (input.cwd !== undefined && missing(resolved)) {
        const cwd = input.cwd;
        const notListed = { cannot: `it does not list ${model} for this folder` };
        // A current model list is an answer, whoever published it (another path may have, during
        // a back-off): the reply gives it, not "no result".
        const before = folderScan(providers, candidate, cwd, nowMs);
        const key = `${candidate}\u0000${cwd}`;
        const noAnswer = (retryAtMs: number) => ({
          cannot: `it does not list ${model} and its scan of this folder gave no result (scanned again after ${DateTime.formatIso(DateTime.makeUnsafe(retryAtMs))})`,
        });
        const retryAtMs = (yield* Ref.get(failedScans)).get(key);
        // `enforce` scans unless a back-off holds, and the registry runs a probe for any snapshot
        // that is not settled (slash commands still loading too). So the advice answers from the
        // list only where `enforce` would: during a back-off, or from a settled list.
        if (before.models && (backingOff(retryAtMs, nowMs) || (!mayScan && before.settled))) {
          return notListed;
        }
        // A back-off that `enforce` recorded holds in `advise` too: `enforce` would not scan now,
        // so the advice must not say it would.
        if (backingOff(retryAtMs, nowMs)) return noAnswer(retryAtMs);
        if (!mayScan) {
          return {
            cannot: before.models
              ? `it does not list ${model} for this folder in a scan that is still loading its slash commands (advice only, so it was not scanned again)`
              : `it does not list ${model} and has no current scan of this folder (advice only, so none was run)`,
            wouldScan: true,
          };
        }
        const scanned = yield* host.scanWorkspace(candidate, cwd);
        resolved = yield* sameTaskOn(candidate, scanned);
        // A failed scan leaves the list as it was, and a pending one is scanned again on every
        // call: do not scan again on every call. Say "no result" only without a model list.
        const after = folderScan(scanned, candidate, cwd, nowMs);
        const backOff = missing(resolved) && !after.settled;
        const nextRetryMs = nowMs + FAILED_SCAN_BACKOFF_MS;
        yield* Ref.update(failedScans, (current) => {
          const next = new Map([...current].filter(([, until]) => backingOff(until, nowMs)));
          if (backOff) next.set(key, nextRetryMs);
          else next.delete(key);
          return next;
        });
        if (missing(resolved) && !after.models) return noAnswer(nextRetryMs);
      }
      if (resolved._tag === "Failure") {
        return {
          cannot:
            resolved.failure.code === "model_unavailable"
              ? `it does not list ${model}${input.cwd === undefined ? "" : " for this folder"}`
              : `the task cannot run there (${resolved.failure.code})`,
        };
      }
      const modes = yield* Effect.all([modeOn(input.target), modeOn(resolved.success)]);
      return Option.isSome(modes[1]) && Option.getOrNull(modes[0]) === modes[1].value
        ? {
            target: policyOn(settings)
              ? withOwnOptions(resolved.success, input.requested)
              : resolved.success,
          }
        : { cannot: "it would run the task in another runtime mode" };
    });
  };

  /**
   * The account order (`accountOrder`, empty by default): a task with no named instance, on a spent
   * account, moves to the first account in the order with room that can run it. Unknown usage takes
   * no work; with no room anywhere, or settings a candidate's check cannot read, the task stays
   * (holding is the pacing gate's call). A project's own order replaces the server's.
   */
  const orderTarget = Effect.fn("DelegateChecks.orderTarget")(function* (
    input: BeforeWorkspaceInput,
    settings: ServerSettingsValue,
  ) {
    const unchanged: BeforeWorkspaceResult = { target: input.target };
    const accountOrder = orderThatApplies(settings, input.parent.thread.projectId) ?? [];
    if (accountOrder.length === 0 || input.requested?.providerInstanceId !== undefined) {
      return unchanged;
    }
    const providers = withFolderModels(yield* providerRegistry.getProviders, input.cwd);
    const nowMs = yield* Clock.currentTimeMillis;
    const moved = yield* AccountOrder.moveByOrder({
      order: accountOrder,
      from: input.target.modelSelection.instanceId,
      providers,
      paceOf: (id) =>
        Option.match(usagePacer, {
          onNone: () => Effect.undefined,
          onSome: (pacer) => pacer.paceOf(id).pipe(Effect.orElseSucceed(() => undefined)),
        }),
      targetOn: targetOnFor(input, settings, providers, nowMs, true),
      work: "this task",
    }).pipe(Effect.catchTags({ SettingsUnreadable: () => Effect.undefined }));
    return moved === undefined
      ? unchanged
      : { target: moved.target ?? input.target, note: moved.note };
  });

  /**
   * The usage pacing gate (`usagePacingGate` setting, off by default). A setting (also one a
   * candidate's project check reads) or a pace that cannot be read lets the task through as asked. The pacer moves a task only to a target with
   * the same runtime mode, so the mode the caller checked on the requested target still holds, and
   * only within the account order that applies to the task, when one is set.
   */
  const gateTarget = Effect.fn("DelegateChecks.gateTarget")(function* (
    input: BeforeWorkspaceInput,
    settings: ServerSettingsValue,
  ): Effect.fn.Return<BeforeWorkspaceResult, OrchestratorMcpFailure> {
    const { instanceId, model, options } = input.target.modelSelection;
    const nowMs = yield* Clock.currentTimeMillis;
    // `advise` only says what `enforce` would do, so it runs no folder scan (a scan publishes a
    // snapshot and takes the driver's probe time). A named instance still scans in `enforce`: the
    // answer decides between holding the task and lowering its effort.
    const mayScan = settings.usagePacingGate === "enforce";
    // Read after the target lookup, so any refresh or folder scan it ran is in the list.
    const providers = withFolderModels(yield* providerRegistry.getProviders, input.cwd);
    const provider = providers.find((candidate) => candidate.instanceId === instanceId);
    // What server code started this for (a lens, a queue item's issue); none for an agent's call.
    const tie = yield* PacingExemption.CurrentPacingTie;
    const outcome = yield* UsagePacingGate.decide({
      mode: settings.usagePacingGate,
      lowerEffort: settings.usagePacingLowerEffort,
      nowMs,
      instanceId,
      pinned: input.requested?.providerInstanceId !== undefined,
      providers,
      order: orderThatApplies(settings, input.parent.thread.projectId),
      descriptors:
        provider === undefined
          ? undefined
          : advertisedModel(provider, model)?.capabilities?.optionDescriptors,
      options,
      paceOf: (id) =>
        Option.match(usagePacer, {
          onNone: () => Effect.undefined,
          onSome: (pacer) => pacer.paceOf(id).pipe(Effect.orElseSucceed(() => undefined)),
        }),
      targetOn: targetOnFor(input, settings, providers, nowMs, mayScan),
      exemption: PacingExemption.exemptionOf(
        settings.usagePacingExempt,
        tie,
        labelsIn(input.parent.thread.projectId),
      ),
    }).pipe(Effect.catchTags({ SettingsUnreadable: () => Effect.undefined }));
    if (outcome === undefined) return { target: input.target };
    switch (outcome.action) {
      case "hold":
        return yield* failure("usage_pacing_hold", outcome.message);
      case "switch":
        return { target: outcome.target, note: outcome.note };
      case "lowerEffort":
        return {
          target: {
            ...input.target,
            modelSelection: {
              ...input.target.modelSelection,
              options: [
                ...(options ?? []).filter((option) => option.id !== outcome.step.optionId),
                { id: outcome.step.optionId, value: outcome.step.to },
              ],
            },
          },
          note: outcome.note,
        };
      case "pass":
        return {
          target: input.target,
          ...(outcome.note === undefined ? {} : { note: outcome.note }),
        };
    }
  });

  /**
   * `create_threads`: the account order of {@link orderTarget} for one new thread, on the thread's
   * own runtime mode. The reply has no place for a note, so a move or a stay goes to the log. The
   * call gives no folder: a model only the folder's own provider config adds is not looked for,
   * so such a thread stays where it is. A settings read that fails moves nothing.
   */
  const orderOneThread = (
    input: Pick<BeforeCreateThreadInput, "parent" | "requested">,
    request: OrchestratorMcpCreateThreadRequest | undefined,
    target: DelegateTarget,
    settings: ServerSettingsValue,
  ) =>
    orderTarget(
      {
        isRetry: false,
        parent: input.parent,
        requested: input.requested,
        runtimeMode: request?.runtimeMode,
        cwd: undefined,
        target,
      },
      settings,
    );

  /**
   * The order's decision for each later thread with a prompt of a `create_threads` call, made once
   * by the call's first new thread, before its slot check: the check counts each one on the account
   * it is moved to, and each one then starts there (when it resolves to the same target as here).
   * Keyed by the call's batch, so a call that runs again decides again; memory only.
   */
  const batchPlans = new WeakMap<
    ReadonlyArray<OrchestratorMcpCreateThreadRequest>,
    ReadonlyMap<number, PlannedThread>
  >();
  const planBatch = Effect.fn("DelegateChecks.planBatch")(function* (
    input: FreshCreateThreadInput,
    settings: Option.Option<ServerSettingsValue>,
  ) {
    const known = batchPlans.get(input.child.batch);
    if (known !== undefined) return known;
    const plan = new Map<number, PlannedThread>();
    // Nothing moves without an order (or with settings that cannot be read): the check counts
    // each thread where it asks to run, as before.
    if (
      Option.isNone(settings) ||
      (orderThatApplies(settings.value, input.parent.thread.projectId) ?? []).length === 0
    ) {
      return plan;
    }
    const later = input.child.batch.flatMap((request, index) =>
      index > input.child.index &&
      request.prompt !== undefined &&
      request.target?.providerInstanceId === undefined
        ? [{ request, index }]
        : [],
    );
    if (later.length > 0) {
      const providers = yield* providerRegistry.getProviders;
      for (const { request, index } of later) {
        // A target that does not resolve here fails at its own turn; it is counted as it asks.
        const resolved = yield* host
          .resolveTarget({ parent: input.parent, target: request.target, providers })
          .pipe(Effect.option);
        if (Option.isNone(resolved)) continue;
        const from = ownTargetOn(resolved.value, request.target, settings);
        const ordered = yield* orderOneThread(
          { parent: input.parent, requested: request.target },
          request,
          from,
          settings.value,
        );
        plan.set(index, { from: selectionKey(from), ...ordered });
      }
    }
    batchPlans.set(input.child.batch, plan);
    return plan;
  });

  const orderCreateThread = Effect.fn("DelegateChecks.orderCreateThread")(function* (
    input: FreshCreateThreadInput,
    target: DelegateTarget,
    settings: Option.Option<ServerSettingsValue>,
    plan: ReadonlyMap<number, PlannedThread>,
  ) {
    if (Option.isNone(settings)) return target;
    const planned = plan.get(input.child.index);
    const ordered =
      planned !== undefined && planned.from === selectionKey(target)
        ? planned
        : yield* orderOneThread(
            input,
            input.child.batch[input.child.index],
            target,
            settings.value,
          );
    if (ordered.note !== undefined) {
      yield* Effect.logInfo("create_threads: account order", {
        threadId: input.child.threadId,
        note: ordered.note,
      });
    }
    return ordered.target;
  });

  /** The account order, then the pacing gate on the task where the order left it. */
  const paceTarget = Effect.fn("DelegateChecks.paceTarget")(function* (
    input: BeforeWorkspaceInput,
  ): Effect.fn.Return<BeforeWorkspaceResult, OrchestratorMcpFailure> {
    const settings = yield* serverSettings.getSettings.pipe(Effect.option);
    if (Option.isNone(settings)) return { target: input.target };
    const ordered = yield* orderTarget(input, settings.value);
    if (settings.value.usagePacingGate === "off") return ordered;
    const gated = yield* gateTarget({ ...input, target: ordered.target }, settings.value);
    const notes = [ordered.note, gated.note].filter((note) => note !== undefined);
    return { target: gated.target, ...(notes.length === 0 ? {} : { note: notes.join(" ") }) };
  });

  /**
   * The agent slot gate (`agentSlots`, off by default) on the final target. The slot is taken
   * uninterruptibly and released when the call's scope closes, on every exit (failure, defect, a
   * cancelled call); `release` ends it sooner, once the dispatch is done.
   */
  const acquireSlot = (gate: SlotGate.SlotGate["Service"], input: AfterWorkspaceInput) =>
    Effect.acquireRelease(
      FillerStart.pipe(
        // The parent receives the result. Only the parent's own call can spend its hold.
        Effect.flatMap((filler) =>
          gate.acquire({
            callerThreadId: filler ? null : input.callerThreadId,
            targetInstanceId: input.target.modelSelection.instanceId,
            kind: input.target.agentKind,
          }),
        ),
        Effect.flatMap((outcome) =>
          outcome.type === "refuse"
            ? Effect.fail(failure("slots_full", outcome.message))
            : Effect.succeed(outcome.token),
        ),
      ),
      (token) => gate.release(token),
    ).pipe(
      Effect.map((token): DelegateHold => ({
        started: (childThreadId) => gate.started(token, childThreadId),
        release: gate.release(token),
      })),
    );

  /**
   * Placement advice (`placement.mode` advise, row P6) on the final target, last, after the note of
   * the checks that may move the task. It moves nothing; its text joins the note. A settings read,
   * a runtime mode or a provider list that cannot be read gives no advice; the task goes on. Only a
   * worktree child is placed (the owner chose pushed worktree children only), so a shared one gets none, and nothing is read.
   */
  const withPlacementAdvice = Effect.fn("DelegateChecks.withPlacementAdvice")(function* (
    input: BeforeWorkspaceInput,
    result: BeforeWorkspaceResult,
  ) {
    if (input.isolation !== "worktree") return result;
    const settings = yield* serverSettings.getSettings.pipe(Effect.option);
    if (Option.isNone(settings) || (yield* readPlacementForThisOs(settings.value)).mode === "off") {
      return result;
    }
    const runtimeMode = yield* resolveRuntimeMode(
      input.parent.thread.runtimeMode,
      input.runtimeMode,
      result.target,
    ).pipe(Effect.option);
    if (Option.isNone(runtimeMode)) return result;
    const { instanceId, model } = result.target.modelSelection;
    const providers = yield* providerRegistry.getProviders;
    const advice = yield* placementAdvice.advise({
      settings: settings.value,
      projectId: input.parent.thread.projectId,
      runtimeMode: runtimeMode.value,
      driverKind: providers.find((provider) => provider.instanceId === instanceId)?.driver,
      model,
    });
    if (advice === undefined) return result;
    return { ...result, note: result.note === undefined ? advice : `${result.note} ${advice}` };
  });

  const checks: DelegateChecks = {
    // Before the pacer, so it paces the child's own options; a target it moves to keeps them too.
    // The model policy checks the agent's pick first (a refusal holds and paces nothing), and again
    // the target the pacer moved the task to or lowered its effort on: what runs is inside too. An
    // effort the pacer lowers off the row keeps the checked one (the agent cannot fix that pick).
    beforeWorkspace: (input) =>
      (input.isRetry
        ? Effect.succeed<BeforeWorkspaceResult>({ target: input.target })
        : Effect.gen(function* () {
            // A drained machine starts no agent: `slots_full` sends a worktree child elsewhere.
            yield* refuseWhileDrained;
            yield* refuseNonGitWorktree(input);
            const target = yield* ownTarget(input.target, input.requested);
            const policyNote = yield* policyCheck("delegate_task", target, input.requested);
            const paced = yield* paceTarget({ ...input, target });
            const lowered =
              paced.target.modelSelection.instanceId === target.modelSelection.instanceId &&
              paced.target.modelSelection.model === target.modelSelection.model;
            const pacedNote =
              paced.target === target
                ? undefined
                : yield* policyCheck("delegate_task", paced.target, input.requested, {
                    logAs: "model policy paced pick",
                  }).pipe(
                    Effect.catchIf(
                      () => lowered,
                      (refusal) =>
                        Effect.logWarning(
                          "usagePacingLowerEffort lowered an effort that modelPolicy does not allow: the task keeps its checked effort",
                        ).pipe(
                          Effect.annotateLogs({ refusal: refusal.message }),
                          Effect.as(KEEP_CHECKED),
                        ),
                    ),
                  );
            if (pacedNote === KEEP_CHECKED) {
              return { target, ...(policyNote === undefined ? {} : { note: policyNote }) };
            }
            const notes = [
              policyNote,
              pacedNote === policyNote ? undefined : pacedNote,
              paced.note,
            ];
            const note = notes.filter((text) => text !== undefined).join(" ");
            return { target: paced.target, ...(note === "" ? {} : { note }) };
          }).pipe(Effect.flatMap((result) => withPlacementAdvice(input, result)))
      ).pipe(
        // The task's kind rides on the final target to the slot gate (`afterWorkspace`); a retry
        // holds no slot, so its target stays as it came.
        Effect.map((result) =>
          input.isRetry
            ? result
            : {
                ...result,
                target: { ...result.target, agentKind: kindOfRole(input.requested?.role) },
              },
        ),
      ),
    // The sub-agent's MCP profile pick is checked first (a refusal holds nothing), then the slot on
    // the final target, then the pick is bound to the child's id, so a slot refusal writes nothing.
    afterWorkspace: (input) =>
      delegateMcpProfile.check(input).pipe(
        Effect.andThen(
          input.isRetry || Option.isNone(slotGate)
            ? Effect.succeed(NO_HOLD)
            : acquireSlot(slotGate.value, input),
        ),
        Effect.flatMap((slot) =>
          Effect.map(delegateMcpProfile.claim(input), (pick): DelegateHold => ({
            started: (childThreadId) =>
              Effect.andThen(pick.started, slot.started(childThreadId)).pipe(
                // A retry reads nothing: its first try marked the child.
                Effect.andThen(
                  input.isRetry ? Effect.void : markDelegated(input.callerThreadId, childThreadId),
                ),
              ),
            release: Effect.andThen(pick.release, slot.release),
          })),
        ),
      ),
    // Placement (P1) adds its check here. The MCP profile check is first: a refusal starts nothing.
    // The account order moves a thread with no named instance off a spent account, before the
    // model policy and the slot see the final target.
    // The slot is last, on the final target; a retry of an accepted creation starts nothing new.
    beforeCreateThread: (input) => {
      const slot = (
        targetInstanceId: DelegateTarget["modelSelection"]["instanceId"],
        retry: AgentSlotRoutes.CreateThreadSlot["retry"],
        plan: ReadonlyMap<number, PlannedThread> = new Map(),
      ) =>
        AgentSlotRoutes.admitCreateThread(slotGate, {
          callerThreadId: input.parent.thread.id,
          threadId: input.child.threadId,
          index: input.child.index,
          batch: input.child.batch,
          targetInstanceId,
          defaultInstanceId: input.parent.thread.modelSelection.instanceId,
          plannedInstanceIds: new Map(
            [...plan].map(([index, planned]) => [index, planned.target.modelSelection.instanceId]),
          ),
          retry,
        });
      // A retry starts the run its first try did not (the dispatch after the creation failed).
      const hasRun = Effect.suspend(() =>
        threadManagement.getThreadRecords(input.child.threadId, ["runs"]),
      ).pipe(
        Effect.map((records) => records.runs.length > 0),
        Effect.orElseSucceed(() => false),
      );
      // A retry's thread runs on the model its first try saved, when no target was resolved.
      const savedInstanceId = Effect.suspend(() =>
        threadManagement.getThreadRecords(input.child.threadId, []),
      ).pipe(
        Effect.map((records) => records.thread.modelSelection.instanceId),
        Effect.orElseSucceed(() => input.parent.thread.modelSelection.instanceId),
      );
      const fresh = input.target;
      return input.isRetry || fresh === undefined
        ? (input.target === undefined
            ? savedInstanceId
            : Effect.succeed(input.target.modelSelection.instanceId)
          ).pipe(
            Effect.flatMap((instanceId) => slot(instanceId, { hasRun })),
            Effect.as({ target: input.target }),
          )
        : launchMcpProfile(input.parent.thread, {
            threadId: input.child.threadId,
            projectId: input.parent.thread.projectId,
            route: "create_threads",
          }).pipe(
            // A request's own outsideInput mark, saved before the thread is made (host tools).
            Effect.andThen(
              input.child.batch[input.child.index]?.outsideInput === true
                ? markAsked(input.child.threadId, "the new thread")
                : Effect.void,
            ),
            // One settings read serves the child's own options and the account order.
            Effect.andThen(serverSettings.getSettings.pipe(Effect.option)),
            Effect.flatMap((settings) =>
              Effect.gen(function* () {
                const own = ownTargetOn(fresh, input.requested, settings);
                // The order's decision for the later threads, made once, before the slot check.
                const plan = yield* planBatch({ ...input, target: fresh }, settings);
                // The account order: a thread on a spent account starts on the next one with room.
                const target = yield* orderCreateThread(
                  { ...input, target: fresh },
                  own,
                  settings,
                  plan,
                );
                // The model policy (advice goes to the log: the reply has no place for a note).
                yield* policyCheck("create_threads", target, input.requested);
                yield* slot(target.modelSelection.instanceId, null, plan);
                return { target };
              }),
            ),
          );
    },
    remoteWorktree: (scope, input) =>
      remoteWorktree(
        { threadId: scope.thread.threadId, requestNamespace: scope.requestNamespace },
        input,
      ),
    remoteTarget: (target) =>
      (remoteTarget(target) === target
        ? Effect.succeed(target)
        : Effect.map(ownOptionsOn, (on) => (on ? remoteTarget(target) : target))
      ).pipe(
        // The linked machine's driver is not known here (a driverKind the call names is the agent's
        // claim, not read): every row naming the model must allow it. This machine's catalog names
        // the model's own reasoning control, when it has the model.
        Effect.tap((sent) =>
          checkPick(
            "delegate_task",
            Effect.map(providerRegistry.getProviders, (providers) =>
              ModelPolicyCheck.pickOfRemoteTarget(providers, sent),
            ),
          ),
        ),
      ),
    steerEndsWait: (scope, taskId, wait) => steerCuts.ends(scope.thread.threadId, taskId, wait),
    steerNote: (scope, taskId, read) => steerCuts.note(scope.thread.threadId, taskId, read),
    remotePrompts: (task, status) =>
      remoteStatus(
        task,
        status === "completed" ||
          status === "failed" ||
          status === "cancelled" ||
          status === "interrupted",
      ).pipe(
        Effect.flatMap((report) =>
          // The steer note first, then the linked machine's own note (its questions), kept whole.
          Effect.map(steerCuts.remoteNote(task.threadId, task.id, status, report), ({ next }) =>
            next === undefined
              ? report
              : { ...report, next: report.next === undefined ? next : `${next} ${report.next}` },
          ),
        ),
      ),
  };
  return checks;
});
