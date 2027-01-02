/**
 * Fork: a provider continuation into an idle thread takes an agent slot, asked off upstream's queue
 * (never inside `dispatchIfCurrent`, which holds the adapter's lock), each request in its own fiber
 * and place in the gate's line. The slot is held until upstream's dispatch of it ends.
 */
import type { ProviderInstanceId, ThreadId } from "@t3tools/contracts";
import * as ProviderContinuationRequests from "@t3tools/provider-core/server/ProviderContinuationRequests";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Queue from "effect/Queue";
import type * as Scope from "effect/Scope";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { admitSend, leaveLine, reasonHere } from "./agentSlotRoutes.ts";

/**
 * Where a parent's finished results wait in the gate's line, by its thread: while one is there, a
 * result is on its way and not lost (supervise/Supervisor.ts).
 */
const resultPlace = (threadId: ThreadId) => `continuation:result:${encodeURIComponent(threadId)}:`;

/** Whether a result of `threadId`'s children waits for an agent slot to wake it. */
export const resultWaitsForSlot = (line: ReadonlyArray<string>, threadId: ThreadId): boolean =>
  line.some((key) => key.startsWith(resultPlace(threadId)));

type Request = ProviderContinuationRequests.ProviderContinuationRequest;
interface Requests {
  readonly offer: (request: Request) => Effect.Effect<void>;
  readonly take: Effect.Effect<Request>;
}

/** As a wait's wake-up. */
export const CONTINUATION_SLOT_RETRY = Duration.seconds(5);

/** `null`: no such thread, or it is gone. */
export type ContinuationThread = { readonly instanceId: ProviderInstanceId } | null;

/**
 * The request holding its slot (`end`) until upstream's dispatch of it ends, whichever way, so a
 * run that waits behind its thread's earlier dispatch still has it. One never dispatched frees it
 * at the gate's dispatch limit.
 */
const holdingSlot = (
  request: Request,
  end: (childThreadId: ThreadId | null) => Effect.Effect<void>,
): Request => {
  const dispatchIfCurrent = request.dispatchIfCurrent;
  const clearIfCurrent = request.clearIfCurrent;
  const ended = end(request.threadId);
  return {
    ...request,
    dispatchIfCurrent: <A, E, R>(effect: Effect.Effect<A, E, R>) =>
      (dispatchIfCurrent === undefined ? Effect.asSome(effect) : dispatchIfCurrent(effect)).pipe(
        Effect.ensuring(ended),
      ),
    ...(clearIfCurrent === undefined
      ? {}
      : { clearIfCurrent: () => clearIfCurrent().pipe(Effect.ensuring(ended)) }),
  };
};

type Wake = Pick<Request, "threadId"> & Partial<Pick<Request, "providerThreadId">>;

const waitForSlot = <E>(
  gate: Option.Option<SlotGate.SlotGate["Service"]>,
  threadOf: (threadId: ThreadId) => Effect.Effect<ContinuationThread, E>,
) => {
  /** The slot to release after dispatch, or why this thread still waits. */
  const ask = Effect.fn("ContinuationSlot.ask")(function* (
    request: Wake,
    place: SlotGate.SlotPlace,
  ) {
    const thread = yield* threadOf(request.threadId).pipe(
      Effect.orElseSucceed(() => "unreadable" as const),
    );
    if (thread === "unreadable") return "the thread could not be read to check for a slot";
    if (thread === null) return undefined;
    const slot = yield* admitSend(gate, {
      callerThreadId: request.threadId,
      threadId: request.threadId,
      instanceId: thread.instanceId,
      keepsHeld: true,
      place,
      endsItself: true,
    });
    return slot.type === "refuse" ? reasonHere(slot.refusal) : slot.end;
  });

  /** One request, until it may go: asked again every `CONTINUATION_SLOT_RETRY`, logged once. */
  return Effect.fn("ContinuationSlot.untilSlot")(
    function* (request: Wake, place: SlotGate.SlotPlace) {
      let logged = false;
      while (true) {
        const answer = yield* ask(request, place);
        if (typeof answer !== "string") return answer;
        if (!logged) {
          logged = true;
          yield* Effect.logInfo("provider continuation waits for an agent slot", {
            threadId: request.threadId,
            providerThreadId: request.providerThreadId,
            detail: answer,
          });
        }
        yield* Effect.sleep(CONTINUATION_SLOT_RETRY);
      }
    },
    // Stopped while it waits (the server stops): nothing is sent later, and its place goes.
    (effect, _request: Wake, place: SlotGate.SlotPlace) =>
      Effect.ensuring(effect, leaveLine(gate, [place.key])),
  );
};

