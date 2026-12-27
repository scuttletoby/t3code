/**
 * Fork: not every release has a build for every system, and a desktop app refuses a build older than
 * the asking app's version even when it is newer than its own. So this server asks a second time.
 * With nothing newer the answer stays a refusal (an older app would call a success "relaunched"),
 * and clients are told not to offer an update until the desktop app finds a newer build.
 */
import { nothingNewerVersion } from "@t3tools/contracts/rpc";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import packageJson from "../../package.json" with { type: "json" };
import { ServerSelfUpdate } from "../cloud/selfUpdate.ts";
import { DesktopTelemetryReceiver } from "../resourceTelemetry/DesktopTelemetryReceiver.ts";
import { OwnerViews } from "./ownerViews/ownerViewsRpc.ts";

/**
 * The refusals in apps/desktop's DesktopRemoteUpdates.ts that a second request can answer;
 * forkRemoteUpdateNoBuild.test.ts pins them. The desktop app keeps a prepared update for the target
 * it was asked for, so a repeated request finds the second request's one "in progress".
 */
const asksAgain = (reason: string, version: string) =>
  reason === `The desktop app found no build of ${version}.` ||
  reason === "A prepared desktop update is already in progress.";

/**
 * From the first such answer on: what the desktop app last reported, which it does at each change
 * and at least after its hourly check. A build added to a release later ends it, as does a restart.
 */
export const tellClients = Effect.gen(function* () {
  const receiver = yield* DesktopTelemetryReceiver;
  const views = yield* OwnerViews;
  yield* views.register({
    newestBuild: Effect.scoped(receiver.desktopUpdates).pipe(
      Effect.map(({ latest }) => ({
        nothingNewer: Option.exists(
          latest,
          ({ state }) => state.availableVersion === null && state.downloadedVersion === null,
        ),
      })),
    ),
  });
});

export const installsNewestSystemBuild = (
  inner: ServerSelfUpdate["Service"],
  runningVersion: string,
  onNothingNewer: Effect.Effect<void>,
): ServerSelfUpdate["Service"] => {
  const update: ServerSelfUpdate["Service"]["update"] = Effect.fn(
    "fork.newest_system_build.update",
  )(function* (input, reportProgress, onHandoffAccepted) {
    return yield* inner.update(input, reportProgress, onHandoffAccepted).pipe(
      Effect.catchIf(
        // A track switch checked the database against its own release only, so it stays refused.
        (error) => input.channel === undefined && asksAgain(error.reason, input.targetVersion),
        Effect.fnUntraced(function* (error) {
          yield* Effect.logInfo("Desktop update refused; asking for the newest build there is.", {
            reason: error.reason,
            runningVersion,
          });
          // The target is the oldest build the desktop app accepts, so the running version takes
          // any newer build and never an older one.
          return yield* inner.update(
            { ...input, targetVersion: runningVersion },
            reportProgress,
            onHandoffAccepted,
          );
        }),
      ),
      Effect.tapError((error) =>
        nothingNewerVersion(error) === null ? Effect.void : onNothingNewer,
      ),
    );
  });
  return ServerSelfUpdate.of({ ...inner, update });
};

export const layer = Layer.effect(
  ServerSelfUpdate,
  Effect.gen(function* () {
    const inner = yield* ServerSelfUpdate;
    const context = yield* Effect.context<DesktopTelemetryReceiver | OwnerViews>();
    return installsNewestSystemBuild(
      inner,
      packageJson.version,
      Effect.provideContext(tellClients, context),
    );
  }),
);
