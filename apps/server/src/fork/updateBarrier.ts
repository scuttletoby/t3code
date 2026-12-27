/**
 * Fork: the update pause barrier, kept in the work gate and its marker (workAdmission.ts)
 * so a restart boots behind it. `status` records the live runs; `lift` reports what became of each.
 * Only local programs with the home's token reach it, as it changes state.
 */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { isOrchestrationV2WorkActive } from "@t3tools/contracts/orchestrationV2";
import { resolveT3McpToolId } from "@t3tools/shared/t3McpToolPresentation";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Schema from "effect/Schema";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import { timingSafeEqualBase64Url } from "../auth/utils.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import {
  type BarrierRun,
  type UpdateBarrier,
  WorkAdmission,
  type WorkAdmissionGate,
} from "../workAdmission.ts";
import { isLocalProbeRequest } from "./activityProbe.ts";
import { heldAtUpdateBarrier, registerUpdateBarrierWait } from "./cleanPauseGate.ts";
import { codexHasSafePoint } from "./codexSafePoint.ts";

export const UPDATE_BARRIER_PATH = "/api/fork/update-barrier";
export const UPDATE_BARRIER_RAISE_PATH = `${UPDATE_BARRIER_PATH}/raise`;
export const UPDATE_BARRIER_LIFT_PATH = `${UPDATE_BARRIER_PATH}/lift`;
/** `<stateDir>/secrets/update-barrier-token.bin`; the caller sends its bytes base64url-encoded. */
export const UPDATE_BARRIER_TOKEN_SECRET = "update-barrier-token";

export interface NotPausedThread {
  readonly threadId: string;
  readonly title: string;
  readonly why: string;
  /** When the oldest thing it waits on started, when known. */
  readonly since: string | null;
}

export interface UpdateBarrierStatus {
  readonly raised: boolean;
  readonly barrier: UpdateBarrier | null;
  /** Raised, nothing still starting through the gate, and every thread at a safe point. */
  readonly paused: boolean;
  /** Work the gate let in before it closed that is still starting (outbox claims, launches). */
  readonly startingWork: number;
  readonly notPaused: ReadonlyArray<NotPausedThread>;
}

type BarrierProjection = Pick<
  ProjectionStore.ProjectionRuntimeRecoveryState,
  "thread" | "runs" | "runtimeRequests" | "providerThreads" | "turnItems"
>;
type TurnItem = BarrierProjection["turnItems"][number];

// Kept by a stop as session work: a stop kills these. Text, plans and reasoning are model output.
const SESSION_WORK_TYPES = new Set<TurnItem["type"]>([
  "command_execution",
  "dynamic_tool",
  "subagent",
  "file_change",
  "file_search",
  "web_search",
  "compaction",
]);
// These outlive their turn (a build left running), so they count whatever the run does.
const BACKGROUND_TYPES = new Set<TurnItem["type"]>([
  "command_execution",
  "dynamic_tool",
  "subagent",
]);

const iso = (time: DateTime.Utc | null | undefined) =>
  time === null || time === undefined ? null : DateTime.formatIso(time);

/**
 * Work that is not the thread's own session's: a delegated child is judged on its own thread (or
 * runs on a linked machine, which a stop here does not touch), and a wait or a persistent tool is
 * asked again after the restart.
 */
const survivesStop = (item: TurnItem) => {
  if (item.type === "subagent") return item.origin === "app_owned";
  if (item.type !== "dynamic_tool") return false;
  if (Predicate.isObject(item.input) && Reflect.get(item.input, "persistent") === true) return true;
  const tool = resolveT3McpToolId(item.toolName);
  return (
    tool === "t3_thread_wait" ||
    (tool === "delegate_task" &&
      Predicate.isObject(item.input) &&
      Reflect.get(item.input, "mode") === "wait")
  );
};

type BarrierProviderThread = BarrierProjection["providerThreads"][number];

/**
 * A thread's provider session whose next tool call waits at the barrier before it starts: Claude's
 * PreToolUse hook (cleanPauseGate.ts), and Codex's once it has reached T3 (codexSafePoint.ts).
 * Antigravity and the other providers have none T3 can give a session.
 */