/**
 * `take` hands out a request into an idle thread only with a slot; delegated results are gated in
 * `ContinuationSlot.dispatch` after coalescing, and gone threads pass straight to upstream. Each
 * ask runs in its own fiber so a slow count never blocks upstream's queue.
 */
export const gateContinuations = <E>(
  requests: Requests,
  gate: Option.Option<SlotGate.SlotGate["Service"]>,
  threadOf: (threadId: ThreadId) => Effect.Effect<ContinuationThread, E>,
  scope: Scope.Scope,
): Effect.Effect<Requests> => {
  if (Option.isNone(gate)) return Effect.succeed(requests);
  let places = 0;

  const untilSlot = waitForSlot(gate, threadOf);
  return Effect.gen(function* () {
    const ready = yield* Queue.unbounded<Request>();
    // Upstream's queue is only read here, and never waits on an ask.
    const handOut = (request: Request): Effect.Effect<void> =>
      request.delegatedCompletion !== undefined
        ? Effect.asVoid(Queue.offer(ready, request))
        : Effect.asVoid(
            Effect.forkIn(
              untilSlot(request, { key: `continuation:${places++}` }).pipe(
                Effect.flatMap((end) =>
                  Queue.offer(ready, end === undefined ? request : holdingSlot(request, end)),
                ),
              ),
              scope,
            ),
          );
    yield* requests.take.pipe(Effect.flatMap(handOut), Effect.forever, Effect.forkIn(scope));
    return { offer: requests.offer, take: Queue.take(ready) };
  });
};

/** The queue the adapters offer to (memoized by reference), gated for upstream's worker only. */
export const layerOver = Layer.effectContext(
  Effect.gen(function* () {
    const requests = yield* ProviderContinuationRequests.ProviderContinuationRequests;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const gate = (yield* SlotGate.Replay)
      ? Option.none()
      : yield* Effect.serviceOption(SlotGate.SlotGate);
    const threadOf = (threadId: ThreadId) =>
      threads
        .getThreadShell(threadId)
        .pipe(
          Effect.map((shell) =>
            shell === null || shell.deletedAt !== null || shell.archivedAt !== null
              ? null
              : { instanceId: shell.modelSelection.instanceId },
          ),
        );
    const queue = yield* gateContinuations(requests, gate, threadOf, yield* Effect.scope);
    // Only the worker sees this dispatch wrapper. Delegated results skip dispatchIfCurrent and
    // wake an idle parent here (after coalescing and retry delays), so they take a slot through
    // the same gate instead of starting past the limit or another thread's held slot.
    const untilSlot = waitForSlot(gate, threadOf);
    const worker = ThreadManagement.ThreadManagementService.of({
      ...threads,
      dispatch: Effect.fn("ContinuationSlot.dispatch")((command) => {
        if (
          Option.isNone(gate) ||
          command.type !== "message.dispatch" ||
          !command.delegatedCompletion
        )
          return threads.dispatch(command);
        return Effect.acquireUseRelease(
          Effect.interruptible(
            untilSlot(command, { key: `${resultPlace(command.threadId)}${command.commandId}` }),
          ),
          () => threads.dispatch(command),
          (end) => (end === undefined ? Effect.void : end(command.threadId)),
        );
      }),
    });
    return Context.make(ProviderContinuationRequests.ProviderContinuationRequests, queue).pipe(
      Context.add(ThreadManagement.ThreadManagementService, worker),
    );
  }),
);

/** As `WaitWorker.continuationSlot` in runtimeLayer.ts, over the server's one gate. */
export const layer = layerOver.pipe(Layer.provide(SlotGate.layer));
