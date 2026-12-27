/** Fork: a save of accountThreadRules drops the rules of threads that no longer exist. */
import { describe, expect, it } from "@effect/vitest";
import { ACCOUNT_THREAD_RULES_MAX } from "@t3tools/contracts/settings";
import { forkSettingsWriteProblem } from "@t3tools/shared/forkSettingsPatch";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";
import * as SqlError from "effect/sql/SqlError";

import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  layerPruningSettings,
  liveThreadsFromSql,
  withGoneThreadRulesDropped,
} from "./accountThreadRulesPrune.ts";

type Rules = Record<string, "follow" | "pin" | "pause">;

const current = (rules: Rules) => Effect.succeed({ accountThreadRules: rules });

const lookup =
  (live: ReadonlyArray<string>, asked: Array<ReadonlyArray<string>> = [], fail = false) =>
  (ids: ReadonlyArray<string>) => {
    asked.push(ids);
    return fail
      ? Effect.fail(
          new SqlError.SqlError({ reason: new SqlError.LockTimeoutError({ cause: null }) }),
        )
      : Effect.succeed(new Set(ids.filter((id) => live.includes(id))));
  };

const insertThread = (sql: SqlClient.SqlClient, id: string, deleted = false, archived = false) =>
  sql`INSERT INTO orchestration_v2_projection_threads ${sql.insert({
    thread_id: id,
    project_id: "project:p",
    title: id,
    default_provider: "codex",
    runtime_mode: "full-access",
    interaction_mode: "default",
    active_provider_thread_id: null,
    created_at: "2026-01-01T00:00:00.000Z",
    updated_at: "2026-01-01T00:00:00.000Z",
    ...(deleted ? { deleted_at: "2026-01-02T00:00:00.000Z" } : {}),
    ...(archived ? { archived_at: "2026-01-02T00:00:00.000Z" } : {}),
    payload_json: "{}",
  })}`;

describe("withGoneThreadRulesDropped", () => {
  it.effect("drops the rule of each thread that no longer exists, keeping the saved ones", () => {
    const asked: Array<ReadonlyArray<string>> = [];
    return Effect.gen(function* () {
      const patch = yield* withGoneThreadRulesDropped(
        { accountThreadRules: { gone: "follow", fresh: "pin" } },
        current({ kept: "pin", old: "pause", gone: "pin" }),
        lookup(["kept"], asked),
      );
      expect(patch.accountThreadRules).toEqual({ old: null, gone: "follow", fresh: "pin" });
      // The patch's own threads are never looked up, so a rule saved for one is never dropped.
      expect(asked).toEqual([["kept", "old"]]);
    });
  });

  it.effect("drops nothing on a save that leaves accountThreadRules out", () => {
    const asked: Array<ReadonlyArray<string>> = [];
    return Effect.gen(function* () {
      const patch = yield* withGoneThreadRulesDropped(
        { accountOrder: ["a"] } as never,
        current({ old: "pin" }),
        lookup([], asked),
      );
      expect(patch).toEqual({ accountOrder: ["a"] });
      expect(asked).toEqual([]);
    });
  });

  it.effect("saves the patch as it was when the thread lookup fails", () =>
    Effect.gen(function* () {
      const patch = { accountThreadRules: { fresh: "pin" as const } };
      expect(
        yield* withGoneThreadRulesDropped(patch, current({ old: "pin" }), lookup([], [], true)),
      ).toEqual(patch);
    }),
  );
});

describe("the /ws settings service (layerPruningSettings)", () => {
  const layerWith = (rules: Rules) =>
    layerPruningSettings.pipe(
      Layer.provide(ServerSettings.layerTest({ accountThreadRules: rules })),
      Layer.provideMerge(SqlitePersistence.layerMemory),
    );

  it.effect("reads deleted threads as gone and archived ones as live", () =>
    Effect.gen(function* () {
      const sql = yield* SqlClient.SqlClient;
      yield* insertThread(sql, "live");
      yield* insertThread(sql, "archived", false, true);
      yield* insertThread(sql, "deleted", true);
      const live = yield* liveThreadsFromSql(sql)(["live", "archived", "deleted", "never"]);
      expect([...live].toSorted()).toEqual(["archived", "live"]);
    }).pipe(Effect.provide(SqlitePersistence.layerMemory)),
  );

  it.effect("makes room under the cap when the rules include a deleted thread's", () => {
    const full: Rules = Object.fromEntries(
      Array.from({ length: ACCOUNT_THREAD_RULES_MAX }, (_, i) => [`t${i}`, "pin" as const]),
    );
    return Effect.gen(function* () {
      const sql = yield* SqlClient.SqlClient;
      for (const id of Object.keys(full)) yield* insertThread(sql, id, id === "t7");
      const settings = yield* ServerSettings.ServerSettingsService;
      const before = yield* settings.getSettings;
      const grown = { ...before, accountThreadRules: { ...full, fresh: "pin" as const } };
      // Without the drop, the save is refused at the cap.
      expect(forkSettingsWriteProblem(before, grown)).toContain("accountThreadRules");
      const next = yield* settings.updateSettings({ accountThreadRules: { fresh: "pin" } });
      expect(Object.keys(next.accountThreadRules)).toHaveLength(ACCOUNT_THREAD_RULES_MAX);
      expect(next.accountThreadRules).not.toHaveProperty("t7");
      expect(next.accountThreadRules).toHaveProperty("fresh", "pin");
    }).pipe(Effect.provide(layerWith(full)));
  });
});
