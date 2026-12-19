import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import { ServerSelfUpdate } from "../cloud/selfUpdate.ts";
import { ServiceLauncherRejectedError } from "../cloud/serviceLauncherClient.ts";
import * as ServerConfig from "../config.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ProcessRunner from "../processRunner.ts";
import * as ServerSettings from "../serverSettings.ts";
import { throughUpdateCommand, type UpdateOrigin } from "./updateCommand.ts";

const COMMAND = "/opt/golive/bin/t3-golive-update";

const harness = (options: {
  readonly updateCommand: string;
  readonly code?: number;
  readonly stdout?: string;
  readonly origin?: UpdateOrigin;
}) =>
  Effect.gen(function* () {
    const calls: string[] = [];
    const envs: Array<NodeJS.ProcessEnv | undefined> = [];
    const inner = {
      update: (input: { readonly targetVersion: string }) =>
        Effect.sync(() => {
          calls.push("upstream");
          return { targetVersion: input.targetVersion, method: "boot-service" as const };
        }),
    } as unknown as ServerSelfUpdate["Service"];
    const runner = ProcessRunner.ProcessRunner.of({
      run: (input) =>
        Effect.sync(() => {
          calls.push(`command ${input.command}`);
          envs.push(input.env);
          return {
            stdout: options.stdout ?? "",
            stderr: "",
            code: ChildProcessSpawner.ExitCode(options.code ?? 0),
            timedOut: false,
            stdoutTruncated: false,
            stderrTruncated: false,
            stdoutInvalidUtf8: false,
            stderrInvalidUtf8: false,
          };
        }),
    });
    const routed = yield* throughUpdateCommand(inner, options.origin ?? "manual").pipe(
      Effect.provide(
        Layer.mergeAll(
          Layer.succeed(ProcessRunner.ProcessRunner, runner),
          ServerSettings.layerTest({ updateCommand: options.updateCommand }),
          ManagedPolicy.layerTest(),
          ServerConfig.layerTest(process.cwd(), { prefix: "t3code-update-command-test-" }),
        ),
      ),
    );
    return { routed, calls, envs };
  });

it.layer(NodeServices.layer)("updateCommand", (it) => {
  it.effect(
    "hands every update but a stage-only one to updateCommand, which accepts or refuses",
    () =>
      Effect.gen(function* () {
        const unset = yield* harness({ updateCommand: "" });
        yield* unset.routed.update({ targetVersion: "1.1.0" });
        expect(unset.calls).toEqual(["upstream"]);

        const accepts = yield* harness({ updateCommand: COMMAND });
        let accepted = false;
        const result = yield* accepts.routed.update({ targetVersion: " 1.1.0 " }, undefined, () =>
          Effect.sync(() => (accepted = true)),
        );
        expect(result).toEqual({ targetVersion: "1.1.0", method: "boot-service" });
        expect(accepted).toBe(true);
        expect(accepts.envs[0]).toMatchObject({
          T3CODE_UPDATE_TARGET_VERSION: "1.1.0",
          T3CODE_UPDATE_ORIGIN: "manual",
        });
        // A stage-only request downloads for later and installs nothing: upstream's.
        yield* accepts.routed.update({ targetVersion: "1.1.0", stageOnly: true });
        expect(accepts.calls).toEqual([`command ${COMMAND}`, "upstream"]);

        const refuses = yield* harness({
          updateCommand: COMMAND,
          code: 1,
          stdout: "golive: another golive run is active: switch (pid 42)\n",
          origin: "automatic",
        });
        const error = yield* refuses.routed.update({ targetVersion: "1.1.0" }).pipe(Effect.flip);
        expect(error.reason).toBe("golive: another golive run is active: switch (pid 42)");
        // A refusal is a rejection: no restart is coming.
        expect(error.cause).toBeInstanceOf(ServiceLauncherRejectedError);
        expect(refuses.envs[0]?.T3CODE_UPDATE_ORIGIN).toBe("automatic");
        expect(refuses.calls).toEqual([`command ${COMMAND}`]);
      }),
  );
});
