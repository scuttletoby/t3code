import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { ClientSettingsSchema, type ClientSettings } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as TestClock from "effect/testing/TestClock";

import * as DesktopConfig from "../app/DesktopConfig.ts";
import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import * as DesktopClientSettings from "../settings/DesktopClientSettings.ts";
import * as DesktopUpdates from "./DesktopUpdates.ts";
import * as ForkUpdatePace from "./forkUpdatePace.ts";
import { makeHarness } from "./updatesTestHarness.ts";

const build = (fork: number) => `0.1.18-nightly.20261222.6600.fork.${fork}`;
const PORT_FILE = "fork-desktop-backend-port.json";
const PACE_FILE = "fork-desktop-update-pace.json";
const defaultSettings = Schema.decodeSync(ClientSettingsSchema)({});
const layer = Layer.merge(NodeServices.layer, TestClock.layer());

const makeSettings = () => {
  let saved = Option.none<ClientSettings>();
  return {
    layer: Layer.succeed(DesktopClientSettings.DesktopClientSettings, {
      get: Effect.sync(() => saved),
      set: (next) =>
        Effect.sync(() => {
          saved = Option.some(next);
        }),
    }),
    oncePerDay: () => Option.getOrNull(saved)?.desktopUpdatesOncePerDay ?? null,
    choose: (desktopUpdatesOncePerDay: boolean) => {
      saved = Option.some({
        ...defaultSettings,
        desktopUpdatesOncePerDay,
      });
    },
  };
};

/** A computer whose state folder holds `files`; `start` is one start of the app on it. */
const makeComputer = Effect.fn(function* (files: Readonly<Record<string, string>> = {}) {
  const fileSystem = yield* FileSystem.FileSystem;
  const home = yield* fileSystem.makeTempDirectoryScoped({ prefix: "t3-update-pace-" });
  yield* fileSystem.makeDirectory(`${home}/userdata`, { recursive: true });
  for (const [name, text] of Object.entries(files)) {
    yield* fileSystem.writeFileString(`${home}/userdata/${name}`, text);
  }
  const settings = makeSettings();
  const start = ForkUpdatePace.make.pipe(
    Effect.provide(
      DesktopEnvironment.layer({
        dirname: "/repo/apps/desktop/src",
        homeDirectory: home,
        platform: "darwin",
        processArch: "arm64",
        appVersion: build(0),
        appPath: "/repo",
        isPackaged: true,
        resourcesPath: "/missing/resources",
        runningUnderArm64Translation: false,
      }).pipe(
        Layer.provide(DesktopConfig.layerTest({ T3CODE_HOME: home })),
        Layer.merge(settings.layer),
      ),
    ),
  );
  return { start, settings };
});

const showing = (version: string) =>
  Effect.gen(function* () {
    const harness = makeHarness({ appVersion: build(0) });
    const state = yield* Effect.flatMap(DesktopUpdates.DesktopUpdates, (u) => u.getState).pipe(
      Effect.provide(harness.layer),
    );
    return { ...state, status: "available", availableVersion: version } as const;
  });

describe("how often the desktop app offers an update", () => {
  it.effect("offers one build a day unless the person asks", () => {
    let newest = 1;
    const settings = makeSettings();
    const harness = makeHarness({
      appVersion: build(0),
      env: { T3CODE_HOME: "/new-install" },
      checkForUpdates: Effect.sync(() =>
        harness.emit("update-available", { version: build(newest) }),
      ),
      downloadUpdate: Effect.sync(() =>
        harness.emit("update-downloaded", { version: build(newest) }),
      ),
    });
    harness.deletedFiles.add(`/new-install/userdata/${PORT_FILE}`);
    return Effect.scoped(
      Effect.gen(function* () {
        const updates = yield* DesktopUpdates.DesktopUpdates;
        const downloaded = Effect.map(updates.getState, (state) => state.downloadedVersion);
        yield* updates.configure;
        yield* TestClock.adjust("15 seconds");
        assert.equal(yield* downloaded, build(1));
        newest = 2;
        yield* TestClock.adjust("20 hours");
        assert.equal(harness.checkCount(), 1);

        yield* updates.check("web-ui");
        yield* updates.download;
        assert.equal(yield* downloaded, build(2));
        newest = 3;
        yield* TestClock.adjust("23 hours");
        assert.equal(yield* downloaded, build(2));
        yield* TestClock.adjust("2 hours");
        assert.equal(yield* downloaded, build(3));
      }),
    ).pipe(
      Effect.provide(
        Layer.merge(TestClock.layer(), harness.layer.pipe(Layer.provide(settings.layer))),
      ),
    );
  });

  it.effect("remembers the day's offer over a restart", () =>
    Effect.gen(function* () {
      const { start, settings } = yield* makeComputer();
      const state = yield* showing(build(1));
      yield* Effect.flatMap(start, (pace) => pace.noteOffer(state));
      assert.equal(settings.oncePerDay(), null);

      const idle = { ...state, status: "idle", availableVersion: null } as const;
      const restarted = yield* start;
      assert.isTrue(yield* restarted.holds(idle));
      settings.choose(false);
      assert.isFalse(yield* restarted.holds(idle));
      settings.choose(true);
      yield* TestClock.adjust("24 hours");
      assert.isFalse(yield* restarted.holds(idle));
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );

  it.effect("keeps every build for an app that ran a fork build before, asked once", () =>
    Effect.gen(function* () {
      const { start, settings } = yield* makeComputer({ [PORT_FILE]: '{"port":3773}\n' });
      yield* start;
      assert.equal(settings.oncePerDay(), false);
      settings.choose(true);
      yield* start;
      assert.equal(settings.oncePerDay(), true);
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );

  it.effect("reads a cut-off pace file as no offer yet and leaves the setting alone", () =>
    Effect.gen(function* () {
      const { start, settings } = yield* makeComputer({
        [PORT_FILE]: '{"port":3773}\n',
        [PACE_FILE]: '{"lastOffer":{"vers',
      });
      const idle = {
        ...(yield* showing(build(1))),
        status: "idle",
        availableVersion: null,
      } as const;
      const pace = yield* start;
      assert.isFalse(yield* pace.holds(idle));
      assert.equal(settings.oncePerDay(), null);
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );
});
