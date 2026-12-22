import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import * as NetService from "@t3tools/shared/Net";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";

import * as DesktopEnvironment from "./DesktopEnvironment.ts";
import * as ForkDesktopBackendPort from "./forkDesktopBackendPort.ts";

const layerNet = (taken: ReadonlyArray<string>) =>
  Layer.succeed(NetService.NetService, {
    canListenOnHost: (port, host) => Effect.succeed(!taken.includes(`${host}:${port}`)),
    probeListenOnHost: () => Effect.die("unexpected probeListenOnHost"),
    isPortAvailableOnLoopback: () => Effect.die("unexpected isPortAvailableOnLoopback"),
    hasListenerOnHost: () => Effect.die("unexpected hasListenerOnHost"),
    reserveLoopbackPort: () => Effect.die("unexpected reserveLoopbackPort"),
    findAvailablePort: () => Effect.die("unexpected findAvailablePort"),
  } satisfies NetService.NetService["Service"]);

const inStateDir = <A>(
  taken: ReadonlyArray<string>,
  run: (
    stateDir: string,
  ) => Effect.Effect<
    A,
    never,
    | DesktopEnvironment.DesktopEnvironment
    | NetService.NetService
    | FileSystem.FileSystem
    | Path.Path
  >,
) =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const stateDir = path.join(yield* fileSystem.makeTempDirectoryScoped(), "userdata");
    return yield* run(stateDir).pipe(
      Effect.provideService(DesktopEnvironment.DesktopEnvironment, {
        stateDir,
      } as DesktopEnvironment.DesktopEnvironment["Service"]),
      Effect.provide(layerNet(taken)),
    );
  }).pipe(Effect.scoped, Effect.provide(NodeServices.layer));

const writeStored = (stateDir: string, text: string) =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    yield* fileSystem.makeDirectory(stateDir, { recursive: true });
    yield* fileSystem.writeFileString(`${stateDir}/fork-desktop-backend-port.json`, text);
  }).pipe(Effect.provide(NodeServices.layer), Effect.orDie);

describe("forkDesktopBackendPort", () => {
  it.effect("reuses the port it remembered on a first start when it is free on every host", () =>
    inStateDir([], () =>
      Effect.gen(function* () {
        yield* ForkDesktopBackendPort.remember(3774);

        assert.deepEqual(
          yield* ForkDesktopBackendPort.storedSelection(),
          Option.some({ port: 3774, selectedByScan: false } as const),
        );
      }),
    ),
  );

  it.effect("leaves the choice to the scan when another process holds the stored port", () =>
    inStateDir(["127.0.0.1:3774"], (stateDir) =>
      Effect.gen(function* () {
        yield* writeStored(stateDir, `{"port":3774}\n`);

        assert.isTrue(Option.isNone(yield* ForkDesktopBackendPort.storedSelection()));
      }),
    ),
  );

  it.effect("treats a missing, empty, cut-off or out-of-range file as no stored port", () =>
    inStateDir([], (stateDir) =>
      Effect.gen(function* () {
        const results = [yield* ForkDesktopBackendPort.storedSelection()];
        for (const text of ["", `{"port":37`, `{"port":0}`, `{"port":70000}`]) {
          yield* writeStored(stateDir, text);
          results.push(yield* ForkDesktopBackendPort.storedSelection());
        }

        assert.deepEqual(results.map(Option.isNone), [true, true, true, true, true]);
      }),
    ),
  );
});
