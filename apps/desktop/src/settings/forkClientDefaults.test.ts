import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts";
import { CLIENT_SETTINGS_FILE_NAME } from "@t3tools/shared/clientSettingsFile";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as DesktopConfig from "../app/DesktopConfig.ts";
import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import * as ForkUpdateTrack from "../updates/forkUpdateTrack.ts";
import * as DesktopAppSettings from "./DesktopAppSettings.ts";
import * as DesktopClientSettings from "./DesktopClientSettings.ts";
import * as ElectronTheme from "../electron/ElectronTheme.ts";
import * as ForkWindowTheme from "../electron/forkWindowTheme.ts";
import * as ForkClientDefaults from "./forkClientDefaults.ts";

const makeDesktop = Effect.fn(function* (files: Readonly<Record<string, string>> = {}) {
  const fs = yield* FileSystem.FileSystem;
  const home = yield* fs.makeTempDirectoryScoped({ prefix: "t3-client-defaults-" });
  const stateDir = `${home}/userdata`;
  yield* fs.makeDirectory(stateDir, { recursive: true });
  for (const [name, contents] of Object.entries(files)) {
    yield* fs.writeFileString(`${stateDir}/${name}`, contents);
  }
  const envLayer = DesktopEnvironment.layer({
    dirname: "/repo/apps/desktop/src",
    homeDirectory: home,
    platform: "darwin",
    processArch: "arm64",
    appVersion: "0.1.18-nightly.20261230.6700.fork.1",
    appPath: "/repo",
    isPackaged: true,
    resourcesPath: "/missing/resources",
    runningUnderArm64Translation: false,
  }).pipe(Layer.provide(DesktopConfig.layerTest({ T3CODE_HOME: home })));

  // Build the same settings layers concurrently as layerDesktopFoundation in main.ts.
  const settingsLayer = Layer.mergeAll(
    DesktopAppSettings.layer,
    ForkUpdateTrack.layer,
    DesktopClientSettings.layer,
    ForkClientDefaults.layer,
  ).pipe(Layer.provideMerge(envLayer));
  return {
    envLayer,
    stateDir,
    settingsLayer,
    clientSettingsPath: `${stateDir}/${CLIENT_SETTINGS_FILE_NAME}`,
  };
});

const testServices = Layer.merge(NodeServices.layer, NodeCrypto.layer);

describe("desktop window theme before the page reports it (#3373)", () => {
  it.effect.each([
    { name: "a first start", files: {}, first: "dark" },
    { name: "an install from before", files: { "desktop-settings.json": "{}" }, first: "system" },
    {
      name: "a damaged file",
      files: { [ForkWindowTheme.WINDOW_THEME_FILE]: "li" },
      first: "system",
    },
  ])("starts $name as $first, then in the theme the page reported", ({ files, first }) =>
    Effect.gen(function* () {
      const { envLayer } = yield* makeDesktop(files);
      const applied: string[] = [];
      const electronTheme = Layer.succeed(ElectronTheme.ElectronTheme, {
        shouldUseDarkColors: Effect.succeed(false),
        setSource: (theme) => Effect.sync(() => void applied.push(theme)),
        onUpdated: () => Effect.void,
      });
      const start = ForkWindowTheme.make.pipe(Effect.provide(Layer.merge(electronTheme, envLayer)));

      yield* (yield* start).setSource("light");
      yield* start;
      assert.deepStrictEqual(applied, [first, "light", "light"]);
    }).pipe(Effect.scoped, Effect.provide(testServices)),
  );
});

