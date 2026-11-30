/** Fork: a save of accountThreadRules drops the rules of threads that no longer exist. */
import { describe, expect, it } from "@effect/vitest";
import { ACCOUNT_THREAD_RULES_MAX } from "@t3tools/contracts";
import { forkSettingsWriteProblem } from "@t3tools/shared/forkSettingsPatch";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ServerSettings from "../serverSettings.ts";
import { withGoneThreadRulesDropped } from "./accountThreadRulesPrune.ts";

const layerWith = (
  rules: Record<string, "follow" | "pin" | "pause">,
  live: ReadonlyArray<string>,
  asked: Array<ReadonlyArray<string>> = [],
  fail = false,
) =>
  Layer.mergeAll(
    ServerSettings.layerTest({ accountThreadRules: rules }),
    Layer.succeed(ProjectionStore.ProjectionStoreV2, {
      getThreadTitles: (ids: ReadonlyArray<string>) => {
        asked.push(ids);
        return fail
          ? Effect.fail(new Error("db down"))
          : Effect.succeed(
              Object.fromEntries(ids.filter((id) => live.includes(id)).map((id) => [id, "t"])),
            );
      },
    } as never),
  );

describe("withGoneThreadRulesDropped", () => {
  it.effect("drops the rule of each thread that no longer exists, keeping the saved ones", () => {
    const asked: Array<ReadonlyArray<string>> = [];
    return Effect.gen(function* () {
      const patch = yield* withGoneThreadRulesDropped({
        accountThreadRules: { gone: "follow", fresh: "pin" },
      });
      expect(patch.accountThreadRules).toEqual({ old: null, gone: "follow", fresh: "pin" });
      // The patch's own threads are never looked up, so a rule saved for one is never dropped.
      expect(asked).toEqual([["kept", "old"]]);
    }).pipe(Effect.provide(layerWith({ kept: "pin", old: "pause", gone: "pin" }, ["kept"], asked)));
  });

  it.effect("drops nothing on a save that leaves accountThreadRules out", () => {
    const asked: Array<ReadonlyArray<string>> = [];
    return Effect.gen(function* () {
      const patch = yield* withGoneThreadRulesDropped({ accountOrder: ["a"] } as never);
      expect(patch).toEqual({ accountOrder: ["a"] });
      expect(asked).toEqual([]);
    }).pipe(Effect.provide(layerWith({ old: "pin" }, [], asked)));
  });

  it.effect("saves the patch as it was when the thread lookup fails", () =>
    Effect.gen(function* () {
      const patch = { accountThreadRules: { fresh: "pin" as const } };
      expect(yield* withGoneThreadRulesDropped(patch)).toEqual(patch);
    }).pipe(Effect.provide(layerWith({ old: "pin" }, [], [], true))),
  );

  it.effect("drops nothing where no thread store is wired (a bare RPC test harness)", () =>
    Effect.gen(function* () {
      const patch = { accountThreadRules: { fresh: "pin" as const } };
      expect(yield* withGoneThreadRulesDropped(patch)).toEqual(patch);
    }).pipe(Effect.provide(ServerSettings.layerTest({ accountThreadRules: { old: "pin" } }))),
  );

  it.effect("makes room under the cap when the rules include a deleted thread's", () => {
    const full = Object.fromEntries(
      Array.from({ length: ACCOUNT_THREAD_RULES_MAX }, (_, i) => [`t${i}`, "pin" as const]),
    );
    const live = Object.keys(full).filter((id) => id !== "t7");
    return Effect.gen(function* () {
      const settings = yield* ServerSettings.ServerSettingsService;
      const current = yield* settings.getSettings;
      const add = { accountThreadRules: { fresh: "pin" as const } };
      const grown = { ...current, accountThreadRules: { ...full, fresh: "pin" as const } };
      // Without the drop, the save is refused at the cap.
      expect(forkSettingsWriteProblem(current, grown)).toContain("accountThreadRules");
      const patch = yield* withGoneThreadRulesDropped(add);
      expect(patch.accountThreadRules).toEqual({ t7: null, fresh: "pin" });
      const next = yield* settings.updateSettings(patch);
      expect(Object.keys(next.accountThreadRules)).toHaveLength(ACCOUNT_THREAD_RULES_MAX);
      expect(next.accountThreadRules).not.toHaveProperty("t7");
      expect(forkSettingsWriteProblem(current, next)).toBeUndefined();
    }).pipe(Effect.provide(layerWith(full, live)));
  });
});
