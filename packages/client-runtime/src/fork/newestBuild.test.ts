import { expect, it } from "@effect/vitest";
import {
  FORK_OWNER_READ_METHOD,
  type ForkOwnerReadAnswer,
  nothingNewerText,
  runsNewestBuild,
  WS_METHODS,
} from "@t3tools/contracts/rpc";
import { ServerSelfUpdateError } from "@t3tools/contracts/server";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { vi } from "vite-plus/test";

import { doStep, Host } from "../../testkit/story/Actors.ts";
import {
  atomRegistry,
  awaitAtom,
  makeAtomRuntime,
  useFakePollingTimers,
} from "../../testkit/story/Runner.ts";
import * as Story from "../../testkit/story/Story.ts";
import * as EnvironmentServers from "../state/environmentServers.ts";
import { runAtomCommand } from "../state/runtime.ts";
import { createServerEnvironmentAtoms } from "../state/server.ts";
import { createEnvironmentSessionAtoms } from "../state/session.ts";

const encodeError = Schema.encodeSync(ServerSelfUpdateError);

it.effect(
  "ends an update with nothing newer normally and holds the offer until a build appears",
  () => {
    const host = Host.define("env-newest-build", {
      label: "Mac",
      httpBaseUrl: "https://newest-build.example.test",
      serverVersion: "0.0.30",
      capabilities: {
        repositoryIdentity: true,
        connectionProbe: true,
        serverSelfUpdate: "desktop-managed",
        desktopAppUpdate: true,
      },
    });
    const environmentId = host.environmentId;
    return Story.make({ name: "newest-build", hosts: [host] })(
      Story.Server.connect(host),
      doStep("update, then wait for a build", (state) =>
        Effect.gen(function* () {
          yield* useFakePollingTimers();
          let answer: ForkOwnerReadAnswer = { view: "unavailable", why: "not_run" };
          let reason = "sha512 checksum mismatch";
          state
            .host(host)
            .setRpcHandler(FORK_OWNER_READ_METHOD, ({ socket, request }) =>
              Effect.sync(() => socket.sendExitSuccess(request.id, answer)),
            );
          state
            .host(host)
            .setRpcHandler(WS_METHODS.serverUpdateServer, ({ socket, request }) =>
              Effect.sync(() =>
                socket.sendExitFail(request.id, encodeError(new ServerSelfUpdateError({ reason }))),
              ),
            );
          const runtime = yield* makeAtomRuntime(state, EnvironmentServers.layer({}));
          const atoms = createServerEnvironmentAtoms(runtime, {
            initialConfigValueAtom: createEnvironmentSessionAtoms(runtime).initialConfigValueAtom,
          });
          const registry = yield* atomRegistry();
          const configAtom = atoms.configValueAtom(environmentId);
          yield* AtomRegistry.mount(registry, configAtom);
          yield* awaitAtom(registry, configAtom, (config) => config !== null);
          const update = Effect.promise(() =>
            runAtomCommand(
              registry,
              atoms.updateServer,
              { environmentId, input: { targetVersion: "0.0.31" } },
              { reportFailure: false },
            ),
          );

          // A real failure still is one, and is offered again.
          expect((yield* update)._tag).toBe("Failure");
          expect(registry.get(atoms.updateStateAtom(environmentId)).status).toBe("failed");
          expect(runsNewestBuild(registry.get(configAtom))).toBe(false);

          reason = "The T3 Code desktop app on this machine is already up to date on 0.0.30.";
          answer = { view: "newestBuild", read: { nothingNewer: true } };
          const result = yield* update;
          expect(result._tag === "Success" && nothingNewerText(result.value)).toBe(
            "Already on the newest version there is for this machine (0.0.30).",
          );
          expect(registry.get(atoms.updateStateAtom(environmentId))).toEqual({ status: "idle" });
          yield* awaitAtom(registry, configAtom, runsNewestBuild);

          // The machine's own check finds a build added to the release later.
          answer = { view: "newestBuild", read: { nothingNewer: false } };
          yield* Effect.promise(() => vi.advanceTimersByTimeAsync(5 * 60_000));
          yield* awaitAtom(registry, configAtom, (config) => !runsNewestBuild(config));
        }),
      ),
    );
  },
);
