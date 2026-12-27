import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientResponse from "effect/http/HttpClientResponse";

import type * as DesktopBackendManager from "../backend/DesktopBackendManager.ts";
import * as ElectronPowerMonitor from "../electron/ElectronPowerMonitor.ts";
import * as DesktopEnvironment from "./DesktopEnvironment.ts";
import * as ForkMachineDrainOnSleep from "./forkMachineDrainOnSleep.ts";

const TOKEN = new Uint8Array([1, 2, 3, 4]);

interface Sent {
  readonly url: string;
  readonly authorization: string | undefined;
  readonly body: unknown;
}

/** Installs the caller on a ready backend; `power` fires a sleep or wake as Electron would. */
const installed = () =>
  Effect.gen(function* () {
    const fileSystem = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const stateDir = yield* fileSystem.makeTempDirectoryScoped();
    yield* fileSystem.makeDirectory(path.join(stateDir, "secrets"));
    yield* fileSystem.writeFile(path.join(stateDir, "secrets", "machine-drain-token.bin"), TOKEN);
    const sent = yield* Queue.unbounded<Sent>();
    const listeners = new Map<string, () => void>();
    const backend = {
      waitForReady: () => Effect.succeed(true),
      currentConfig: Effect.succeedSome({ httpBaseUrl: new URL("http://127.0.0.1:3774/") }),
    } as unknown as DesktopBackendManager.DesktopBackendInstance;
    yield* ForkMachineDrainOnSleep.install(backend).pipe(
      Effect.provideService(DesktopEnvironment.DesktopEnvironment, {
        stateDir,
      } as DesktopEnvironment.DesktopEnvironment["Service"]),
      Effect.provide(
        Layer.mergeAll(
          Layer.succeed(
            ElectronPowerMonitor.ElectronPowerMonitor,
            ElectronPowerMonitor.ElectronPowerMonitor.of({
              isOnBatteryPower: Effect.succeed(false),
              getSystemIdleTime: Effect.succeed(0),
              getSystemIdleState: () => Effect.succeed("active"),
              getCurrentThermalState: Effect.succeed("nominal"),
              onSimpleEvent: (eventName, listener) =>
                Effect.sync(() => void listeners.set(eventName, listener)),
              onThermalStateChange: () => Effect.void,
              onSpeedLimitChange: () => Effect.void,
            }),
          ),
          Layer.succeed(
            HttpClient.HttpClient,
            HttpClient.make((request) =>
              Effect.gen(function* () {
                const body =
                  request.body._tag === "Uint8Array"
                    ? JSON.parse(new TextDecoder().decode(request.body.body))
                    : null;
                yield* Queue.offer(sent, {
                  url: request.url,
                  authorization: request.headers.authorization,
                  body,
                });
                return HttpClientResponse.fromWeb(request, new Response("{}", { status: 200 }));
              }),
            ),
          ),
        ),
      ),
    );
    return { sent, power: (eventName: "suspend" | "resume") => listeners.get(eventName)!() };
  });

describe("forkMachineDrainOnSleep (issue 884)", () => {
  it.effect("a start ends a sleep's drain; a sleep drains and its wake ends only that", () =>
    Effect.gen(function* () {
      const { sent, power } = yield* installed();
      const authorization = `Bearer ${Base64Url.encode(TOKEN)}`;
      // Starting is a wake: a sleep's drain left by a crash while asleep ends.
      assert.deepStrictEqual(yield* Queue.take(sent), {
        url: "http://127.0.0.1:3774/api/fork/machine-drain/end",
        authorization,
        body: { onlyTrigger: "sleep" },
      });
      power("suspend");
      power("resume");
      assert.deepStrictEqual(yield* Queue.take(sent), {
        url: "http://127.0.0.1:3774/api/fork/machine-drain/start",
        authorization,
        body: { by: "this machine's sleep (desktop)", trigger: "sleep" },
      });
      // The wake names the sleep's trigger, so an owner's drain stays on.
      assert.deepStrictEqual((yield* Queue.take(sent)).body, { onlyTrigger: "sleep" });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );
});
