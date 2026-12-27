/**
 * Fork: a save of `accountThreadRules` also drops the rule of every thread that no longer exists,
 * so rules of gone threads do not fill the cap. Archived threads keep theirs. Wired in ws.ts by
 * connectionLayers.ts's one layer line, so no other upstream file changes.
 */
import type {
  ServerSettings,
  ServerSettingsError,
  ServerSettingsPatch,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";
import type * as SqlError from "effect/sql/SqlError";

import * as ServerSettingsFile from "../serverSettings.ts";
import { withRemovedProviderSettingsPruned } from "./providerInstanceSettingsPrune.ts";

/** Which of `threadIds` this server still has: archived threads count, deleted ones do not. */
export type LiveThreads = (
  threadIds: ReadonlyArray<string>,
) => Effect.Effect<ReadonlySet<string>, SqlError.SqlError>;

/** {@link LiveThreads} read from the projection's thread table. */
export const liveThreadsFromSql =
  (sql: SqlClient.SqlClient): LiveThreads =>
  (threadIds) =>
    threadIds.length === 0
      ? Effect.succeed(new Set())
      : sql<{ readonly thread_id: string }>`
          SELECT thread_id
          FROM orchestration_v2_projection_threads
          WHERE deleted_at IS NULL AND thread_id IN ${sql.in(threadIds)}
        `.pipe(Effect.map((rows) => new Set(rows.map((row) => row.thread_id))));

/**
 * `patch` with the rules of gone threads dropped. The patch's own entries win, so a rule saved for a
 * thread is never removed by this. When the thread lookup fails, the patch is saved as it was.
 */
export const withGoneThreadRulesDropped = Effect.fn("accountThreadRulesPrune.withGoneDropped")(
  function* <Patch extends Pick<ServerSettingsPatch, "accountThreadRules">>(
    patch: Patch,
    currentSettings: Effect.Effect<Pick<ServerSettings, "accountThreadRules">, ServerSettingsError>,
    liveThreads: LiveThreads,
  ) {
    const saved = patch.accountThreadRules;
    if (saved === undefined) return patch;
    const current = yield* currentSettings.pipe(Effect.option);
    if (current._tag === "None") return patch;
    const rules = current.value.accountThreadRules;
    const others = Object.keys(rules).filter((threadId) => !Object.hasOwn(saved, threadId));
    if (others.length === 0) return patch;
    const live = yield* liveThreads(others).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning(
          "settings: could not look up threads to drop rules of deleted threads",
          cause,
        ).pipe(Effect.as(undefined)),
      ),
    );
    if (live === undefined) return patch;
    const removals = Object.fromEntries(
      others.filter((threadId) => !live.has(threadId)).map((threadId) => [threadId, null]),
    );
    if (Object.keys(removals).length === 0) return patch;
    return { ...patch, accountThreadRules: { ...removals, ...saved } } as Patch;
  },
);

/**
 * The settings service with every save's patch run through {@link withGoneThreadRulesDropped},
 * over the settings service and SQL client it is given.
 */
export const layerPruningSettings = Layer.effect(
  ServerSettingsFile.ServerSettingsService,
  Effect.gen(function* () {
    const settings = yield* ServerSettingsFile.ServerSettingsService;
    const liveThreads = liveThreadsFromSql(yield* SqlClient.SqlClient);
    const prune = <Patch extends ServerSettingsPatch>(patch: Patch) =>
      withGoneThreadRulesDropped(patch, settings.getSettings, liveThreads);
    return ServerSettingsFile.ServerSettingsService.of({
      ...settings,
      updateSettings: Effect.fn("accountThreadRulesPrune.updateSettings")(function* (patch) {
        const pruned =
          (yield* withRemovedProviderSettingsPruned(
            undefined,
            patch,
            settings.getSettings,
            settings.managedPolicy,
          )) ?? patch;
        return yield* settings.updateSettings(yield* prune(pruned));
      }),
      updateProviderInstance: Effect.fn("accountThreadRulesPrune.updateProviderInstance")(
        function* (mutation, patch) {
          const pruned = yield* withRemovedProviderSettingsPruned(
            mutation,
            patch,
            settings.getSettings,
            settings.managedPolicy,
          );
          if (pruned === undefined) return yield* settings.updateProviderInstance(mutation);
          return yield* settings.updateProviderInstance(mutation, yield* prune(pruned));
        },
      ),
    });
  }),
);
