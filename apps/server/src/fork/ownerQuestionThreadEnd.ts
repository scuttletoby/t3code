/**
 * Fork (issue 808): an open owner question whose thread is deleted is withdrawn, so it does not
 * wait for an answer for good. The delete event withdraws the thread's open records; a sweep at
 * start catches the deletes the server missed while it was down. An archived thread keeps its
 * questions: it can come back, and its card shows them again.
 */
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { ServerConfig } from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";

export const makeOwnerQuestionThreadEnd = <E>(deps: {
  readonly store: OwnerQuestionStore.OwnerQuestionStore["Service"];
  /** The thread, or null when it is deleted (as `getThreadShell` reads it); a failed read fails. */
  readonly readShell: (threadId: ThreadId) => Effect.Effect<object | null, E>;
}) => {
  const withdrawOpen = Effect.fn("OwnerQuestionThreadEnd.withdrawOpen")(function* (
    ended: (threadId: ThreadId) => Effect.Effect<boolean>,
  ) {
    const at = DateTime.formatIso(yield* DateTime.now);
    for (const record of yield* deps.store.listOpen) {
      if (yield* ended(record.threadId)) {
        yield* deps.store.withdraw(record.id, "thread_gone", at);
      }
    }
  });
  const onEvent = Effect.fn("OwnerQuestionThreadEnd.onEvent")(function* (
    event: Pick<OrchestrationV2DomainEvent, "type" | "threadId">,
  ) {
    if (event.type !== "thread.deleted") return;
    yield* withdrawOpen((threadId) => Effect.succeed(threadId === event.threadId));
  });
  // A thread that cannot be read now is not taken for deleted: its questions stay open.
  const sweep = withdrawOpen((threadId) =>
    deps.readShell(threadId).pipe(
      Effect.map((shell) => shell === null),
      Effect.orElseSucceed(() => false),
    ),
  ).pipe(Effect.withSpan("OwnerQuestionThreadEnd.sweep"));
  return { onEvent, sweep };
};

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const config = yield* ServerConfig;
    const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
    const worker = makeOwnerQuestionThreadEnd({ store, readShell: threads.getThreadShell });
    const warn = (what: string) =>
      Effect.catchCause((cause) => Effect.logWarning(`owner questions: ${what}`, { cause }));
    yield* forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        worker.onEvent(event).pipe(warn("withdrawing an ended thread's questions failed")),
      ),
    );
    yield* forkParked(worker.sweep.pipe(warn("the start sweep of ended threads failed")));
  }),
);
