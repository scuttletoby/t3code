/** Fork (issue 2752): removing a provider instance prunes stale references in settings. */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import {
  DEFAULT_SERVER_SETTINGS,
  ServerSettingsError,
  type ServerSettings,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettingsModule from "../serverSettings.ts";
import { layerPruningSettings } from "./accountThreadRulesPrune.ts";
import { withRemovedProviderSettingsPruned } from "./providerInstanceSettingsPrune.ts";

const codex = ProviderInstanceId.make("codex");
const claudeAgent = ProviderInstanceId.make("claudeAgent");
const claudeAgent2 = ProviderInstanceId.make("claudeAgent_2");

const settingsWith = (overrides: Partial<ServerSettings>): ServerSettings => ({
  ...DEFAULT_SERVER_SETTINGS,
  ...overrides,
});

const layerTestPruning = (overrides: Parameters<typeof ServerSettingsModule.layerTest>[0] = {}) =>
  layerPruningSettings.pipe(
    Layer.provide(ServerSettingsModule.layerTest(overrides)),
    Layer.provideMerge(SqlitePersistence.layerMemory),
  );

const layerDiskPruning = () =>
  layerPruningSettings.pipe(
    Layer.provide(ServerSettingsModule.layer),
    Layer.provide(ServerSecretStore.layer),
    Layer.provide(ManagedPolicy.layerTest()),
    Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
    Layer.provideMerge(
      Layer.fresh(
        ServerConfig.layerTest(process.cwd(), { prefix: "t3code-fork-provider-prune-test-" }),
      ),
    ),
  );

describe("withRemovedProviderSettingsPruned", () => {
  it.effect("returns patch unchanged for non-remove mutations without reading settings", () =>
    Effect.gen(function* () {
      let reads = 0;
      const readSettings = Effect.sync(() => {
        reads += 1;
        return settingsWith({
          usagePacing: {
            [claudeAgent2]: { reservePercent: 10, burnFirst: false, noLimits: false },
          },
        });
      });

      const createResult = yield* withRemovedProviderSettingsPruned(
        {
          operation: "create",
          instanceId: claudeAgent2,
          instance: { driver: ProviderDriverKind.make("claudeAgent") },
        },
        undefined,
        readSettings,
      );
      const upsertPatch = { defaultAutoPull: true };
      const upsertResult = yield* withRemovedProviderSettingsPruned(
        {
          operation: "upsert",
          instanceId: claudeAgent2,
          instance: { driver: ProviderDriverKind.make("claudeAgent") },
        },
        upsertPatch,
        readSettings,
      );

      expect(createResult).toBeUndefined();
      expect(upsertResult).toBe(upsertPatch);
      expect(reads).toBe(0);
    }),
  );

  it.effect(
    "returns patch unchanged as a no-op when no setting references the removed instance",
    () =>
      Effect.gen(function* () {
        const current = Effect.succeed(
          settingsWith({
            usagePacing: {
              [claudeAgent]: { reservePercent: 10, burnFirst: false, noLimits: false },
            },
            usagePlanLabels: { [claudeAgent]: "Max" },
            defaultModelSelection: { instanceId: claudeAgent, model: "claude-opus-5-5" },
          }),
        );
        const resultWithoutPatch = yield* withRemovedProviderSettingsPruned(
          { operation: "remove", instanceId: claudeAgent2 },
          undefined,
          current,
        );
        const explicitPatch = { defaultAutoPull: true };
        const resultWithPatch = yield* withRemovedProviderSettingsPruned(
          { operation: "remove", instanceId: claudeAgent2 },
          explicitPatch,
          current,
        );

        expect(resultWithoutPatch).toBeUndefined();
        expect(resultWithPatch).toBe(explicitPatch);
      }),
  );

  it.effect("fails open when reading current settings fails", () =>
    Effect.gen(function* () {
      const failingRead = Effect.fail(
        new ServerSettingsError({ settingsPath: "<test>", operation: "read-file" }),
      );
      const patch = { defaultAutoPull: true };
      expect(
        yield* withRemovedProviderSettingsPruned(
          { operation: "remove", instanceId: claudeAgent2 },
          patch,
          failingRead,
        ),
      ).toBe(patch);
      expect(
        yield* withRemovedProviderSettingsPruned(
          { operation: "remove", instanceId: claudeAgent2 },
          undefined,
          failingRead,
        ),
      ).toBeUndefined();
    }),
  );

  it.effect(
    "preserves an empty usagePlanLabels patch so emptyClears keeps clearing every label",
    () =>
      Effect.gen(function* () {
        const current = Effect.succeed(
          settingsWith({
            usagePlanLabels: { [claudeAgent2]: "Max", [codex]: "Pro" },
          }),
        );
        const patch = { usagePlanLabels: {} };
        const result = yield* withRemovedProviderSettingsPruned(
          { operation: "remove", instanceId: claudeAgent2 },
          patch,
          current,
        );
        expect(result).toBe(patch);
      }),
  );

  it.effect("skips auto-pruning fields locked by managed policy", () =>
    Effect.gen(function* () {
      const current = Effect.succeed(
        settingsWith({
          defaultModelSelection: { instanceId: codex, model: "gpt-5.4" },
          usagePacing: { [codex]: { reservePercent: 20, burnFirst: false, noLimits: false } },
        }),
      );
      const result = yield* withRemovedProviderSettingsPruned(
        { operation: "remove", instanceId: codex },
        undefined,
        current,
        { lockedSettings: ["defaultModelSelection"] },
      );
      expect(result).toEqual({ usagePacing: { [codex]: null } });
    }),
  );
});

describe("layerPruningSettings provider instance removal", () => {
  it.effect(
    "removing a custom instance clears its settings references while keeping other instances untouched",
    () =>
      Effect.gen(function* () {
        const settings = yield* ServerSettingsModule.ServerSettingsService;
        const next = yield* settings.updateProviderInstance({
          operation: "remove",
          instanceId: claudeAgent2,
        });

        expect(next.providerInstances).not.toHaveProperty(claudeAgent2);
        expect(next.providerInstances).toHaveProperty(claudeAgent);
        expect(next.usagePacing).not.toHaveProperty(claudeAgent2);
        expect(next.usagePacing[claudeAgent]).toMatchObject({ reservePercent: 15 });
        expect(next.usagePlanLabels).not.toHaveProperty(claudeAgent2);
        expect(next.usagePlanLabels[claudeAgent]).toBe("Max");
        expect(next.defaultModelSelection).toBeNull();
        expect(next.fallbackModelSelection).toBeNull();
        expect(next.sourceControlWriterModelSelection).toBeNull();
        expect(next.reviewGuideModelSelection).toBeNull();
        expect(next.speechPostProcessingModelSelection).toBeNull();
        expect(next.textGenerationModelSelection).toEqual(
          DEFAULT_SERVER_SETTINGS.textGenerationModelSelection,
        );
        expect(next.accountOrder).toEqual([claudeAgent, codex]);
        expect(next.agentSlots.maxPerAccount).toEqual({ [claudeAgent]: 3 });
      }).pipe(
        Effect.provide(
          layerTestPruning({
            providerInstances: {
              [claudeAgent]: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
              [claudeAgent2]: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
            },
            usagePacing: {
              [claudeAgent]: { reservePercent: 15, burnFirst: false, noLimits: false },
              [claudeAgent2]: { reservePercent: 25, burnFirst: true, noLimits: false },
            },
            usagePlanLabels: {
              [claudeAgent]: "Max",
              [claudeAgent2]: "Team",
            },
            defaultModelSelection: { instanceId: claudeAgent2, model: "claude-opus-5-5" },
            fallbackModelSelection: { instanceId: claudeAgent2, model: "claude-sonnet-5-5" },
            sourceControlWriterModelSelection: {
              instanceId: claudeAgent2,
              model: "claude-haiku-5-5",
            },
            reviewGuideModelSelection: { instanceId: claudeAgent2, model: "claude-opus-5-5" },
            speechPostProcessingModelSelection: {
              instanceId: claudeAgent2,
              model: "claude-haiku-5-5",
            },
            textGenerationModelSelection: {
              instanceId: claudeAgent2,
              model: "claude-haiku-5-5",
            },
            accountOrder: [claudeAgent, claudeAgent2, codex],
            agentSlots: {
              maxPerAccount: {
                [claudeAgent]: 3,
                [claudeAgent2]: 2,
              },
            },
          }),
        ),
      ),
  );

  it.effect("removing a built-in instance clears its defaultModelSelection and usagePacing", () =>
    Effect.gen(function* () {
      const settings = yield* ServerSettingsModule.ServerSettingsService;
      const next = yield* settings.updateProviderInstance({
        operation: "remove",
        instanceId: codex,
      });

      expect(next.providerInstances).not.toHaveProperty(codex);
      expect(next.defaultModelSelection).toBeNull();
      expect(next.usagePacing).not.toHaveProperty(codex);
      expect(next.usagePacing[claudeAgent]).toMatchObject({ reservePercent: 10 });
      expect(next.usagePlanLabels).not.toHaveProperty(codex);
      expect(next.textGenerationModelSelection).toEqual(
        DEFAULT_SERVER_SETTINGS.textGenerationModelSelection,
      );
    }).pipe(
      Effect.provide(
        layerTestPruning({
          providerInstances: {
            [codex]: { driver: ProviderDriverKind.make("codex"), enabled: true },
          },
          defaultModelSelection: { instanceId: codex, model: "gpt-5.4" },
          textGenerationModelSelection: { instanceId: codex, model: "gpt-5.4" },
          usagePacing: {
            [codex]: { reservePercent: 20, burnFirst: false, noLimits: false },
            [claudeAgent]: { reservePercent: 10, burnFirst: false, noLimits: false },
          },
          usagePlanLabels: { [codex]: "Pro" },
        }),
      ),
    ),
  );

  it.effect(
    "adding a built-in instance to removedBuiltInProviderInstances via updateSettings prunes its stale references",
    () =>
      Effect.gen(function* () {
        const settings = yield* ServerSettingsModule.ServerSettingsService;
        const next = yield* settings.updateSettings({
          removedBuiltInProviderInstances: [codex],
        });

        expect(next.removedBuiltInProviderInstances).toEqual([codex]);
        expect(next.defaultModelSelection).toBeNull();
        expect(next.usagePacing).not.toHaveProperty(codex);
        expect(next.usagePlanLabels).not.toHaveProperty(codex);
        expect(next.accountOrder).toEqual([claudeAgent]);
        expect(next.textGenerationModelSelection.instanceId).toBe(claudeAgent);
      }).pipe(
        Effect.provide(
          layerTestPruning({
            defaultModelSelection: { instanceId: codex, model: "gpt-5.4" },
            textGenerationModelSelection: { instanceId: codex, model: "gpt-5.4" },
            usagePacing: {
              [codex]: { reservePercent: 20, burnFirst: false, noLimits: false },
            },
            usagePlanLabels: { [codex]: "Pro" },
            accountOrder: [codex, claudeAgent],
          }),
        ),
      ),
  );

  it.effect(
    "preserves explicit caller replacements in patch while still pruning other stale references",
    () =>
      Effect.gen(function* () {
        const settings = yield* ServerSettingsModule.ServerSettingsService;
        const replacementDefault = { instanceId: claudeAgent, model: "claude-opus-5-5" };
        const replacementTextGen = { instanceId: claudeAgent, model: "claude-haiku-5-5" };

        const next = yield* settings.updateProviderInstance(
          { operation: "remove", instanceId: claudeAgent2 },
          {
            defaultModelSelection: replacementDefault,
            textGenerationModelSelection: replacementTextGen,
            usagePacing: {
              [claudeAgent]: { reservePercent: 30 },
            },
          },
        );

        expect(next.defaultModelSelection).toEqual(replacementDefault);
        expect(next.textGenerationModelSelection).toEqual(replacementTextGen);
        expect(next.usagePacing[claudeAgent]).toMatchObject({ reservePercent: 30 });
        expect(next.usagePacing).not.toHaveProperty(claudeAgent2);
        expect(next.usagePlanLabels).not.toHaveProperty(claudeAgent2);
        expect(next.usagePlanLabels[claudeAgent]).toBe("Max");
      }).pipe(
        Effect.provide(
          layerTestPruning({
            providerInstances: {
              [claudeAgent]: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
              [claudeAgent2]: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
            },
            defaultModelSelection: { instanceId: claudeAgent2, model: "claude-opus-5-5" },
            textGenerationModelSelection: {
              instanceId: claudeAgent2,
              model: "claude-haiku-5-5",
            },
            usagePacing: {
              [claudeAgent]: { reservePercent: 10, burnFirst: false, noLimits: false },
              [claudeAgent2]: { reservePercent: 25, burnFirst: false, noLimits: false },
            },
            usagePlanLabels: {
              [claudeAgent]: "Max",
              [claudeAgent2]: "Team",
            },
          }),
        ),
      ),
  );

  it.effect("leaves non-remove mutations untouched", () =>
    Effect.gen(function* () {
      const settings = yield* ServerSettingsModule.ServerSettingsService;
      const created = yield* settings.updateProviderInstance({
        operation: "create",
        instanceId: claudeAgent2,
        instance: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
      });
      expect(created.providerInstances).toHaveProperty(claudeAgent2);
      expect(created.usagePacing[claudeAgent]).toMatchObject({ reservePercent: 10 });

      const updated = yield* settings.updateProviderInstance({
        operation: "upsert",
        instanceId: claudeAgent2,
        instance: {
          driver: ProviderDriverKind.make("claudeAgent"),
          displayName: "Claude 2",
          enabled: true,
        },
      });
      expect(updated.providerInstances[claudeAgent2]?.displayName).toBe("Claude 2");
      expect(updated.defaultModelSelection).toEqual({
        instanceId: claudeAgent,
        model: "claude-opus-5-5",
      });
    }).pipe(
      Effect.provide(
        layerTestPruning({
          usagePacing: {
            [claudeAgent]: { reservePercent: 10, burnFirst: false, noLimits: false },
          },
          defaultModelSelection: { instanceId: claudeAgent, model: "claude-opus-5-5" },
        }),
      ),
    ),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))(
  "persisted settings.json after provider removal",
  (it) => {
    it.effect(
      "omits pruned references and default textGenerationModelSelection from settings.json",
      () =>
        Effect.gen(function* () {
          const settings = yield* ServerSettingsModule.ServerSettingsService;
          const config = yield* ServerConfig.ServerConfig;
          const fs = yield* FileSystem.FileSystem;

          yield* settings.updateProviderInstance(
            {
              operation: "create",
              instanceId: claudeAgent2,
              instance: { driver: ProviderDriverKind.make("claudeAgent"), enabled: true },
            },
            {
              usagePacing: {
                [claudeAgent]: { reservePercent: 15 },
                [claudeAgent2]: { reservePercent: 25 },
              },
              usagePlanLabels: {
                [claudeAgent]: "Max",
                [claudeAgent2]: "Team",
              },
              defaultModelSelection: { instanceId: claudeAgent2, model: "claude-opus-5-5" },
              textGenerationModelSelection: {
                instanceId: claudeAgent2,
                model: "claude-haiku-5-5",
              },
              accountOrder: [claudeAgent, claudeAgent2],
            },
          );

          yield* settings.updateProviderInstance({
            operation: "remove",
            instanceId: claudeAgent2,
          });

          const raw = JSON.parse(yield* fs.readFileString(config.settingsPath)) as Record<
            string,
            unknown
          >;
          expect(raw).not.toHaveProperty("defaultModelSelection");
          expect(raw).not.toHaveProperty("textGenerationModelSelection");
          expect(raw.usagePacing).not.toHaveProperty(claudeAgent2);
          expect(raw.usagePacing).toHaveProperty(claudeAgent);
          expect(raw.usagePlanLabels).toEqual({ [claudeAgent]: "Max" });
          expect(raw.accountOrder).toEqual([claudeAgent]);
        }).pipe(Effect.provide(layerDiskPruning())),
    );
  },
);