const holdsAtSafePoint = (providerThread: BarrierProviderThread | undefined, threadId: string) =>
  providerThread?.driver === "claudeAgent" ||
  (providerThread?.driver === "codex" && codexHasSafePoint(threadId));

/**
 * Why a stop now would cut this thread's work, or null at a safe point: nothing starts or runs, and
 * a live turn's next call `holds` or is held before it starts (`heldNativeIds`). An open question or
 * approval is asked again after the restart; `asksBlock`: for a caller that holds no answer back.
 */
export function whyNotPaused(
  projection: BarrierProjection,
  heldNativeIds: ReadonlySet<string> = new Set(),
  holds: (
    providerThread: BarrierProviderThread | undefined,
    threadId: string,
  ) => boolean = holdsAtSafePoint,
  asksBlock = false,
): { readonly why: string; readonly since: string | null } | null {
  const runs = projection.runs.filter((run) => run.status !== "rolled_back");
  const starting = runs.find((run) => run.status === "preparing" || run.status === "starting");
  if (starting !== undefined) return { why: "turn starting", since: iso(starting.requestedAt) };
  const requests = projection.runtimeRequests.filter((entry) => entry.status === "pending");
  const request = requests[0];
  if (request !== undefined && asksBlock) {
    return { why: "waiting for an approval or answer", since: iso(request.createdAt) };
  }
  const liveRunIds = new Set(
    runs
      .filter((run) => run.status === "running" || run.status === "waiting")
      .map((run) => String(run.id)),
  );
  const rolledBack = new Set(
    projection.runs.filter((run) => run.status === "rolled_back").map((run) => String(run.id)),
  );
  // A call whose approval or answer is still open has not started. The barrier holds the answer too.
  const asking = new Set(requests.map((entry) => entry.nativeRequestRef?.nativeId));
  const working = projection.turnItems.filter(
    (item) =>
      SESSION_WORK_TYPES.has(item.type) &&
      isOrchestrationV2WorkActive(item.status) &&
      !(item.runId != null && rolledBack.has(String(item.runId))) &&
      (BACKGROUND_TYPES.has(item.type) ||
        (item.runId != null && liveRunIds.has(String(item.runId)))) &&
      !survivesStop(item) &&
      !heldNativeIds.has(item.nativeItemRef?.nativeId ?? "") &&
      !(item.nativeItemRef != null && asking.has(item.nativeItemRef.nativeId)),
  );
  const itemIds = new Set(
    projection.turnItems.flatMap((item) => [String(item.id), item.nativeItemRef?.nativeId ?? ""]),
  );
  // Every provider thread's roster: an older session's build still runs after a hand-off.
  const roster = projection.providerThreads.flatMap((providerThread) =>
    (providerThread.pendingBackgroundTasks ?? []).filter(
      (task) =>
        !itemIds.has(task.taskId) &&
        !(task.itemId !== undefined && itemIds.has(String(task.itemId))) &&
        !(task.kind === "subagent" && task.childThreadId !== undefined),
    ),
  );
  const count = working.length + roster.length;
  if (count === 0) {
    const unheld = runs
      .filter((run) => liveRunIds.has(String(run.id)))
      .map((run) => ({
        run,
        providerThread: projection.providerThreads.find(
          (candidate) => candidate.id === run.providerThreadId,
        ),
      }))
      .find(({ providerThread }) => !holds(providerThread, String(projection.thread.id)));
    if (unheld === undefined) return null;
    const provider = unheld.providerThread?.driver ?? "its provider";
    return {
      why: `turn running: ${provider} has no safe-point hook, so it pauses only when its turn ends`,
      since: iso(unheld.run.startedAt ?? unheld.run.requestedAt),
    };
  }
  const more = count > 1 ? ` (+${count - 1} more)` : "";
  const first = working[0];
  if (first !== undefined) {
    const label = first.title?.trim() || first.type.replace(/_/g, " ");
    const kind =
      first.runId != null && liveRunIds.has(String(first.runId)) ? "tool call" : "background work";
    const since = working
      .map((item) => item.startedAt)
      .filter(Predicate.isNotNull)
      .reduce<DateTime.Utc | null>(
        (oldest, time) => (oldest === null || DateTime.isLessThan(time, oldest) ? time : oldest),
        null,
      );
    return { why: `${kind} running: ${label}${more}`, since: iso(since) };
  }
  const task = roster[0]!;
  return {
    why: `background work running: ${task.description ?? task.command ?? task.taskId}${more}`,
    since: null,
  };
}

