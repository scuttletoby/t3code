/**
 * Fork: with the server setting `updateCommand` set (the go-live kit's bin/t3-golive-update), every
 * update but a stage-only one goes to that command, which installs and restarts T3 or refuses.
 * It keeps one run at a time itself, so nothing here stays "in progress" after it answers.
 */
import {
  ServerSelfUpdateError,
  type ServerSelfUpdateProgressStage,
  type ServerSelfUpdateResult,
} from "@t3tools/contracts/server";
import { cliReleaseChannelOf } from "@t3tools/shared/cliRelease";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import packageJson from "../../package.json" with { type: "json" };
import { ServerSelfUpdate } from "../cloud/selfUpdate.ts";
import { ServiceLauncherRejectedError } from "../cloud/serviceLauncherClient.ts";
import * as ServerConfig from "../config.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import { managedUpdateRefusal } from "../policy/managedUpdates.ts";
import * as ProcessRunner from "../processRunner.ts";
import * as ServerSettings from "../serverSettings.ts";

/** Who asked: a person or client ("manual") or automatic updates. */
export type UpdateOrigin = "manual" | "automatic";

/** How long `updateCommand` may take to accept or refuse an update. */
const UPDATE_COMMAND_TIMEOUT_MS = 120_000;
const UPDATE_COMMAND_MAX_OUTPUT_BYTES = 16 * 1024;

/**
 * The command's answer. Exit 0: it took the update over (it restarts this server itself).
 * Anything else refuses, with its first line.
 */
function updateCommandRefusal(result: {
  readonly code: number | null;
  readonly stdout: string;
  readonly stderr: string;
  readonly timedOut: boolean;
}): string | null {
  if (result.timedOut) return "The update command (updateCommand) did not answer in time.";
  if (result.code === 0) return null;
  const said = `${result.stdout}\n${result.stderr}`
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line !== "");
  return said === undefined
    ? `The update command (updateCommand) refused the update (exit ${result.code ?? "signal"}).`
    : said.slice(0, 500);
}

const failWith = (reason: string, cause?: unknown) =>
  cause === undefined
    ? new ServerSelfUpdateError({ reason })
    : new ServerSelfUpdateError({ reason, cause });

/** Upstream's self update, with every update but a stage-only one going to `updateCommand` when set. */
export const throughUpdateCommand = Effect.fn("golive.through_update_command")(function* (
  inner: ServerSelfUpdate["Service"],
  origin: UpdateOrigin,
) {
  const settings = yield* ServerSettings.ServerSettingsService;
  const runner = yield* ProcessRunner.ProcessRunner;
  const policy = yield* ManagedPolicy.ManagedPolicy;
  const serverConfig = yield* ServerConfig.ServerConfig;
  const path = yield* Path.Path;

  const hand = Effect.fn("golive.hand_to_update_command")(function* (
    command: string,
    targetVersion: string,
    reportProgress: (
      stage: ServerSelfUpdateProgressStage,
    ) => Effect.Effect<void, ServerSelfUpdateError>,
    onHandoffAccepted: () => Effect.Effect<void>,
  ) {
    const policyRefusal = managedUpdateRefusal(policy.document, cliReleaseChannelOf(targetVersion));
    if (policyRefusal !== undefined) return yield* failWith(policyRefusal);
    if (!path.isAbsolute(command))
      return yield* failWith("updateCommand must be an absolute path.");
    yield* reportProgress("installing");
    const result = yield* runner
      .run({
        command,
        args: [],
        cwd: serverConfig.baseDir,
        timeout: UPDATE_COMMAND_TIMEOUT_MS,
        timeoutBehavior: "timedOutResult",
        maxOutputBytes: UPDATE_COMMAND_MAX_OUTPUT_BYTES,
        outputMode: "truncate",
        env: {
          T3CODE_UPDATE_CURRENT_VERSION: packageJson.version,
          T3CODE_UPDATE_TARGET_VERSION: targetVersion,
          T3CODE_UPDATE_ORIGIN: origin,
        },
      })
      .pipe(
        Effect.mapError((error) =>
          failWith(`The update command (updateCommand) could not run (${error._tag}).`, error),
        ),
      );
    const refusal = updateCommandRefusal({ ...result, code: result.code ?? null });
    if (refusal !== null) {
      // A refusal is a rejection: no restart is coming (automatic updates let new work start
      // again). A command that timed out may still go on, as a launcher whose answer was lost.
      return yield* result.timedOut
        ? failWith(refusal)
        : failWith(refusal, new ServiceLauncherRejectedError({ targetVersion, reason: refusal }));
    }
    yield* onHandoffAccepted();
    yield* Effect.logInfo("Server update handed to the update command.", { targetVersion, origin });
    return { targetVersion, method: "boot-service" } satisfies ServerSelfUpdateResult;
  });

  const update: ServerSelfUpdate["Service"]["update"] = (
    input,
    reportProgress = () => Effect.void,
    onHandoffAccepted = () => Effect.void,
  ) =>
    input.stageOnly === true
      ? inner.update(input, reportProgress, onHandoffAccepted)
      : settings.getSettings.pipe(
          Effect.mapError((error) =>
            failWith("Could not read the settings to see who installs updates here.", error),
          ),
          Effect.flatMap(({ updateCommand }) =>
            updateCommand === ""
              ? inner.update(input, reportProgress, onHandoffAccepted)
              : hand(updateCommand, input.targetVersion.trim(), reportProgress, onHandoffAccepted),
          ),
        );
  return ServerSelfUpdate.of({ ...inner, update });
});

/** The /ws route's self update: a person's or a client's request. */
export const layer = Layer.effect(
  ServerSelfUpdate,
  ServerSelfUpdate.pipe(Effect.flatMap((inner) => throughUpdateCommand(inner, "manual"))),
).pipe(Layer.provide(ProcessRunner.layer));
