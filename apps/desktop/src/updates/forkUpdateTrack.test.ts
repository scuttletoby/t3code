import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import type * as Electron from "electron";
import { vi } from "vite-plus/test";

// The repository a fork's build names, set before the modules under test read it.
vi.hoisted(() => vi.stubGlobal("__T3CODE_RELEASE_REPOSITORY__", "scuttletoby/t3code"));

import * as DesktopConfig from "../app/DesktopConfig.ts";
import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import { listen } from "../app/DesktopStartupRecovery.ts";
import * as DesktopState from "../app/DesktopState.ts";
import * as ElectronApp from "../electron/ElectronApp.ts";
import * as ElectronShell from "../electron/ElectronShell.ts";
import * as ElectronTheme from "../electron/ElectronTheme.ts";
import * as ElectronWindow from "../electron/ElectronWindow.ts";
import * as DesktopAppSettings from "../settings/DesktopAppSettings.ts";
import * as DesktopUpdates from "./DesktopUpdates.ts";
import * as ForkUpdateTrack from "./forkUpdateTrack.ts";
import { createInitialDesktopUpdateState } from "./updateMachine.ts";

const appVersion = "0.1.18-nightly.20261222.6600.fork.47";

it.effect("a Nightly choice saved by stock T3 Code neither stops updates nor gets lost", () =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const home = yield* fileSystem.makeTempDirectoryScoped({ prefix: "t3-update-track-" });
    const environment = DesktopEnvironment.layer({
      dirname: "/repo/apps/desktop/src",
      homeDirectory: home,
      platform: "darwin",
      processArch: "arm64",
      appVersion,
      appPath: "/repo",
      isPackaged: true,
      resourcesPath: "/missing/resources",
      runningUnderArm64Translation: false,
    }).pipe(Layer.provide(DesktopConfig.layerTest({})));
    yield* Effect.gen(function* () {
      const { desktopSettingsPath, stateDir } = yield* DesktopEnvironment.DesktopEnvironment;
      yield* fileSystem.makeDirectory(stateDir, { recursive: true });
      yield* fileSystem.writeFileString(
        desktopSettingsPath,
        `{"updateChannel":"nightly","updateChannelConfiguredByUser":true}`,
      );
      const settings = yield* DesktopAppSettings.DesktopAppSettings;
      yield* settings.load;
      assert.equal((yield* settings.get).updateChannel, "latest");

      yield* settings.setServerExposureMode("network-accessible");
      const saved = yield* fileSystem.readFileString(desktopSettingsPath);
      assert.include(saved, "network-accessible");
      assert.include(saved, "nightly");
    }).pipe(Effect.provide(ForkUpdateTrack.layer.pipe(Layer.provideMerge(environment))));
  }).pipe(Effect.scoped, Effect.provide(Layer.merge(NodeServices.layer, NodeCrypto.layer))),
);

it.effect("an app that cannot start opens the fork installer page", () =>
  Effect.gen(function* () {
    const opened = yield* Deferred.make<string>();
    const shown = yield* Deferred.make<void>();
    let navigate: ((event: { preventDefault: () => void }, url: string) => void) | undefined;
    const window = {
      isDestroyed: () => false,
      loadURL: () => Promise.resolve(),
      once: () => {},
      webContents: {
        setWindowOpenHandler: () => {},
        on: (_event: string, listener: typeof navigate) => {
          navigate = listener;
          Deferred.doneUnsafe(shown, Effect.void);
        },
      },
    } as unknown as Electron.BrowserWindow;
    const latest = createInitialDesktopUpdateState(
      appVersion,
      { hostArch: "arm64", appArch: "arm64", runningUnderArm64Translation: false },
      "latest",
    );
    const state = yield* DesktopState.DesktopState;
    yield* listen.pipe(
      Effect.provide(
        Layer.mergeAll(
          Layer.succeed(DesktopEnvironment.DesktopEnvironment, {
            appVersion,
            logDir: "/task/logs",
          } as unknown as DesktopEnvironment.DesktopEnvironment["Service"]),
          Layer.succeed(ElectronApp.ElectronApp, {
            on: () => Effect.void,
          } as unknown as ElectronApp.ElectronApp["Service"]),
          Layer.succeed(ElectronShell.ElectronShell, {
            openExternal: (url: string) => Deferred.succeed(opened, url),
          } as unknown as ElectronShell.ElectronShell["Service"]),
          Layer.succeed(ElectronTheme.ElectronTheme, {
            shouldUseDarkColors: Effect.succeed(false),
          } as ElectronTheme.ElectronTheme["Service"]),
          Layer.succeed(ElectronWindow.ElectronWindow, {
            main: Effect.succeedNone,
            create: () => Effect.succeed(window),
          } as unknown as ElectronWindow.ElectronWindow["Service"]),
          Layer.succeed(DesktopUpdates.DesktopUpdates, {
            subscribe: Effect.succeed({ latest, changes: Stream.empty }),
            check: () => Effect.void,
          } as unknown as DesktopUpdates.DesktopUpdates["Service"]),
        ),
      ),
    );
    yield* SubscriptionRef.set(state.primaryBackendStartup, {
      _tag: "Failing",
      reason: "The database is newer than this build",
      kind: "incompatible-database",
      output: "",
    });
    yield* Deferred.await(shown);
    navigate!({ preventDefault: () => {} }, "https://startup-recovery.invalid/releases");
    assert.equal(
      yield* Deferred.await(opened),
      "https://github.com/scuttletoby/t3code/blob/main/docs/fork/download.md",
    );
  }).pipe(Effect.scoped, Effect.provide(DesktopState.layer)),
);
