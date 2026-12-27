// Fork: `removedBuiltInProviderInstances` (forkRemovedProviderInstances.ts). A listed built-in
// default instance is not added back on start, its stored entry is dropped, it reads as off and
// text generation moves off it; an empty list (the default) or taking the id off it is upstream's.

import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { ProjectId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import {
  DEFAULT_SERVER_SETTINGS,
  resolveProjectProviderInstanceEnabled,
  type ServerSettings,
} from "@t3tools/contracts/settings";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as ServerSecretStore from "./auth/ServerSecretStore.ts";
import * as ServerConfig from "./config.ts";
import * as SqlitePersistence from "./persistence/Sqlite.ts";
import * as ManagedPolicy from "./policy/ManagedPolicy.ts";
import { deriveProviderInstanceConfigMap } from "./provider/ProviderInstanceRegistryHydration.ts";
import * as ServerSettingsModule from "./serverSettings.ts";

const layerServerSettings = () =>
  ServerSettingsModule.layer.pipe(
    Layer.provide(ServerSecretStore.layer),
    Layer.provide(ManagedPolicy.layerTest()),
    Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
    Layer.provideMerge(
      Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-fork-removed-test-" })),
    ),
  );

const codex = ProviderInstanceId.make("codex");
const claudeAgent = ProviderInstanceId.make("claudeAgent");
const projectId = ProjectId.make("project-a");

const settingsWith = (overrides: Partial<ServerSettings>): ServerSettings => ({
  ...DEFAULT_SERVER_SETTINGS,
  ...overrides,
});

it("keeps a removed default out of the instances, also where a project turns it on", () => {
  const settings = settingsWith({
    removedBuiltInProviderInstances: [codex],
    projectSettingsOverrides: {
      [projectId]: { providerInstances: { [codex]: { enabled: true } } },
    },
  });

  const merged = deriveProviderInstanceConfigMap(settings);

  assert.isFalse(Object.hasOwn(merged, codex));
  assert.isTrue(Object.hasOwn(merged, claudeAgent));
  assert.isFalse(resolveProjectProviderInstanceEnabled(settings, projectId, codex));
  assert.isFalse(resolveProjectProviderInstanceEnabled(settings, null, codex));
  // An empty list, the default, adds the default back as upstream does.
  const restored = settingsWith({ removedBuiltInProviderInstances: [] });
  assert.isTrue(Object.hasOwn(deriveProviderInstanceConfigMap(restored), codex));
  assert.isTrue(resolveProjectProviderInstanceEnabled(restored, null, codex));
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("removed instances", (it) => {
  it.effect(
    "a save that removes codex drops its entry, moves text generation off it and refuses it back by id",
    () =>
      Effect.gen(function* () {
        const service = yield* ServerSettingsModule.ServerSettingsService;
        yield* service.updateSettings({
          providerInstances: {
            [codex]: { driver: ProviderDriverKind.make("codex"), enabled: true, config: {} },
          },
        });

        const removed = yield* service.updateSettings({
          removedBuiltInProviderInstances: [codex],
        });

        assert.isFalse(Object.hasOwn(removed.providerInstances, codex));
        assert.equal(removed.textGenerationModelSelection.instanceId, claudeAgent);
        const addBack = yield* Effect.exit(
          service.updateProviderInstance({
            operation: "upsert",
            instanceId: codex,
            instance: { driver: ProviderDriverKind.make("codex") },
          }),
        );
        assert.isTrue(Exit.isFailure(addBack));

        const restored = yield* service.updateSettings({ removedBuiltInProviderInstances: [] });
        assert.equal(restored.textGenerationModelSelection.instanceId, codex);
        assert.isTrue(Object.hasOwn(deriveProviderInstanceConfigMap(restored), codex));
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a file that lists codex and still holds its entry loads without the entry", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({
          removedBuiltInProviderInstances: ["codex", 7, "codex"],
          providerInstances: { codex: { driver: "codex", enabled: false } },
        }),
      );

      const settings = yield* (yield* ServerSettingsModule.ServerSettingsService).getSettings;

      assert.deepEqual(settings.removedBuiltInProviderInstances, [codex]);
      assert.isFalse(Object.hasOwn(settings.providerInstances, codex));
      assert.isFalse(Object.hasOwn(deriveProviderInstanceConfigMap(settings), codex));
    }).pipe(Effect.provide(layerServerSettings())),
  );
});
