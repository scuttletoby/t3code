/**
 * Fork: not every release has a build for every system. The asking app names its own
 * version, and a desktop app whose feed has only an older build refuses it, even when that build is
 * newer than the one it runs. Upstream's DesktopRemoteUpdates.ts does not change: this server,
 * on the machine to update, asks its desktop app a second time.
 */
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import packageJson from "../../package.json" with { type: "json" };
import { ServerSelfUpdate } from "../cloud/selfUpdate.ts";

/**
 * The refusals in apps/desktop's DesktopRemoteUpdates.ts that a second request can answer;
 * forkRemoteUpdateNoBuild.test.ts pins them. The desktop app keeps a prepared update for the target
 * it was asked for, so a repeated request finds the second request's one "in progress".
 */
const asksAgain = (reason: string, version: string) =>
  reason === `The desktop app found no build of ${version}.` ||
  reason === "A prepared desktop update is already in progress.";

export const installsNewestSystemBuild = (
  inner: ServerSelfUpdate["Service"],
  runningVersion: string,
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
    );
  });
  return ServerSelfUpdate.of({ ...inner, update });
};

export const layer = Layer.effect(
  ServerSelfUpdate,
  Effect.map(ServerSelfUpdate, (inner) => installsNewestSystemBuild(inner, packageJson.version)),
);
