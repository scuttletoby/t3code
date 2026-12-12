/**
 * Fork (issue 808): an open owner question whose thread has ended (deleted or archived) is
 * withdrawn, so it does not wait for an answer for good. Each such thread event withdraws its
 * thread's open records; a sweep at start catches the ends the server missed while it was down.
 */
import type { OrchestrationV2DomainEvent, ThreadId } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { ServerConfig } from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";

/** What the sweep reads of a thread: null when the store does not have it. */
export type ThreadEndShell = {
  readonly archivedAt: unknown;
  readonly deletedAt: unknown;
} | null;

const ENDING_EVENTS: ReadonlySet<string> = new Set(["thread.deleted", "thread.archived"]);

export const makeOwnerQuestionThreadEnd = <E>(deps: {
  readonly store: OwnerQuestionStore.OwnerQuestionStore["Service"];
  readonly readShell: (threadId: ThreadId) => Effect.Effect<ThreadEndShell, E>;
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
    if (!ENDING_EVENTS.has(event.type)) return;
    yield* withdrawOpen((threadId) => Effect.succeed(threadId === event.threadId));
  });
  // A thread the store does not have, or cannot read now, is not taken for ended: kept open.
  const sweep = withdrawOpen((threadId) =>
    deps.readShell(threadId).pipe(
      Effect.map(
        (shell) => shell !== null && (shell.archivedAt !== null || shell.deletedAt !== null),
      ),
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
