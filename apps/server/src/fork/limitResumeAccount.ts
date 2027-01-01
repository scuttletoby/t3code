/**
 * Fork (issue 881): a thread stopped at its account's limit, its upstream resume armed, resumes
 * now on the first account in the order with room that lists its model, not at the reset. Left to
 * upstream: handoff, pinned, paused and delegated threads, no order or no room. Docs: README.md.
 */
import {
  accountThreadRuleOf,
  CommandId,
  isDelegatedAppThread,
  MessageId,
  type ModelSelection,
  type OrchestrationV2AppThread,
  type OrchestrationV2Command,
  type OrchestrationV2Run,
  type ProviderInstanceId,
  type RunId,
  type ServerProvider,
  type ServerSettings as ServerSettingsValue,
  type ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as Scheduler from "../scheduling/Scheduler.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as AccountOrder from "../usage/accountOrder.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import * as UsageReadingsHistory from "../usage/UsageReadingsHistory.ts";
import { admitSend, reasonHere } from "./agentSlotRoutes.ts";
import { makeThreadMcpProfiles } from "./claudeMcpProfile.ts";
import {
  type AccountMove,
  accountMoveHeld,
  heldNote,
  listsModel,
} from "./handoff/handoffAccount.ts";
import * as HandoffAccountMoves from "./handoff/handoffAccountMoves.ts";
import { handoffInstanceBlocked, threadHandoff } from "./handoff/handoffOwner.ts";
import * as LimitResumeTurn from "./limitResumeTurn.ts";

/** Upstream's resume text; the move's line follows it. */
export const RESUME_TEXT = "Continue where you left off.";

/** Usage readings change slowly: one look a minute (a stopped thread waits at most that long). */
const CHECK_EVERY_MS = 60_000;

/** No usage window is longer than a week: every armed resume is due before this. */
const LOOK_AHEAD_MS = 8 * 24 * 60 * 60_000;

export interface LimitMoveInput {
  /** The order that applies to the thread's project (`orderThatApplies`); empty or absent: none. */
  readonly order: ReadonlyArray<ProviderInstanceId> | undefined;
  /** What the stopped run ran on (its own account, not the thread's pick since). */
  readonly selection: ModelSelection;
  /** When that limit resets (the failure's `resetAt`, which upstream's resume waits for). */
  readonly resetAt: string;
  readonly providers: ReadonlyArray<ServerProvider>;
  /** Each account's state; an id it has no entry for counts as unread. */
  readonly stateOf: (instanceId: ProviderInstanceId) => AccountOrder.AccountState;
  /** Instances the thread cannot run on here (off for the project, or not registered). */
  readonly blocked: ReadonlySet<ProviderInstanceId>;
  /** The thread's last move off an account (kept by this and by the handoff), if any. */
  readonly lastMove: AccountMove | null;
  readonly nowMs: number;
}

export type LimitMovePlan =
  | {
      readonly type: "move";
      /** The thread's model and options on the account it moves to. */
      readonly selection: ModelSelection;
      /** The move to keep once the resume is sent, so the thread moves once per reset window. */
      readonly move: AccountMove;
      /** The line the resume message carries. */
      readonly line: string;
    }
  /** Upstream's resume at the reset stays; `why` is logged once per thread and cause. */
  | { readonly type: "stay"; readonly why: string };

const isoAt = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));

/** Null when no order applies: upstream's resume runs as it does without the fork. */
export function limitMovePlan(input: LimitMoveInput): LimitMovePlan | null {
  if (input.order === undefined || input.order.length === 0) return null;
  const from = input.selection.instanceId;
  const current = input.providers.find((provider) => provider.instanceId === from);
  if (current === undefined) return { type: "stay", why: `T3 does not list ${from} now` };
  if (input.lastMove !== null) {
    const lastMove = { move: input.lastMove, nowMs: input.nowMs };
    if (accountMoveHeld(lastMove, input.stateOf)) {
      return { type: "stay", why: heldNote(input.lastMove) };
    }
  }
  const skipped: Array<string> = [];
  for (const id of AccountOrder.orderCandidateIds({
    order: input.order,
    current,
    providers: input.providers,
  })) {
    const state = input.stateOf(id);
    if (state.kind !== "open") {
      skipped.push(AccountOrder.describeSkipped({ instanceId: id, state }));
      continue;
    }
    if (input.blocked.has(id)) {
      skipped.push(`${id} has room, but it cannot run here`);
      continue;
    }
    // Never undefined: the candidates are the providers the server has.
    if (
      !listsModel(
        input.providers.find((provider) => provider.instanceId === id)!,
        input.selection.model,
      )
    ) {
      skipped.push(`${id} has room, but it does not list ${input.selection.model}`);
      continue;
    }
    const passed = skipped.length === 0 ? "" : ` (passed over: ${skipped.join("; ")})`;
    return {
      type: "move",
      selection: { ...input.selection, instanceId: id },
      move: { from, to: id, at: isoAt(input.nowMs), until: input.resetAt },
      line: `T3: ${from} reached its usage limit, which resets at ${input.resetAt}, so this thread moved to ${id}, the first account in the account order with room${passed}.`,
    };
  }
  return {
    type: "stay",
    why: `no account in the order can take it${skipped.length === 0 ? "" : ` (${skipped.join("; ")})`}`,
  };
}

