import { describe, expect, it } from "@effect/vitest";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";
import * as WorkAdmission from "../workAdmission.ts";
import * as QueuedRunsAtReady from "./queuedRunsAtReady.ts";

const settle = Effect.repeat(Effect.yieldNow, { times: 30 });

describe("QueuedRunsAtReady.layer", () => {
  // One start of the server: the layer is built, then `ready` is published (or not).
  const boot = (options: { readonly heldFromBoot: boolean; readonly ready: boolean }) =>
    Effect.gen(function* () {
      const ready = yield* Deferred.make<void>();
      const asks: Array<"beforeReady" | "afterReady"> = [];
      yield* Effect.scoped(
        Effect.gen(function* () {
          yield* Layer.build(
            QueuedRunsAtReady.layer.pipe(
              Layer.provide(
                Layer.mergeAll(
                  Layer.mock(Orchestrator.OrchestratorV2)({
                    resumeQueuedRuns: Deferred.isDone(ready).pipe(
                      Effect.map((done) => {
                        asks.push(done ? "afterReady" : "beforeReady");
                        return 1;
                      }),
                    ),
                  }),
                  Layer.mock(ServerLifecycleEvents.ServerLifecycleEvents)({
                    awaitReady: Deferred.await(ready),
                  }),
                  Layer.succeed(WorkAdmission.WorkAdmission, {
                    heldFromBoot: options.heldFromBoot,
                  } as never),
                ),
              ),
            ),
          );
          yield* settle;
          if (options.ready) yield* Deferred.succeed(ready, undefined);
          yield* settle;
        }),
      );
      return asks;
    });

  it.effect("starts the unheld queues once, after ready, and never on a held start", () =>
    Effect.gen(function* () {
      expect(yield* boot({ heldFromBoot: false, ready: true })).toEqual(["afterReady"]);
      expect(yield* boot({ heldFromBoot: false, ready: false })).toEqual([]);
      expect(yield* boot({ heldFromBoot: true, ready: true })).toEqual([]);
    }),
  );
});
