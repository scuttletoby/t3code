/**
 * Fork (placement P8, `enforce`, and a full machine's spill): sends a `delegate_task` worktree
 * child that names no machine to the one the rules pick, through upstream's own `delegateTask`
 * with `target.environmentId` set (so P7's pin and the P1 gates there apply), or runs upstream's
 * call here. A child refused here with `slots_full` goes to a linked machine with room.
 */
import {
  type EnvironmentId,
  type OrchestratorMcpDelegateTaskInput,
  type OrchestratorMcpDelegateTaskResult,
  OrchestratorMcpFailure,
  type RuntimeMode,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Result from "effect/Result";
import * as Semaphore from "effect/Semaphore";

import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import { delegateCommandId } from "./fillerDelegate.ts";
import { asPlaced } from "./placedWorktree.ts";
import * as PlacementAdvice from "./placementAdvice.ts";
import { makePlacementPicks, pickKey } from "./placementPicks.ts";
import { readPlacementForThisOs } from "./placementRead.ts";
import { refuseOverseerWait } from "./overseerProviders.ts";

type Scope = McpInvocationContext.McpInvocationScope;
type DelegateTask = (
  scope: Scope,
  input: OrchestratorMcpDelegateTaskInput,
) => Effect.Effect<OrchestratorMcpDelegateTaskResult, OrchestratorMcpFailure>;

/**
 * Refusals from the machine asked that started nothing there (P1 checks both before its launch,
 * and a replayed launch is never refused): only after one of these is the next machine tried.
 * Any other failure may come after the launch there (a link that drops mid-call), so it is
 * returned as it is, and the stored pick keeps a retry on that machine.
 */
export const NEXT_CANDIDATE_CODES: ReadonlySet<OrchestratorMcpFailure["code"]> = new Set([
  "slots_full",
  "usage_pacing_hold",
]);

export const NOTE_PREFIX = "Placement (enforce):";

/** The note for a call kept on this machine, as the reply's placement note gives it. */
export const hereNote = (why: string) => `${NOTE_PREFIX} the worktree child runs here: ${why}`;

export const WHY_NO_ORCHESTRATION = "this MCP credential does not grant orchestration.";
export const WHY_NO_THREAD =
  "the call comes from no thread, so it cannot be sent to another machine.";
export const WHY_LINKS_OFF = "Linked environments is off here.";
export const WHY_NO_FULL_LINK = "no linked machine has a full-access link.";
const WHY_NO_STORE =
  "this server has no state folder to store the pick in, so a retry could not find it.";
const WHY_STORE_FAILED = "the pick could not be stored for a retry";
const WHY_RETRY_HERE = "a retry of a call that was kept here.";
export const WHY_RAN_HERE = "a retry of a call that already started here.";
export const WHY_PICKED_HERE = "this machine ranks first.";
const WHY_NONE_FITS = "no machine fits, so upstream's own checks decide here.";
export const WHY_UNPUSHED = "the parent's commit is not pushed, so only this machine has it.";
const WHY_RANK_FAILED = "the machines could not be ranked now.";
export const WHY_NO_MODEL = "the call names a provider here without a model.";
const WHY_REFUSED_BEFORE =
  "the machine this call was sent to before refused it and started nothing.";

/** Joined to this machine's `slots_full` when no linked machine took the child. */
export const SPILL_NONE_PREFIX = "No linked machine took it either:";
const SPILL_SHARED =
  "Only a worktree child moves to a linked machine with room (isolation \"worktree\", from the parent's pushed commit); a shared child works in this machine's folder.";

/** A call that already went to a linked machine here, whose pick is gone (the store was lost). */
export const lostPickRefusal = new OrchestratorMcpFailure({
  code: "orchestration_error",
  message:
    "This clientRequestId was already sent to a linked machine, but which one was not recorded here. Nothing was sent again; pass target.environmentId for that machine, or use a new clientRequestId.",
});

const startsNothing = (failure: OrchestratorMcpFailure) => NEXT_CANDIDATE_CODES.has(failure.code);

type Refusal = { readonly environmentId: string; readonly failure: OrchestratorMcpFailure };

/**
 * One call per retry key at a time, so two tries of one call never rank apart and send the task
 * to two machines: the later one waits, then finds the earlier one's stored pick.
 */
const keyLocks = new Map<string, { readonly lock: Semaphore.Semaphore; users: number }>();
const withKeyLock = <A, E, R>(key: string | undefined, effect: Effect.Effect<A, E, R>) => {
  if (key === undefined) return effect;
  return Effect.acquireUseRelease(
    Effect.sync(() => {
      const entry = keyLocks.get(key) ?? { lock: Semaphore.makeUnsafe(1), users: 0 };
      entry.users += 1;
      keyLocks.set(key, entry);
      return entry;
    }),
    (entry) => entry.lock.withPermits(1)(effect),
    (entry) =>
      Effect.sync(() => {
        entry.users -= 1;
        if (entry.users === 0) keyLocks.delete(key);
      }),
  );
};

/**
 * A call naming a machine or project: `undefined`, upstream's call runs as before. Else it runs
 * here, or (a worktree child) where placement picks: a retry where it went before, else the
 * `enforce` pick; refused here with `slots_full` (nothing started), on a linked machine with room.
 */
export const delegate = Effect.fn("PlacementEnforce.delegate")(function* (
  scope: Scope,
  input: OrchestratorMcpDelegateTaskInput,
  delegateTask: DelegateTask,
): Effect.fn.Return<OrchestratorMcpDelegateTaskResult | undefined, OrchestratorMcpFailure> {
  // An overseer thread on Codex or Antigravity never waits on its child (issue 1510 S4).
  yield* refuseOverseerWait(scope.thread, "delegate_task", input);
  if (input.target?.environmentId !== undefined || input.target?.projectId !== undefined) {
    return undefined;
  }
  const here = delegateTask(scope, input);
  if (input.isolation !== "worktree") {
    return yield* here.pipe(
      Effect.catchIf(
        (failure) => failure.code === "slots_full",
        (full) =>
          Effect.flatMap(remoteBlocker(scope), (blocker) =>
            Effect.fail(blocker === undefined ? withMessage(full, SPILL_SHARED) : full),
          ),
      ),
    );
  }
  const thread = scope.thread;
  const key =
    thread === undefined || input.clientRequestId === undefined
      ? undefined
      : pickKey(scope.requestNamespace, thread.threadId, input.clientRequestId);
  // Here's try is inside the lock too, so a retry at the same time never starts it here while
  // this call sends it to another machine.
  return yield* withKeyLock(
    key,
    Effect.gen(function* () {
      const placed = yield* place(scope, input, delegateTask, key);
      if (placed !== undefined) return placed;
      return yield* here.pipe(
        Effect.catchIf(
          (failure) => failure.code === "slots_full",
          (full) => spill(scope, input, delegateTask, key, full),
        ),
      );
    }),
  );
});

const place = Effect.fn("PlacementEnforce.place")(function* (
  scope: Scope,
  input: OrchestratorMcpDelegateTaskInput,
  delegateTask: DelegateTask,
  key: string | undefined,
): Effect.fn.Return<OrchestratorMcpDelegateTaskResult | undefined, OrchestratorMcpFailure> {
  const thread = scope.thread;
  const picks = yield* makePlacementPicks;
  const threads = yield* Effect.serviceOption(ThreadManagement.ThreadManagementService);
  /** The machines asked in this call that refused and started nothing, in turn. */
  const refusals: Array<Refusal> = [];
  const stay = (why: string) =>
    PlacementAdvice.handNote(scope, hereNote(why)).pipe(Effect.as(undefined));
  const unsent = (issue: string) =>
    new OrchestratorMcpFailure({
      code: "orchestration_error",
      message: `${WHY_STORE_FAILED} (${issue}). Nothing was sent; retry with the same clientRequestId.`,
    });
  /**
   * Kept here, the pick stored so a retry stays. Unstored, the call is refused, since nothing has
   * started yet: a retry would go to another machine's pick stored earlier in this call, and a
   * second try before upstream's receipt here exists would rank again and go elsewhere.
   */
  const keepHere = Effect.fn("PlacementEnforce.keepHere")(function* (why: string) {
    if (key !== undefined && picks !== undefined) {
      const stored = yield* picks.set(key, scope.environmentId).pipe(Effect.result);
      if (Result.isFailure(stored)) return yield* unsent(stored.failure);
    }
    return yield* stay(why);
  });

  const placedTarget = placedTargetOf(scope, input);

  /** Upstream's remote path to `environmentId`; the pick is stored first (`set` fails: unsent). */
  const sendTo = Effect.fn("PlacementEnforce.sendTo")(function* (
    environmentId: string,
    target: NonNullable<OrchestratorMcpDelegateTaskInput["target"]>,
  ) {
    if (key !== undefined && picks !== undefined) yield* picks.set(key, environmentId);
    return yield* delegateTask(
      scope,
      asPlaced({ ...input, target: { ...target, environmentId: environmentId as EnvironmentId } }),
    ).pipe(Effect.result);
  });

  /**
   * What a retry to `environmentId` (a machine this call went to before) sends, or a refusal:
   * nothing else may run it, here or elsewhere, since it may have started there.
   */
  const retryTarget = Effect.fn("PlacementEnforce.retryTarget")(function* (environmentId: string) {
    if (!(yield* hasFullAccessLink(environmentId))) {
      return yield* new OrchestratorMcpFailure({
        code: "orchestration_error",
        message: `This call was sent to linked machine ${environmentId} before, and that machine no longer has an unexpired full-access link here. Nothing was sent again; link it with full access and retry with the same clientRequestId, pass target.environmentId yourself, or use a new clientRequestId.`,
      });
    }
    const placed = yield* placedTarget;
    if (placed === undefined || typeof placed === "string") {
      return yield* new OrchestratorMcpFailure({
        code: "orchestration_error",
        message: `This call was sent to linked machine ${environmentId} before, but what it runs as cannot be read now (${placed ?? "the parent thread was not found"}). Nothing was sent again; retry with the same clientRequestId.`,
      });
    }
    return placed.target;
  });

  // A retry first, before the mode, the links or the model are read: a call that went somewhere
  // before goes there again whatever they say now (`off` too), so it never starts on two machines.
  if (key !== undefined) {
    const stored =
      picks === undefined ? Result.succeed(undefined) : yield* picks.get(key).pipe(Effect.result);
    const pick = Result.isSuccess(stored) ? stored.success : undefined;
    if (pick === scope.environmentId) return yield* stay(WHY_RETRY_HERE);
    if (pick !== undefined) {
      const target = yield* retryTarget(pick);
      const sent = yield* delegateTask(
        scope,
        asPlaced({ ...input, target: { ...target, environmentId: pick as EnvironmentId } }),
      ).pipe(Effect.result);
      if (Result.isSuccess(sent)) return withNote(sent.success, sentNote(pick, [], true));
      if (!startsNothing(sent.failure)) return yield* sent.failure;
      refusals.push({ environmentId: pick, failure: sent.failure });
    } else if (Option.isSome(threads) && input.clientRequestId !== undefined) {
      // No stored pick (a lost or older store, a mode switched on since): the receipts here say
      // where the call ran, so it is never started a second time elsewhere.
      const localId = delegateCommandId(
        scope.requestNamespace,
        input.clientRequestId,
        "delegate-task",
      );
      if (yield* threads.value.hasReceipt(localId)) return yield* stay(WHY_RAN_HERE);
      const remoteId = delegateCommandId(
        scope.requestNamespace,
        input.clientRequestId,
        "remote-delegate",
      );
      if (yield* threads.value.hasReceipt(remoteId)) {
        const taskId = IdAllocator.derive.delegatedTaskNode({ commandId: remoteId });
        const there =
          thread === undefined
            ? undefined
            : yield* threads.value
                .getThreadRecords(thread.threadId, ["subagents"], { subagentIds: [taskId] })
                .pipe(
                  Effect.map(({ subagents }) => subagents[0]?.remoteChild?.environmentId),
                  Effect.orElseSucceed(() => undefined),
                );
        if (there === undefined) return yield* lostPickRefusal;
        const target = yield* retryTarget(there);
        const sent = yield* sendTo(there, target).pipe(Effect.mapError(unsent));
        if (Result.isSuccess(sent)) return withNote(sent.success, sentNote(there, [], true));
        return yield* sent.failure;
      }
    }
    // The store cannot be read and no receipt answers: a pick may be in it, so nothing is sent.
    if (pick === undefined && Result.isFailure(stored)) {
      return yield* new OrchestratorMcpFailure({
        code: "orchestration_error",
        message: `Where this call went before cannot be read now (${stored.failure}). Nothing was sent; retry with the same clientRequestId.`,
      });
    }
  }

  const settingsService = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  const settings = Option.isNone(settingsService)
    ? Option.none()
    : yield* settingsService.value.getSettings.pipe(Effect.option);
  if (
    Option.isNone(settings) ||
    (yield* readPlacementForThisOs(settings.value)).mode !== "enforce"
  ) {
    // The stored machine refused and started nothing: here tries it, then a full machine's spill.
    return refusals.length === 0 ? undefined : yield* keepHere(WHY_REFUSED_BEFORE);
  }

  // With no linked computers at all, placement stays quiet and does nothing (no pick, no note).
  if (refusals.length === 0 && !(yield* hasAnyLinkedComputer())) return undefined;

  // Whether this caller could send work to another machine at all; else upstream runs here.
  const blocker = yield* remoteBlocker(scope);
  if (blocker !== undefined) return yield* keepHere(blocker);
  if (picks === undefined && key !== undefined) return yield* stay(WHY_NO_STORE);
  if (thread === undefined || Option.isNone(threads)) return yield* stay(WHY_NO_THREAD);

  const placed = yield* placedTarget;
  if (placed === undefined) return yield* keepHere(WHY_RANK_FAILED);
  if (typeof placed === "string") return yield* keepHere(placed);

  const advice = yield* PlacementAdvice.make();
  const ranked = yield* advice
    .rank(
      {
        settings: settings.value,
        projectId: placed.projectId,
        runtimeMode: placed.runtimeMode,
        driverKind: placed.target.driverKind,
        model: placed.target.model,
      },
      { onlyFullAccess: true, exclude: new Set(refusals.map((refusal) => refusal.environmentId)) },
    )
    .pipe(
      Effect.timeoutOption(PlacementAdvice.ADVICE_TIMEOUT),
      Effect.map(Option.getOrUndefined),
      Effect.catchCause((cause) =>
        Effect.logWarning("placement enforce: ranking failed", cause).pipe(Effect.as(undefined)),
      ),
    );
  if (ranked === undefined) return yield* keepHere(WHY_RANK_FAILED);
  const { result, names } = ranked;
  if (result.kind !== "picked") return yield* keepHere(`${WHY_NONE_FITS} ${result.reason}`);

  for (const environmentId of result.order) {
    if (environmentId === scope.environmentId) {
      return yield* keepHere(
        refusals.length === 0
          ? WHY_PICKED_HERE
          : `${refusedText(names, refusals)} ${WHY_PICKED_HERE}`,
      );
    }
    // A link may have expired or been removed while the machines were ranked.
    if (!(yield* hasFullAccessLink(environmentId))) continue;
    const sent = yield* sendTo(environmentId, placed.target).pipe(Effect.result);
    // Nothing was sent: kept here if "here" can be stored, else refused.
    if (Result.isFailure(sent)) return yield* keepHere(`${WHY_STORE_FAILED} (${sent.failure}).`);
    const outcome = sent.success;
    if (Result.isSuccess(outcome)) {
      return withNote(
        outcome.success,
        sentNote(nameOf(names, environmentId), refusals, false, names),
      );
    }
    if (outcome.failure.code === "parent_not_pushed") {
      return yield* keepHere(`${WHY_UNPUSHED} ${outcome.failure.message}`);
    }
    if (!startsNothing(outcome.failure)) return yield* outcome.failure;
    refusals.push({ environmentId, failure: outcome.failure });
  }
  // Every machine that fits refused, and this one is not among them: the last refusal stands.
  const last = refusals.at(-1);
  return last === undefined ? yield* keepHere(WHY_RANK_FAILED) : yield* last.failure;
});

/**
 * What the task runs as there: the parent's driver and model unless the call names them. An
 * instance id is this machine's, so it is not sent; there the instance of the same id runs it,
 * else its first of that driver (H7 checked the driver and model there). Every try of the call
 * sends this same target.
 */
const placedTargetOf = Effect.fn("PlacementEnforce.placedTarget")(function* (
  scope: Scope,
  input: OrchestratorMcpDelegateTaskInput,
) {
  const thread = scope.thread;
  const threads = yield* Effect.serviceOption(ThreadManagement.ThreadManagementService);
  if (thread === undefined || Option.isNone(threads)) return undefined;
  const shell = yield* threads.value
    .getThreadShell(thread.threadId)
    .pipe(Effect.orElseSucceed(() => null));
  if (shell === null) return undefined;
  const registry = yield* Effect.serviceOption(ProviderRegistry.ProviderRegistry);
  const providers = Option.isNone(registry)
    ? []
    : yield* registry.value.getProviders.pipe(Effect.orElseSucceed(() => []));
  const driverOf = (instanceId: string) =>
    providers.find((provider) => provider.instanceId === instanceId)?.driver;
  const inherited = shell.modelSelection;
  const instanceId = input.target?.providerInstanceId ?? inherited.instanceId;
  const driverKind = input.target?.driverKind ?? driverOf(instanceId);
  // The parent's model only on the parent's own instance and driver, as upstream inherits it.
  const inheritsModel =
    instanceId === inherited.instanceId && driverKind === driverOf(inherited.instanceId);
  const model = input.target?.model ?? (inheritsModel ? inherited.model : undefined);
  if (model === undefined || driverKind === undefined) return WHY_NO_MODEL;
  const runtimeMode: RuntimeMode =
    input.runtimeMode === undefined || input.runtimeMode === "inherit"
      ? shell.runtimeMode
      : input.runtimeMode;
  const { providerInstanceId: _instanceHere, ...rest } = input.target ?? {};
  return {
    target: { ...rest, driverKind, model },
    projectId: shell.projectId,
    runtimeMode,
  } as const;
});

/** `failure` with `more` after its text, its code kept. */
const withMessage = (failure: OrchestratorMcpFailure, more: string) =>
  new OrchestratorMcpFailure({ code: failure.code, message: `${failure.message} ${more}` });

/** How a spilled child's reply note starts. */
export const SPILL_NOTE_PREFIX = "This machine's agent slots are full:";

/**
 * Sends a worktree child refused here with `slots_full` to the fitting linked machine with the most
 * room, by placement's rules in any mode; the next after a refusal that started nothing. The pick
 * is stored before each send (under the key lock), so a retry goes there.
 */
const spill = Effect.fn("PlacementEnforce.spill")(function* (
  scope: Scope,
  input: OrchestratorMcpDelegateTaskInput,
  delegateTask: DelegateTask,
  key: string | undefined,
  full: OrchestratorMcpFailure,
): Effect.fn.Return<OrchestratorMcpDelegateTaskResult, OrchestratorMcpFailure> {
  const none = (why: string) => Effect.fail(withMessage(full, `${SPILL_NONE_PREFIX} ${why}`));
  const blocker = yield* remoteBlocker(scope);
  if (blocker !== undefined) return yield* none(blocker);
  const picks = yield* makePlacementPicks;
  if (picks === undefined && key !== undefined) return yield* none(WHY_NO_STORE);
  const settingsService = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  const settings = Option.isNone(settingsService)
    ? Option.none()
    : yield* settingsService.value.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) return yield* none(WHY_RANK_FAILED);
  const placed = yield* placedTargetOf(scope, input);
  if (placed === undefined) return yield* none(WHY_RANK_FAILED);
  if (typeof placed === "string") return yield* none(placed);

  const advice = yield* PlacementAdvice.make();
  const ranked = yield* advice
    .rank(
      {
        settings: settings.value,
        projectId: placed.projectId,
        runtimeMode: placed.runtimeMode,
        driverKind: placed.target.driverKind,
        model: placed.target.model,
      },
      { onlyFullAccess: true, mode: "enforce" },
    )
    .pipe(
      Effect.timeoutOption(PlacementAdvice.ADVICE_TIMEOUT),
      Effect.map(Option.getOrUndefined),
      Effect.catchCause((cause) =>
        Effect.logWarning("slot spill: ranking failed", cause).pipe(Effect.as(undefined)),
      ),
    );
  if (ranked === undefined) return yield* none(WHY_RANK_FAILED);
  const { result, names, asked, slow } = ranked;

  const refusals: Array<Refusal> = [];
  let picked = false;
  /** Nothing started anywhere: a retry tries here first again, not the last machine that refused. */
  const giveUp = (why: string) =>
    (picked && key !== undefined && picks !== undefined
      ? picks.set(key, scope.environmentId).pipe(Effect.ignore)
      : Effect.void
    ).pipe(Effect.andThen(none(why)));
  const order =
    result.kind === "picked" ? result.order.filter((id) => id !== scope.environmentId) : [];
  for (const environmentId of order) {
    if (!(yield* hasFullAccessLink(environmentId))) continue;
    if (key !== undefined && picks !== undefined) {
      const stored = yield* picks.set(key, environmentId).pipe(Effect.result);
      if (Result.isFailure(stored)) {
        return yield* giveUp(
          `${refusedText(names, refusals)} ${WHY_STORE_FAILED} (${stored.failure}).`.trim(),
        );
      }
      picked = true;
    }
    const sent = yield* delegateTask(
      scope,
      asPlaced({
        ...input,
        target: { ...placed.target, environmentId: environmentId as EnvironmentId },
      }),
    ).pipe(Effect.result);
    if (Result.isSuccess(sent)) {
      return withNote(
        sent.success,
        `${SPILL_NOTE_PREFIX} the worktree child runs on ${nameOf(names, environmentId)}, the linked machine with the most free room that fits.${refusals.length === 0 ? "" : ` ${refusedText(names, refusals)}`}`,
      );
    }
    if (sent.failure.code === "parent_not_pushed") {
      return yield* giveUp(`${WHY_UNPUSHED} ${sent.failure.message}`);
    }
    if (!startsNothing(sent.failure)) return yield* sent.failure;
    refusals.push({ environmentId, failure: sent.failure });
  }
  const tried = new Set(refusals.map((refusal) => refusal.environmentId));
  const passedOver =
    result.kind === "off"
      ? []
      : result.verdicts.filter((verdict) => !verdict.here && !tried.has(verdict.environmentId));
  const why = [
    refusals.length === 0 ? undefined : refusedText(names, refusals),
    passedOver.length > 0
      ? PlacementAdvice.verdictsText(names, passedOver, slow)
      : refusals.length === 0
        ? result.kind === "none" && result.verdicts.length === 0
          ? result.reason
          : "no linked machine with a full-access link answered."
        : undefined,
    asked,
  ].filter((part) => part !== undefined);
  return yield* giveUp(why.join(" "));
});

