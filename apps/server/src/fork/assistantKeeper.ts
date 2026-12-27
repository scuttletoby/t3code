/**
 * Fork (assistant): runs the keeper's steps (assistantKeep.ts) on the server's own services at
 * start, on settings or provider readiness changes and every few minutes. Runs are serialized.
 * Failures are logged and the next trigger tries again. Wired in forkLayers.ts (`layerRuntimeServices`).
 */
import { CommandId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  DEFAULT_PROVIDER_INTERACTION_MODE,
  DEFAULT_RUNTIME_MODE,
} from "@t3tools/contracts/providerPolicy";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";
import * as Clock from "effect/Clock";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ManagedProjectFolders from "../project/ManagedProjectFolders.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import {
  ASSISTANT_THREAD_TITLE,
  AssistantKeeperError,
  AssistantKeeperRetire,
  AssistantKeeperSave,
  assistantCommandProblem,
  assistantModelSelection,
  ensureAssistant,
} from "./assistantKeep.ts";
import { holdAutoSettle } from "./ownCommandSettleHold.ts";
import { ThreadRoleTargets } from "./threadRoleTargets.ts";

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

const isThreadNotFound = Schema.is(ProjectionStore.ProjectionStoreThreadNotFoundError);

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const folders = yield* ManagedProjectFolders.ManagedProjectFolders;
    const registry = yield* ProviderRegistry.ProviderRegistry;
    const roleTargets = yield* ThreadRoleTargets;
    const environmentId = yield* (yield* ServerEnvironment.ServerEnvironment).getEnvironmentId;
    // Taken before the first run, so no change between the two goes unseen.
    const changes = yield* settings.subscribeChanges;
    // A provider can finish setup without a settings change. Ignore routine catalog and usage
    // refreshes while at least one usable account remains available.
    const providerReady = (yield* registry.subscribeChanges).pipe(
      Stream.map((providers) => assistantModelSelection(providers) !== null),
      Stream.changes,
      Stream.filter((ready) => ready),
    );
    const lock = yield* Semaphore.make(1);

    const run = ensureAssistant({
      settings: settings.getSettings.pipe(failed("read settings")),
      environmentId,
      save: (patch, keeper) =>
        settings
          .updateSettings(patch)
          .pipe(
            Effect.provideService(AssistantKeeperSave, keeper),
            Effect.provideService(ThreadRoleTargets, roleTargets),
            Effect.asVoid,
            failed("save settings"),
          ),
      // `getThreadRecords(id, [])` reads the canonical thread row including deleted tombstones
      // (so deleted fixed ids are skipped without writing a pick) and settlement fields.
      thread: (threadId) =>
        threads.getThreadRecords(threadId, []).pipe(
          Effect.map(({ thread }) => thread),
          Effect.catchIf(
            (error) =>
              error._tag === "OrchestratorProjectionError" && isThreadNotFound(error.cause),
            () => Effect.succeed(null),
          ),
          failed("read thread"),
        ),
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
          Effect.catchTags({
            OrchestratorThreadAlreadyExistsError: () => Effect.succeed("used" as const),
          }),
          failed("create thread"),
        ),
      unarchive: (threadId) =>
        Effect.flatMap(commandId("unarchive", threadId), (id) =>
          threads.dispatch({ type: "thread.unarchive", commandId: id, threadId }),
        ).pipe(Effect.asVoid, failed("unarchive thread")),
      archive: (threadId) =>
        Effect.flatMap(commandId("archive", threadId), (id) =>
          threads.dispatch({ type: "thread.archive", commandId: id, threadId }),
        ).pipe(
          Effect.provideService(AssistantKeeperRetire, true),
          Effect.asVoid,
          failed("archive retired thread"),
        ),
      unsettle: (threadId) =>
        Effect.flatMap(commandId("unsettle", threadId), (id) =>
          threads.dispatch({
            type: "thread.unsettle",
            commandId: id,
            threadId,
            reason: "user",
          }),
        ).pipe(Effect.asVoid, failed("unsettle thread")),
    }).pipe(
      Effect.tap((outcome) =>
        outcome._tag === "Off" || outcome._tag === "Kept" || outcome._tag === "Elsewhere"
          ? Effect.void
          : Effect.logInfo("Assistant keeper", outcome),
      ),
      Effect.catch((error) => Effect.logWarning("Assistant keeper run failed", error)),
      lock.withPermits(1),
    );

    yield* Stream.make(undefined).pipe(
      Stream.concat(Stream.merge(changes, providerReady)),
      Stream.merge(Stream.tick(RECHECK)),
      Stream.runForEach(() => run),
      Effect.forkScoped,
    );
  }).pipe(Effect.withSpan("AssistantKeeper.make")),
);

/**
 * Upstream's orchestrator for the runtime's workers, except that `thread.auto-settle` on the kept
 * assistant is skipped (reports nothing stored), so automatic settlement after idle days never
 * settles it while `assistant.enabled` is on. Unreadable settings pass through (fail open).
 */
export const skipAutoSettleOfKeptAssistant = (
  orchestrator: Orchestrator.OrchestratorV2["Service"],
  serverSettings: ServerSettingsService["Service"],
): Orchestrator.OrchestratorV2["Service"] => ({
  ...orchestrator,
  dispatch: (command) =>
    command.type === "thread.auto-settle"
      ? serverSettings.getSettings.pipe(
          Effect.option,
          Effect.flatMap((settings) =>
            Option.isSome(settings) &&
            assistantCommandProblem(command, settings.value) !== undefined
              ? Effect.succeed({ sequence: 0, storedEvents: [] })
              : orchestrator.dispatch(command),
          ),
        )
      : orchestrator.dispatch(command),
});

/**
 * Wired in `ForkLayers.handoffThreadsSkipIdleCompaction` for `layerThreadSettlementWorker`. Also
 * holds a settle that would end the agent's own background command (ownCommandSettleHold.ts).
 */
export const skipAutoSettleLayer = Layer.effect(
  Orchestrator.OrchestratorV2,
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const settings = yield* ServerSettingsService;
    return skipAutoSettleOfKeptAssistant(holdAutoSettle(orchestrator), settings);
  }),
);