function barrierStatus(input: {
  readonly barrier: UpdateBarrier | undefined;
  readonly startingWork: number;
  readonly notPaused: ReadonlyArray<NotPausedThread>;
}): UpdateBarrierStatus {
  const raised = input.barrier !== undefined;
  return {
    raised,
    barrier: input.barrier ?? null,
    paused: raised && input.startingWork === 0 && input.notPaused.length === 0,
    startingWork: input.startingWork,
    notPaused: input.notPaused,
  };
}

export type RaiseAnswer =
  | { readonly state: "raised"; readonly alreadyRaised: boolean; readonly barrier: UpdateBarrier }
  | { readonly state: "refused"; readonly reason: string };
/** What became of a run the status saw live while the barrier was up. */
export interface ResumedRun extends BarrierRun {
  /** `continues`: its restart continuation starts now (or already ran). `running`: no stop cut it.
   * `ended`: it ended by itself. `not-continued`: the stop cut it and nothing continues it. */
  readonly outcome: "continues" | "running" | "ended" | "not-continued";
  readonly why?: string;
}

export type LiftAnswer =
  | {
      readonly state: "lifted";
      /** Runs saved while work was held: they start now (or once the update commits). */
      readonly heldRuns: ReadonlyArray<string>;
      readonly runs: ReadonlyArray<ResumedRun>;
    }
  | { readonly state: "none" }
  | { readonly state: "refused"; readonly reason: string };

const LIVE_RUN_STATUSES = new Set(["preparing", "starting", "running", "waiting"]);

/** The resume check for one run, from its restart continuation (if one was saved) and its status. */
function resumedRun(
  run: BarrierRun,
  continuation: EffectOutbox.OrchestrationEffectStatusV2 | undefined,
  status: string | undefined,
): ResumedRun {
  if (continuation === "pending" || continuation === "running" || continuation === "succeeded") {
    return { ...run, outcome: "continues" };
  }
  if (continuation !== undefined) {
    return { ...run, outcome: "not-continued", why: `its restart continuation ${continuation}` };
  }
  if (status === undefined) return { ...run, outcome: "not-continued", why: "run not found" };
  if (LIVE_RUN_STATUSES.has(status)) return { ...run, outcome: "running" };
  if (status === "completed") return { ...run, outcome: "ended" };
  return {
    ...run,
    outcome: "not-continued",
    why: `${status} and no continuation was saved (continuing after an update is off for its project, or its turn could not resume in the same session)`,
  };
}

/**
 * Each thread with work a stop now would cut (`whyNotPaused`), and its live runs. `holds`: whose next
 * call waits, which only the barrier gives; a caller without one (the machine drain) passes its own.
 */
export const readThreadsAtStop = Effect.fn("fork.updateBarrier.readThreadsAtStop")(function* (
  projections: Pick<
    ProjectionStore.ProjectionStoreV2["Service"],
    "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
  >,
  holds: Parameters<typeof whyNotPaused>[2] = holdsAtSafePoint,
  asksBlock = false,
) {
  const threadIds = yield* projections.getRecoveryThreadIds("runtime");
  const { nativeIds } = heldAtUpdateBarrier();
  return yield* Effect.forEach(
    threadIds,
    (threadId) =>
      projections.getRuntimeRecoveryProjection(threadId).pipe(
        Effect.map((projection) => {
          const why = whyNotPaused(projection, nativeIds, holds, asksBlock);
          return {
            notPaused:
              why === null
                ? []
                : [{ threadId: String(threadId), title: projection.thread.title, ...why }],
            live: projection.runs
              .filter((run) => LIVE_RUN_STATUSES.has(run.status))
              .map((run) => ({ threadId: String(threadId), runId: String(run.id) })),
          };
        }),
      ),
    { concurrency: 2 },
  );
});

export class UpdateBarrierService extends Context.Service<
  UpdateBarrierService,
  {
    readonly raise: (input: {
      readonly by: string;
      readonly targetVersion: string;
    }) => Effect.Effect<RaiseAnswer>;
    /** Fails when thread state cannot be read: a reader must never take that for paused. */
    readonly status: Effect.Effect<UpdateBarrierStatus, ProjectionStore.ProjectionStoreV2Error>;
    readonly lift: Effect.Effect<LiftAnswer>;
  }
