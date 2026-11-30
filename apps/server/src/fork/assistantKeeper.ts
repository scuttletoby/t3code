/**
 * Fork (assistant): runs the keeper's steps (assistantKeep.ts) on the server's own services:
 * at start, after each settings change, and every few minutes, so a thread lost another way (its
 * project deleted, a restored database without it) is made again. One run at a time. A failed run
 * is logged and the next trigger tries again. Wired in forkLayers.ts (`layerRuntimeServices`).
 */
import {
  CommandId,
  DEFAULT_PROVIDER_INTERACTION_MODE,
  DEFAULT_RUNTIME_MODE,
  type ThreadId,
} from "@t3tools/contracts";
import { Duration, Effect, Layer, Stream } from "effect";
import * as Clock from "effect/Clock";
import * as Semaphore from "effect/Semaphore";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ManagedProjectFolders from "../project/ManagedProjectFolders.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import {
  ASSISTANT_THREAD_TITLE,
  AssistantKeeperError,
  AssistantKeeperSave,
  assistantModelSelection,
  ensureAssistant,
} from "./assistantKeep.ts";

/** How often the keeper looks again without a settings change. */
const RECHECK = Duration.minutes(5);

/** Runs are one at a time, so the time and a count never repeat a command id. */
let sent = 0;
/**
 * Never reused: a replayed create would answer for a thread deleted since. The thread id is what
 * is fixed; a create on a used id is refused (`OrchestratorThreadAlreadyExistsError`).
 */
const commandId = (step: string, threadId: ThreadId) =>
  Effect.map(Clock.currentTimeMillis, (now) =>
    CommandId.make(`server:assistant-keeper:${step}:${threadId}:${now}:${++sent}`),
  );

/** A step's failure as the keeper's own error, with what went wrong. */
const failed =
  (step: string) =>
  <A, E, R>(effect: Effect.Effect<A, E, R>) =>
    Effect.mapError(effect, (error) => new AssistantKeeperError({ step, detail: String(error) }));

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const folders = yield* ManagedProjectFolders.ManagedProjectFolders;
    const registry = yield* ProviderRegistry.ProviderRegistry;
    // Taken before the first run, so no change between the two goes unseen.
    const changes = yield* settings.subscribeChanges;
    const lock = yield* Semaphore.make(1);

    const run = ensureAssistant({
      settings: settings.getSettings.pipe(failed("read settings")),
      save: (patch, keeper) =>
        settings
          .updateSettings(patch)
          .pipe(
            Effect.provideService(AssistantKeeperSave, keeper),
            Effect.asVoid,
            failed("save settings"),
          ),
      thread: (threadId) => threads.getThreadShell(threadId).pipe(failed("read thread")),
      scratchProject: folders.ensureScratchProject.pipe(
        Effect.map((scratch) => scratch.projectId),
        failed("scratch project"),
      ),
      modelSelection: registry.getProviders.pipe(Effect.map(assistantModelSelection)),
      create: (threadId, projectId, modelSelection) =>
        Effect.flatMap(commandId("create", threadId), (id) =>
          threads.dispatch({
            type: "thread.create",
            createdBy: "system",
            creationSource: "server",
            commandId: id,
            threadId,
            projectId,
            title: ASSISTANT_THREAD_TITLE,
            titleRenamed: true,
            modelSelection,
            runtimeMode: DEFAULT_RUNTIME_MODE,
            interactionMode: DEFAULT_PROVIDER_INTERACTION_MODE,
            branch: null,
            worktreePath: null,
          }),
        ).pipe(
          Effect.as("made" as const),
          Effect.catchTag("OrchestratorThreadAlreadyExistsError", () =>
            Effect.succeed("used" as const),
          ),
          failed("create thread"),
        ),
      unarchive: (threadId) =>
        Effect.flatMap(commandId("unarchive", threadId), (id) =>
          threads.dispatch({ type: "thread.unarchive", commandId: id, threadId }),
        ).pipe(Effect.asVoid, failed("unarchive thread")),
    }).pipe(
      Effect.tap((outcome) =>
        outcome._tag === "Off" || outcome._tag === "Kept"
          ? Effect.void
          : Effect.logInfo("Assistant keeper", outcome),
      ),
      Effect.catch((error) => Effect.logWarning("Assistant keeper run failed", error)),
      lock.withPermits(1),
    );

    yield* Stream.make(undefined).pipe(
      Stream.concat(changes),
      Stream.merge(Stream.tick(RECHECK)),
      Stream.runForEach(() => run),
      Effect.forkScoped,
    );
  }).pipe(Effect.withSpan("AssistantKeeper.make")),
);
