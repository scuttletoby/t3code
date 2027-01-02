/**
 * Fork (issue 3213): an alarm that waited in its thread's queue is looked at again just before it
 * starts a turn, and leaves the queue when its reason is gone. The orchestrator asks under the
 * thread's lock; the supervisor, which is built later, answers. Without an answer the alarm starts.
 */
import type { OrchestrationV2Run, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

/** The thread's queue waits for the answer, so a slow one counts as "not over". */
const ANSWER_LIMIT = Duration.seconds(5);

type Judge = (threadId: ThreadId, messageId: string) => Effect.Effect<boolean>;

export class QueuedAlarm extends Context.Service<
  QueuedAlarm,
  {
    /** Whether `messageId` is an alarm, or a result reminder, whose reason is gone. */
    readonly over: Judge;
    /** Set by the supervisor at its start. */
    readonly setJudge: (judge: Judge) => Effect.Effect<void>;
  }
>()("t3/fork/supervise/queuedAlarm") {}

export const layer = Layer.sync(QueuedAlarm, () => {
  let judge: Judge | undefined;
  return {
    over: Effect.fn("QueuedAlarm.over")(function* (threadId, messageId) {
      if (judge === undefined) return false;
      return yield* judge(threadId, messageId).pipe(
        Effect.timeoutOrElse({ duration: ANSWER_LIMIT, orElse: () => Effect.succeed(false) }),
        Effect.catchCause((cause) =>
          Effect.logWarning("supervisor: a queued alarm could not be checked", {
            threadId,
            messageId,
            cause,
          }).pipe(Effect.as(false)),
        ),
      );
    }),
    setJudge: Effect.fn("QueuedAlarm.setJudge")(function* (next) {
      yield* Effect.sync(() => void (judge = next));
    }),
  };
});

/** Whether the queued `run` is an alarm that is over. */
export const isOver = (
  alarms: Option.Option<QueuedAlarm["Service"]>,
  run: Pick<OrchestrationV2Run, "threadId" | "userMessageId">,
): Effect.Effect<boolean> =>
  Option.isNone(alarms)
    ? Effect.succeed(false)
    : alarms.value.over(run.threadId, run.userMessageId);