/** Whether `environmentId` has an unexpired full-access link here now (a retry is sent only so). */
const hasFullAccessLink = Effect.fn("PlacementEnforce.hasFullAccessLink")(function* (
  environmentId: string,
) {
  const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
  if (Option.isNone(links)) return false;
  const link = yield* links.value
    .get(environmentId as EnvironmentId)
    .pipe(Effect.orElseSucceed(() => Option.none()));
  if (Option.isNone(link)) return false;
  return (
    link.value.access === "full-access" &&
    DateTime.isGreaterThan(link.value.expiresAt, yield* DateTime.now)
  );
});

/** Whether the person has linked at least one computer (regardless of access or enabled switch). */
const hasAnyLinkedComputer = Effect.fn("PlacementEnforce.hasAnyLinkedComputer")(function* () {
  const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
  if (Option.isNone(links)) return false;
  const listed = yield* links.value.list.pipe(Effect.orElseSucceed(() => []));
  return listed.length > 0;
});

/**
 * Why this caller cannot send work to another machine, or nothing: the remote path would refuse
 * it with a code that never moves to the next machine, where upstream would have run it here.
 */
const remoteBlocker = Effect.fn("PlacementEnforce.remoteBlocker")(function* (scope: Scope) {
  if (!scope.capabilities.has("orchestration")) return WHY_NO_ORCHESTRATION;
  if (scope.thread === undefined) return WHY_NO_THREAD;
  if (scope.linkedEnvironments === false) return WHY_LINKS_OFF;
  const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
  if (Option.isNone(links)) return WHY_LINKS_OFF;
  if (links.value.disabled !== undefined) return WHY_LINKS_OFF;
  const listed = yield* links.value.list.pipe(Effect.orElseSucceed(() => []));
  const now = yield* DateTime.now;
  const full = listed.some(
    (link) => link.access === "full-access" && DateTime.isGreaterThan(link.expiresAt, now),
  );
  return full ? undefined : WHY_NO_FULL_LINK;
});

const nameOf = (names: ReadonlyMap<string, string>, environmentId: string) =>
  names.get(environmentId) ?? environmentId;

const refusedText = (names: ReadonlyMap<string, string>, refusals: ReadonlyArray<Refusal>) =>
  refusals
    .map(
      ({ environmentId, failure }) =>
        `${nameOf(names, environmentId)} refused it (${failure.code}: ${failure.message}).`,
    )
    .join(" ");

const sentNote = (
  where: string,
  refusals: ReadonlyArray<Refusal>,
  retry: boolean,
  names: ReadonlyMap<string, string> = new Map(),
) =>
  `${NOTE_PREFIX} the worktree child runs on ${where}, ${retry ? "where this call was sent before" : "the machine with the most free room that fits"}.${refusals.length === 0 ? "" : ` ${refusedText(names, refusals)}`}`;

const withNote = (
  result: OrchestratorMcpDelegateTaskResult,
  note: string,
): OrchestratorMcpDelegateTaskResult => ({
  ...result,
  usagePacingNote:
    result.usagePacingNote === undefined ? note : `${result.usagePacingNote} ${note}`,
});
