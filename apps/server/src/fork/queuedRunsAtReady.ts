/**
 * Fork (issue 1499, server row S3): recovery holds the queues of threads that had work in flight,
 * but an unheld queue on an idle thread had nothing to start it (upstream's `resumeQueuedRuns` has
 * no production caller). This starts those once the server is ready.
 */
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import { forkParked } from "../serverActivation.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";
import * as WorkAdmission from "../workAdmission.ts";

/**
 * In `ForkLayers.layerRuntimeServices`. Ready comes after recovery and the update's held work, so a
 * held queue stays held (`canStartQueuedRun`). A held server (`serve --hold-work`) starts nothing.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const lifecycle = yield* ServerLifecycleEvents.ServerLifecycleEvents;
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* forkParked(
      lifecycle.awaitReady.pipe(
        Effect.andThen(orchestrator.resumeQueuedRuns),
        Effect.tap((threads) =>
          threads === 0
            ? Effect.void
            : Effect.logInfo("Started messages that stayed queued since the last stop", {
                threads,
              }),
        ),
        Effect.catch((cause) =>
          Effect.logWarning("Could not start the messages queued before this start", { cause }),
        ),
      ),
    );
  }),
);