/** The armed resume the fork may send early: upstream's own arm, for the run that stopped. */
export function earlyResumeDue(
  thread: ProjectionStore.ProjectionLimitRecoveryCandidate,
  nowMs: number,
): { readonly runId: RunId; readonly resetAt: string } | null {
  const recovery = thread.limitRecovery;
  if (
    thread.status !== "failed" ||
    thread.lastErrorClass !== "usage_limit" ||
    thread.latestRunId === null ||
    thread.usageLimitResetAt === null ||
    recovery == null ||
    !recovery.autoResume ||
    recovery.runId !== thread.latestRunId ||
    recovery.resetAt !== thread.usageLimitResetAt
  )
    return null;
  const resetMs = Date.parse(thread.usageLimitResetAt);
  // Due already: upstream's resume sends it on the same account.
  if (!Number.isFinite(resetMs) || resetMs <= nowMs) return null;
  // Snoozed past now: the person chose to wait.
  if (thread.snoozedUntil != null && DateTime.toEpochMillis(thread.snoozedUntil) > nowMs)
    return null;
  return { runId: thread.latestRunId, resetAt: thread.usageLimitResetAt };
}

/**
 * Why upstream's resume keeps this thread, or null. Only upstream's `usageLimitContinuationOfRunId`
 * (refused before the reset) links a delegated run to the parent's task and carries `outputSchema`.
 */
function keptOnUpstream(
  current: Pick<ServerSettingsValue, "accountThreadRules">,
  thread: Pick<OrchestrationV2AppThread, "id" | "lineage" | "delegatedFrom" | "providerInstanceId">,
  run: Pick<OrchestrationV2Run, "providerInstanceId" | "outputSchema">,
): string | null {
  const rule = accountThreadRuleOf(current.accountThreadRules, thread.id);
  if (rule === "pin") return "the thread is pinned to its account (accountThreadRules)";
  if (rule === "pause")
    return "the thread's rule is pause (accountThreadRules), which never moves it";
  if (isDelegatedAppThread(thread))
    return "a delegated thread resumes on its account, so its result still reaches its parent's task";
  if (run.outputSchema !== undefined)
    return "the stopped run owes a structured result, which only upstream's resume carries";
  if (thread.providerInstanceId !== run.providerInstanceId)
    return `the thread runs on ${thread.providerInstanceId} now, not ${run.providerInstanceId}, where its run stopped`;
  return null;
}

/**
 * The sweep's place in the agent-slot gate's line. It asks once every `CHECK_EVERY_MS`, so it
 * stays in line, and a slot kept for it is held, across the gap to its next ask; it waits from
 * when the run stopped, not from its latest ask.
 */
export function limitMovePlace(
  key: string,
  candidate: Pick<ProjectionStore.ProjectionLimitRecoveryCandidate, "latestRunCompletedAt">,
): SlotGate.SlotPlace {
  const { staleMs, holdMs } = SlotGate.askedEvery(CHECK_EVERY_MS);
  const stopped = candidate.latestRunCompletedAt;
  return {
    key,
    staleAfter: Duration.millis(staleMs),
    holdFor: Duration.millis(holdMs),
    ...(stopped == null ? {} : { sinceMs: DateTime.toEpochMillis(stopped) }),
  };
}

/** The resume on the new account; one id per stopped run and reset, so a repeat stores nothing. */
export function limitMoveCommand(
  threadId: ThreadId,
  due: { readonly runId: RunId; readonly resetAt: string },
  plan: Extract<LimitMovePlan, { readonly type: "move" }>,
): Extract<OrchestrationV2Command, { readonly type: "message.dispatch" }> {
  const identity = `fork-limit-move:${threadId}:${due.runId}:${Date.parse(due.resetAt)}`;
  return {
    type: "message.dispatch",
    commandId: CommandId.make(identity),
    messageId: MessageId.make(identity),
    threadId,
    text: `${RESUME_TEXT}\n\n${plan.line}`,
    attachments: [],
    modelSelection: plan.selection,
    dispatchMode: { type: "start_immediately" },
    createdBy: "agent",
    creationSource: "server",
  };
}