describe("desktop client defaults preservation (#3249)", () => {
  it.effect("gives a fresh install the new S1/S5 defaults and writes the new marker", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const { settingsLayer, clientSettingsPath } = yield* makeDesktop();
      const loaded = yield* Effect.flatMap(
        DesktopClientSettings.DesktopClientSettings,
        (service) => service.get,
      ).pipe(Effect.provide(settingsLayer));
      assert.isTrue(Option.isNone(loaded));
      assert.strictEqual(
        yield* fs.readFileString(ForkClientDefaults.clientDefaultsMarker(clientSettingsPath)),
        "new\n",
      );
      const effective = DEFAULT_CLIENT_SETTINGS;
      assert.strictEqual(effective.notificationMode, "notifications");
      assert.isTrue(effective.inAppNotificationsEnabled);
      assert.isTrue(effective.notificationsOnlyWhenNeeded);
      assert.isTrue(effective.calmSidebarEnabled);
      assert.isFalse(effective.desktopUpdatesOncePerDay);
      assert.strictEqual(effective.environmentIdentificationMode, "none");
    }).pipe(Effect.scoped, Effect.provide(testServices)),
  );

  it.effect.each([
    { name: "sparse", port: true, pace: true, saved: true, expectedPace: true },
    { name: "missing", port: true, pace: false, saved: false, expectedPace: false },
    { name: "settings only", port: false, pace: false, saved: true, expectedPace: true },
  ])(
    "preserves all previous client defaults after an interrupted upgrade ($name)",
    ({ port, pace, saved, expectedPace }) =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const { settingsLayer, clientSettingsPath } = yield* makeDesktop({
          ...(port ? { "fork-desktop-backend-port.json": '{"port":3773}\n' } : {}),
          ...(pace ? { "fork-desktop-update-pace.json": '{"lastOffer":null}\n' } : {}),
          ...(saved ? { [CLIENT_SETTINGS_FILE_NAME]: JSON.stringify({ wordWrap: false }) } : {}),
        });
        const first = yield* Effect.flatMap(
          DesktopClientSettings.DesktopClientSettings,
          (service) => service.get,
        ).pipe(Effect.provide(settingsLayer));
        assert.isTrue(Option.isSome(first));
        if (Option.isSome(first)) {
          // One check proves every single ClientSettings key matches its exact previous value.
          assert.deepStrictEqual(first.value, {
            ...DEFAULT_CLIENT_SETTINGS,
            ...(saved ? { wordWrap: false } : {}),
            notificationMode: "off",
            inAppNotificationsEnabled: false,
            notificationsOnlyWhenNeeded: false,
            calmSidebarEnabled: false,
            desktopUpdatesOncePerDay: expectedPace,
          });
        }
        // Simulate stop half-way (marker removed): restart keeps identical values.
        yield* fs.remove(ForkClientDefaults.clientDefaultsMarker(clientSettingsPath));
        const second = yield* Effect.flatMap(
          DesktopClientSettings.DesktopClientSettings,
          (service) => service.get,
        ).pipe(Effect.provide(settingsLayer));
        assert.deepStrictEqual(second, first);

        // User changing a setting to the new default sticks across restarts.
        yield* Effect.flatMap(DesktopClientSettings.DesktopClientSettings, (service) =>
          service.set({ ...DEFAULT_CLIENT_SETTINGS, calmSidebarEnabled: true }),
        ).pipe(Effect.provide(settingsLayer));
        const third = yield* Effect.flatMap(
          DesktopClientSettings.DesktopClientSettings,
          (service) => service.get,
        ).pipe(Effect.provide(settingsLayer));
        assert.isTrue(Option.isSome(third) && third.value.calmSidebarEnabled);
      }).pipe(Effect.scoped, Effect.provide(testServices)),
  );

  it.effect("leaves a corrupt client-settings.json untouched without writing the marker", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const { settingsLayer, clientSettingsPath } = yield* makeDesktop({
        [CLIENT_SETTINGS_FILE_NAME]: "{not-valid-json",
      });
      const exit = yield* Effect.flatMap(
        DesktopClientSettings.DesktopClientSettings,
        (service) => service.get,
      ).pipe(Effect.provide(settingsLayer), Effect.exit);
      assert.strictEqual(exit._tag, "Failure");
      assert.isFalse(yield* fs.exists(ForkClientDefaults.clientDefaultsMarker(clientSettingsPath)));
      assert.strictEqual(yield* fs.readFileString(clientSettingsPath), "{not-valid-json");
    }).pipe(Effect.scoped, Effect.provide(testServices)),
  );
});