>()("t3/fork/updateBarrier/UpdateBarrierService") {}

export const makeUpdateBarrier = (deps: {
  readonly gate: WorkAdmissionGate;
  readonly projections: Pick<
    ProjectionStore.ProjectionStoreV2["Service"],
    "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
  >;
  readonly outbox: Pick<EffectOutbox.EffectOutboxV2["Service"], "get">;
}) => {
  const { gate, projections, outbox } = deps;
  const raise = Effect.fn("fork.updateBarrier.raise")(function* (input: {
    readonly by: string;
    readonly targetVersion: string;
  }) {
    // A gate that some consumer does not use would let that work start and be cut by the stop.
    const missing = gate.enforced ? yield* gate.missingConsumers : ["shared gate"];
    if (missing.length > 0) {
      return {
        state: "refused",
        reason: `new work cannot be held: ${missing.join(", ")} not using the work gate`,
      } satisfies RaiseAnswer;
    }
    return yield* gate.raiseBarrier(input).pipe(
      Effect.tap(({ raised, barrier, inFlight }) =>
        raised
          ? Effect.logInfo("Update barrier raised: new work waits until it is lifted.", {
              ...barrier,
              startingWork: inFlight,
            })
          : Effect.void,
      ),
      Effect.map(({ raised, barrier }): RaiseAnswer => ({
        state: "raised",
        alreadyRaised: !raised,
        barrier,
      })),
      Effect.catchTags({
        UpdateHoldMarkerError: (error) =>
          Effect.succeed<RaiseAnswer>({ state: "refused", reason: error.reason }),
      }),
    );
  });
  const status = Effect.gen(function* () {
    const barrier = yield* gate.barrier;
    const startingWork = yield* gate.inFlight;
    const threads = yield* readThreadsAtStop(projections);
    // The runs a stop now would cut: the lift's resume check reports on each.
    if (barrier !== undefined) {
      yield* gate.noteBarrierRuns(threads.flatMap((thread) => thread.live)).pipe(
        Effect.catchTags({
          UpdateHoldMarkerError: (error) =>
            Effect.logWarning("The update barrier could not record its live runs.", {
              reason: error.reason,
            }),
        }),
      );
    }
    return barrierStatus({
      barrier: (yield* gate.barrier) ?? barrier,
      startingWork,
      notPaused: threads.flatMap((thread) => thread.notPaused),
    });
  }).pipe(Effect.withSpan("fork.updateBarrier.status"));
  /** Read before the gate opens, so a continuation still reads as saved, not as started. */
  const resumeCheck = (runs: ReadonlyArray<BarrierRun>) =>
    Effect.forEach(
      runs,
      (run) =>
        Effect.gen(function* () {
          const continuation = yield* outbox.get(`effect:restart-continuation:${run.runId}`);
          const projection = yield* projections.getRuntimeRecoveryProjection(
            ThreadId.make(run.threadId),
          );
          return resumedRun(
            run,
            Option.getOrUndefined(continuation)?.status,
            projection.runs.find((candidate) => String(candidate.id) === run.runId)?.status,
          );
        }).pipe(
          Effect.catchCause(() =>
            Effect.succeed<ResumedRun>({
              ...run,
              outcome: "not-continued",
              why: "its state could not be read",
            }),
          ),
        ),
      { concurrency: 2 },
    );
  const lift = Effect.gen(function* () {
    const runs = yield* resumeCheck((yield* gate.barrier)?.runs ?? []);
    const lifted = yield* gate.liftBarrier;
    if (!lifted.lifted) return { state: "none" } satisfies LiftAnswer;
    const answer: LiftAnswer = { state: "lifted", heldRuns: lifted.heldRuns, runs };
    yield* Effect.logInfo("Update barrier lifted: held work and continuations start.", {
      ...lifted.barrier,
      heldRuns: lifted.heldRuns.length,
      runs,
    });
    return answer;
  }).pipe(
    Effect.catchTags({
      UpdateHoldMarkerError: (error) =>
        Effect.succeed<LiftAnswer>({ state: "refused", reason: error.reason }),
    }),
    Effect.withSpan("fork.updateBarrier.lift"),
  );
  return UpdateBarrierService.of({ raise, status, lift });
};

