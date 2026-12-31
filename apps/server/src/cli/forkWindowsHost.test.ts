import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as NetService from "@t3tools/shared/Net";
import * as ConfigProvider from "effect/ConfigProvider";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as TestConsole from "effect/testing/TestConsole";
import { Command } from "effect/cli";

import packageJson from "../../package.json" with { type: "json" };
import * as BootService from "../cloud/bootService.ts";
import * as CliState from "../cloud/CliState.ts";
import { UpConnectHooks, upCommand } from "./up.ts";

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer, NetService.layer))(
  "t3 up with T3 Connect",
  (it) => {
    it.effect(
      "resumes headless Windows publishing after an interrupted install and rechecks the live host on repeat",
      () =>
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-up-boot-" });
          const events: string[] = [];
          let installed = false;
          const service = BootService.BootService.of({
            status: Effect.sync(() => ({
              supported: true,
              installed,
              current: installed,
              alwaysOn: installed,
              unitPath: "task.xml",
              logPath: "service.log",
            })),
            install: (options) =>
              Effect.gen(function* () {
                expect(options?.alwaysOn).toBe(true);
                events.push("install");
                if (events.length === 2)
                  return yield* new BootService.BootServiceCommandError({ step: "cancelled" });
                installed = true;
                return { baseDir, program: ["t3"], unitPath: "task.xml", logPath: "service.log" };
              }),
            restart: Effect.die("unexpected restart"),
            withStopped: (operation) => operation,
            uninstall: Effect.succeed(false),
          });
          const run = () =>
            Command.runWith(upCommand, { version: packageJson.version })([
              "--base-dir",
              baseDir,
              "--always-on",
            ]).pipe(
              Effect.provideService(BootService.BootService, service),
              Effect.provideService(UpConnectHooks, {
                hasCloudPublicConfig: true,
                windows: {
                  check: () => Effect.undefined,
                  canResume: Effect.succeed(true),
                  reach: () =>
                    Effect.sync(() => {
                      events.push("reach");
                      return undefined;
                    }),
                  provider: () =>
                    Effect.sync(() => {
                      events.push("provider");
                      return undefined;
                    }),
                },
                linkEnvironmentForConnect: (options) =>
                  Effect.gen(function* () {
                    expect(options.headless).toBe(true);
                    expect(options.publishOnly).not.toBe(true);
                    events.push("link");
                    yield* CliState.setCliDesiredCloudLink(true, "managed");
                    return { identity: null };
                  }),
                disconnectCloud: () => Effect.die("must keep the unfinished link"),
              }),
              Effect.provideService(HostProcess.Environment, {}),
              Effect.provide(
                Layer.mergeAll(
                  ConfigProvider.layer(ConfigProvider.fromEnv({ env: {} })),
                  Layer.fresh(TestConsole.layer),
                  FetchHttpClient.layer,
                ),
              ),
            );
          expect((yield* run().pipe(Effect.exit))._tag).toBe("Failure");
          yield* run();
          yield* run();
          expect(events).toEqual([
            "link",
            "install",
            "install",
            "reach",
            "provider",
            "reach",
            "provider",
          ]);
          expect(yield* fs.readFileString(`${baseDir}/service.env`)).toBe("T3CODE_LAN=false\n");
        }),
    );
  },
);