const anyOrder = (
  current: Pick<
    ServerSettingsValue,
    "accountFailover" | "accountOrder" | "projectSettingsOverrides"
  >,
) =>
  current.accountFailover ||
  current.accountOrder.length > 0 ||
  Object.values(current.projectSettingsOverrides).some(
    (override) => (override?.accountOrder?.length ?? 0) > 0,
  );

export const make = Effect.gen(function* () {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const settings = yield* ServerSettings.ServerSettingsService;
  const providerRegistry = yield* ProviderRegistry.ProviderRegistry;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;
  const profileFor = yield* makeThreadMcpProfiles;
  const pacer = yield* Effect.serviceOption(UsagePacer.UsagePacer);
  const moves = yield* Effect.serviceOption(HandoffAccountMoves.HandoffAccountMoves);
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const turns = yield* LimitResumeTurn.LimitResumeTurn;
  let lastCheckMs = Number.NEGATIVE_INFINITY;
  // The last cause logged per thread, and each thread's resume whose send failed (left to
  // upstream). Both drop a thread once upstream no longer lists it as an armed resume.
  const told = new Map<ThreadId, string>();
  const failed = new Map<ThreadId, CommandId>();
  const tellOnce = (threadId: ThreadId, why: string) =>
    told.get(threadId) === why
      ? Effect.void
      : Effect.sync(() => told.set(threadId, why)).pipe(
          Effect.andThen(
            Effect.logInfo("usage-limit resume waits for the reset on its account", {
              threadId,
              why,
            }),
          ),
        );

  // The stopped run with its thread, while it is still the thread's newest run (a send since, run
  // or queued, has a higher ordinal) and still failed.
  const stoppedRun = (threadId: ThreadId, runId: RunId) =>
    projections.getThreadRecords(threadId, ["runs"], { latestRunLimit: 1 }).pipe(
      Effect.map(({ thread, runs }) => {
        const run = runs.at(-1);
        return run?.id === runId && run.status === "failed" ? { thread, run } : null;
      }),
    );

  const checkThread = Effect.fn("LimitResumeAccount.checkThread")(function* (
    current: ServerSettingsValue,
    candidate: ProjectionStore.ProjectionLimitRecoveryCandidate,
    nowMs: number,
  ) {
    if (Option.isNone(pacer)) return;
    const due = earlyResumeDue(candidate, nowMs);
    if (due === null) return;
    const stopped = yield* stoppedRun(candidate.id, due.runId);
    if (stopped === null) return;
    const { thread, run } = stopped;
    const kept = keptOnUpstream(current, thread, run);
    if (kept !== null) return yield* tellOnce(thread.id, kept);
    const handoff = yield* threadHandoff(current, thread, profileFor);
    // The handoff service moves a handoff thread that stopped at the limit (docs/fork/handoff.md).
    if (handoff.mode === "handoff" && handoff.blocked === null) return;
    const providers = yield* providerRegistry.getProviders;
    const resolved = AccountOrder.effectiveOrder(current, thread.projectId, providers);
    if (resolved === undefined) return;
    const { order, automatic } = resolved;
    // The run that stopped, on the account that stopped it (a pick made since is not spent).
    const selection: ModelSelection = { ...run.modelSelection, instanceId: run.providerInstanceId };
    const states = new Map(
      yield* Effect.forEach(order, (id) =>
        pacer.value.paceOf(id).pipe(
          Effect.map((pace) => AccountOrder.accountStateOf(pace, { allowNoLimits: !automatic })),
          Effect.orElseSucceed(() => AccountOrder.accountStateOf(undefined)),
          Effect.map((state) => [id, state] as const),
        ),
      ),
    );
    const blocked = new Set(
      (yield* Effect.forEach(order, (id) =>
        handoffInstanceBlocked(current, thread.projectId, id),
      )).flatMap((one) => (one === null ? [] : [one.instanceId])),
    );
    const plan = limitMovePlan({
      order,
      selection,
      resetAt: due.resetAt,
      providers,
      // The thread's own account stopped at its limit, whatever its reading says.
      stateOf: (id) =>
        id === selection.instanceId
          ? { kind: "spent", windows: [] }
          : (states.get(id) ?? AccountOrder.accountStateOf(undefined)),
      blocked,
      lastMove: Option.isNone(moves) ? null : yield* moves.value.last(thread.id),
      nowMs,
    });
    if (plan === null) return;
    if (plan.type === "stay") return yield* tellOnce(thread.id, plan.why);
    const command = limitMoveCommand(thread.id, due, plan);
    if (failed.get(thread.id) === command.commandId) return;
    // A few at a time on the next account too, or they would empty it together.
    const turn = yield* turns.take(thread.id, plan.selection.instanceId);
    if (turn.type === "wait")
      return yield* tellOnce(
        thread.id,
        `${plan.selection.instanceId} has ${turn.live} live agents, and ${turn.max} resume at a time`,
      );
    const giveBack = turns.giveBack(thread.id);
    const slot = yield* admitSend(gate, {
      callerThreadId: thread.id,
      threadId: thread.id,
      instanceId: plan.selection.instanceId,
      keepsHeld: true,
      place: limitMovePlace(command.commandId, candidate),
    });
    if (slot.type === "refuse")
      return yield* giveBack.pipe(Effect.andThen(tellOnce(thread.id, reasonHere(slot.refusal))));
    // Read again last: a message the person sent since the first read already started a run.
    if ((yield* stoppedRun(thread.id, due.runId)) === null) return yield* giveBack;
    const sent = yield* threads.dispatch(command).pipe(
      Effect.as(true),
      Effect.catchCause((cause) =>
        Effect.sync(() => failed.set(thread.id, command.commandId)).pipe(
          Effect.andThen(
            Effect.logWarning(
              "usage-limit resume on the next account failed; it waits for the reset",
              {
                threadId: thread.id,
                cause,
              },
            ),
          ),
          Effect.as(false),
        ),
      ),
    );
    if (!sent) return yield* giveBack;
    told.delete(thread.id);
    yield* Effect.logInfo("usage-limit resume moved to the next account", {
      threadId: thread.id,
      from: plan.move.from,
      to: plan.move.to,
    });
    // After the send, as the handoff does: a stop between the two costs at most one more move.
    if (Option.isSome(moves)) {
      yield* moves.value.keep(thread.id, plan.move).pipe(
        Effect.catch((detail) =>
          Effect.logWarning("usage-limit resume: the account move was not kept", {
            threadId: thread.id,
            detail,
          }),
        ),
      );
    }
  });

  return Effect.fn("LimitResumeAccount.sweep")(
    function* () {
      const nowMs = DateTime.toEpochMillis(yield* DateTime.now);
      if (Option.isNone(pacer) || nowMs - lastCheckMs < CHECK_EVERY_MS) return;
      lastCheckMs = nowMs;
      const current = yield* settings.getSettings;
      if (!anyOrder(current)) return;
      // Upstream's own read of armed resumes, looking past every reset: a not-armed thread is left
      // out (`autoResume` and `snooze` off), so only armed resumes come back, due or not.
      const candidates = yield* projections.getLimitRecoveryCandidates({
        now: DateTime.makeUnsafe(nowMs + LOOK_AHEAD_MS),
        autoResume: false,
        snooze: false,
      });
      const listed = new Set(candidates.map((candidate) => candidate.id));
      for (const threadId of told.keys()) if (!listed.has(threadId)) told.delete(threadId);
      for (const threadId of failed.keys()) if (!listed.has(threadId)) failed.delete(threadId);
      for (const candidate of yield* turns.order(candidates)) {
        yield* checkThread(current, candidate, nowMs).pipe(
          Effect.catchCause((cause) =>
            Effect.logWarning("usage-limit resume: the account order was not read", {
              threadId: candidate.id,
              cause,
            }),
          ),
        );
      }
    },
    Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
  );
});

/** Registered with the server's scheduler beside upstream's usage-limit recovery worker. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const sweep = yield* make;
    const scheduler = yield* Scheduler.Scheduler;
    yield* scheduler.register("fork-limit-resume-account", sweep());
  }),
).pipe(
  // Each thread's last move off an account, shared with the handoff: layers memoize by reference.
  Layer.provide(HandoffAccountMoves.layer),
  Layer.provide(ProjectionStore.layer),
  Layer.provide(ProviderAdapterRegistry.layerFromProviderInstanceRegistry),
  Layer.provide(SlotGate.layer),
  Layer.provide(LimitResumeTurn.layer),
  Layer.provide(UsagePacer.layer.pipe(Layer.provide(UsageReadingsHistory.layer))),
  // The server's one scheduler (as HeadlessUsageRefresher.ts has it): held under --hold-work.
  Layer.provide(Scheduler.layer),
);