export const layer = Layer.effect(
  UpdateBarrierService,
  Effect.gen(function* () {
    return makeUpdateBarrier({
      gate: yield* WorkAdmission,
      projections: yield* ProjectionStore.ProjectionStoreV2,
      outbox: yield* EffectOutbox.EffectOutboxV2,
    });
  }),
);

/** Claude and Codex tool calls wait at their safe point while the barrier is up (cleanPauseGate.ts). */
export const layerSafePoint = Layer.effectDiscard(
  Effect.gen(function* () {
    const gate = yield* WorkAdmission;
    const run = Effect.runPromiseWith(yield* Effect.context<never>());
    yield* registerUpdateBarrierWait((signal) => run(gate.waitForBarrierLift, { signal }));
  }),
);

export const json = (body: unknown, status: number) =>
  HttpServerResponse.jsonUnsafe(body, { status, headers: { "cache-control": "no-store" } });
const RaiseBody = Schema.Struct({
  by: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(200)),
  targetVersion: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(100)),
});
const decodeRaiseBody = Schema.decodeUnknownOption(RaiseBody);

/**
 * Only a local program holding the token: anyone else on or off this machine gets the plain 404
 * (no proxy, browser or remote caller learns the route is here), a local one without it a 401.
 */
export const handleLocalWithToken = Effect.fn("fork.updateBarrier.handle")(function* <R>(
  name: string,
  readToken: Effect.Effect<string, ServerSecretStore.SecretStoreError>,
  answer: Effect.Effect<HttpServerResponse.HttpServerResponse, never, R>,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  if (!isLocalProbeRequest(request.peerAddress, request.headers)) {
    return HttpServerResponse.text("Not Found", { status: 404 });
  }
  const token = yield* readToken.pipe(Effect.option);
  if (token._tag === "None") {
    return json({ error: `the ${name} token could not be read` }, 503);
  }
  const sent = /^Bearer (\S+)$/.exec(request.headers.authorization ?? "")?.[1];
  if (sent === undefined || !timingSafeEqualBase64Url(sent, token.value)) {
    return json({ error: `${name} token missing or wrong` }, 401);
  }
  return yield* answer;
});

/** GET status, POST raise `{by, targetVersion}`, POST lift. */
export const layerRoute = Layer.unwrap(
  Effect.gen(function* () {
    const barrier = yield* UpdateBarrierService;
    const secrets = yield* ServerSecretStore.ServerSecretStore;
    // Made at start so a caller finds it; read again per request, so a failure refuses only that.
    const readToken = secrets
      .getOrCreateRandom(UPDATE_BARRIER_TOKEN_SECRET, 32)
      .pipe(Effect.map(Base64Url.encode));
    yield* readToken.pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("the update barrier token could not be made", { cause }),
      ),
    );
    const status = barrier.status.pipe(
      Effect.map((current) => json(current, 200)),
      Effect.catchCause((cause) =>
        Effect.logWarning("update barrier could not read thread state", { cause }).pipe(
          Effect.as(json({ error: "thread state could not be read" }, 503)),
        ),
      ),
    );
    const raise = Effect.gen(function* () {
      const request = yield* HttpServerRequest.HttpServerRequest;
      const body = decodeRaiseBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
      if (body._tag === "None") {
        return json({ error: "body must be {by, targetVersion}, non-empty strings" }, 400);
      }
      const answer = yield* barrier.raise(body.value);
      return json(answer, answer.state === "raised" ? 200 : 409);
    });
    const lift = barrier.lift.pipe(
      Effect.map((answer) => json(answer, answer.state === "refused" ? 409 : 200)),
    );
    const handleBarrier = <R>(
      answer: Effect.Effect<HttpServerResponse.HttpServerResponse, never, R>,
    ) => handleLocalWithToken("update barrier", readToken, answer);
    return Layer.mergeAll(
      HttpRouter.add("GET", UPDATE_BARRIER_PATH, handleBarrier(status)),
      HttpRouter.add("POST", UPDATE_BARRIER_RAISE_PATH, handleBarrier(raise)),
      HttpRouter.add("POST", UPDATE_BARRIER_LIFT_PATH, handleBarrier(lift)),
    );
  }),
);
