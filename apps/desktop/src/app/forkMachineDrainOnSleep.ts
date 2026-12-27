// Fork (issue 884): this machine's sleep drains its local backend and the wake ends that drain, so
// placement sends new work elsewhere while the lid is closed. The server's drain route
// (apps/server/src/fork/machineDrain.ts) keeps an owner's drain through a wake.
import * as Base64Url from "effect/encoding/Base64Url";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";

import type * as DesktopBackendManager from "../backend/DesktopBackendManager.ts";
import * as ElectronPowerMonitor from "../electron/ElectronPowerMonitor.ts";
import * as DesktopEnvironment from "./DesktopEnvironment.ts";
import * as DesktopObservability from "./DesktopObservability.ts";

// The server's MACHINE_DRAIN_TOKEN_SECRET in its secrets folder, which is under the shared state dir.
const TOKEN_FILE = ["secrets", "machine-drain-token.bin"] as const;
const READY_WAIT = Duration.minutes(2);
const REQUEST_TIMEOUT = Duration.seconds(10);
const SLEEP_BY = "this machine's sleep (desktop)";

type PowerChange = "sleep" | "wake";

const { logInfo, logWarning } = DesktopObservability.makeComponentLogger("machine-drain");

const send = Effect.fn("ForkMachineDrainOnSleep.send")(function* (
  backend: DesktopBackendManager.DesktopBackendInstance,
  change: PowerChange,
) {
  if (!(yield* backend.waitForReady(READY_WAIT))) {
    return yield* logWarning("the local backend is not ready; this sleep or wake is not sent", {
      change,
    });
  }
  const config = yield* backend.currentConfig;
  if (Option.isNone(config)) return;
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  const token = yield* fileSystem
    .readFile(path.join(environment.stateDir, ...TOKEN_FILE))
    .pipe(Effect.option);
  // An older backend, or one not in this state dir (a WSL backend), has no drain to call.
  if (Option.isNone(token)) return;
  const route = change === "sleep" ? "start" : "end";
  const request = HttpClientRequest.post(
    new URL(`api/fork/machine-drain/${route}`, config.value.httpBaseUrl),
    { headers: { authorization: `Bearer ${Base64Url.encode(token.value)}` } },
  ).pipe(
    HttpClientRequest.bodyJsonUnsafe(
      change === "sleep" ? { by: SLEEP_BY, trigger: "sleep" } : { onlyTrigger: "sleep" },
    ),
  );
  const response = yield* (yield* HttpClient.HttpClient)
    .execute(request)
    .pipe(Effect.timeout(REQUEST_TIMEOUT));
  const answer = yield* response.text;
  yield* logInfo("machine drain answered this machine's sleep or wake", {
    change,
    status: response.status,
    answer,
  });
});

/**
 * Sends each sleep and wake to the local backend, one at a time and in order. Starting counts as a
 * wake: a sleep's drain whose wake never came (the app quit or crashed asleep) ends here.
 */
export const install = Effect.fn("ForkMachineDrainOnSleep.install")(function* (
  backend: DesktopBackendManager.DesktopBackendInstance,
) {
  const powerMonitor = yield* ElectronPowerMonitor.ElectronPowerMonitor;
  const changes = yield* Queue.unbounded<PowerChange>();
  yield* Queue.offer(changes, "wake");
  yield* powerMonitor.onSimpleEvent("suspend", () => Queue.offerUnsafe(changes, "sleep"));
  yield* powerMonitor.onSimpleEvent("resume", () => Queue.offerUnsafe(changes, "wake"));
  yield* Queue.take(changes).pipe(
    Effect.flatMap((change) =>
      send(backend, change).pipe(
        Effect.catchCause((cause) =>
          logWarning("machine drain could not be told of this machine's sleep or wake", {
            change,
            cause,
          }),
        ),
      ),
    ),
    Effect.forever,
    Effect.forkScoped,
  );
});
