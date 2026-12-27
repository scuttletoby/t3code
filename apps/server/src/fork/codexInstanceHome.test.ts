import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { CodexSettings } from "@t3tools/contracts/settings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as PubSub from "effect/PubSub";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import type { ProviderInstance } from "@t3tools/provider-core/server/driver";

import * as ServerConfig from "../config.ts";
import {
  CodexShadowHomeFileSystemError,
  materializeCodexShadowHome,
  resolveCodexHomeLayout,
} from "../provider/Drivers/CodexHomeLayout.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import { deriveProviderInstanceConfigMap } from "../provider/ProviderInstanceRegistryHydration.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as TerminalManager from "../terminal/Manager.ts";
import * as ForkCodexHome from "./codexInstanceHome.ts";
import * as KeptShadowHomes from "./codexKeptShadowHomes.ts";

const existingSetup = {
  ...Schema.decodeSync(CodexSettings)({}),
  setupMode: "existing" as const,
};

// Windows without Developer Mode: every symlink fails.
const withoutSymlinks = <A, E, R>(effect: Effect.Effect<A, E, R>) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    return yield* effect.pipe(
      Effect.provideService(
        FileSystem.FileSystem,
        FileSystem.FileSystem.of({
          ...fs,
          symlink: () =>
            Effect.fail(
              PlatformError.systemError({
                _tag: "PermissionDenied",
                module: "FileSystem",
                method: "symlink",
                description: "EPERM: operation not permitted, symlink",
              }),
            ),
        }),
      ),
    );
  });

const layer = ServerConfig.layerTest(process.cwd(), { prefix: "t3-fork-codex-home-" }).pipe(
  Layer.provideMerge(NodeServices.layer),
);

it.layer(layer)("fork Codex instance home", (it) => {
  const sharedHomeIn = Effect.fn(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const tempDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-fork-codex-home-" });
    const sharedHome = path.join(tempDir, "shared");
    yield* fs.makeDirectory(sharedHome, { recursive: true });
    return { fs, path, sharedHome, homeConfig: { ...existingSetup, homePath: sharedHome } };
  });
  const shadowOf = Effect.fn(function* (instanceId: string) {
    const { stateDir } = yield* ServerConfig.ServerConfig;
    const path = yield* Path.Path;
    return path.resolve(path.join(stateDir, "providers", "codex", instanceId, "shadow"));
  });

  const configOf = (homeConfig: CodexSettings, id: string, own: CodexSettings = existingSetup) =>
    ForkCodexHome.config(homeConfig, ProviderInstanceId.make(id), own, []);

  it.effect(
    "gives an added Codex instance its own sign-in home; the default one keeps the shared home",
    () =>
      Effect.gen(function* () {
        const { sharedHome, homeConfig } = yield* sharedHomeIn();
        expect(yield* configOf(homeConfig, "codex")).toBe(homeConfig);
        const added = yield* resolveCodexHomeLayout(yield* configOf(homeConfig, "codex_2"));
        expect(added.mode).toBe("authOverlay");
        expect(added.sharedHomePath).toBe(sharedHome);
        expect(added.effectiveHomePath).toBe(yield* shadowOf("codex_2"));
        expect(ForkCodexHome.runtimePaths(added).runtimePaths.shadowHomePath).toBe(
          added.effectiveHomePath,
        );
        // A home the instance names itself is its own choice.
        const named = { ...existingSetup, homePath: sharedHome };
        expect(yield* configOf(homeConfig, "codex_3", named)).toBe(homeConfig);
      }).pipe(Effect.provideService(HostProcess.Platform, "linux"), Effect.scoped),
  );

  it.effect.skipIf(!symlinksSupported)(
    "keeps a file Codex wrote in the instance's shadow home and links the rest",
    () =>
      Effect.gen(function* () {
        const { fs, path, sharedHome, homeConfig } = yield* sharedHomeIn();
        const shadowHome = yield* shadowOf("codex_local");
        yield* fs.makeDirectory(shadowHome, { recursive: true });
        yield* fs.writeFileString(path.join(shadowHome, "config.toml"), 'model = "local"\n');
        yield* fs.writeFileString(path.join(sharedHome, "config.toml"), 'model = "shared"\n');
        yield* fs.writeFileString(path.join(sharedHome, "history.jsonl"), "");

        // The instance runs in its own scope.
        const layout = yield* Effect.scoped(
          Effect.gen(function* () {
            const config = yield* configOf(homeConfig, "codex_local");
            // The driver and the adapter each resolve their own layout from it, and set it up again.
            const layout = yield* resolveCodexHomeLayout(config);
            expect(layout.effectiveHomePath).toBe(shadowHome);
            yield* materializeCodexShadowHome(layout);
            expect(yield* fs.readFileString(path.join(shadowHome, "config.toml"))).toBe(
              'model = "local"\n',
            );
            expect(yield* fs.readLink(path.join(shadowHome, "history.jsonl"))).toBe(
              path.join(sharedHome, "history.jsonl"),
            );
            return layout;
          }),
        );
        // Once it stops, the folder is not kept any more, as after a restart.
        expect(KeptShadowHomes.keepsLocalEntries(layout)).toBe(false);
      }).pipe(Effect.provideService(HostProcess.Platform, "linux"), Effect.scoped),
  );

  it.effect("keeps an added instance's sign-in private when symlinks are denied", () =>
    Effect.gen(function* () {
      const { fs, path, homeConfig } = yield* sharedHomeIn();
      const configNow = withoutSymlinks(configOf(homeConfig, "codex_no_symlinks"));
      const privateHome = yield* shadowOf("codex_no_symlinks");

      expect(yield* configNow).toMatchObject({ homePath: privateHome, shadowHomePath: "" });
      // Codex records conversations in the private home; a restart must keep using it.
      yield* fs.makeDirectory(path.join(privateHome, "sessions"), { recursive: true });
      expect(yield* configNow).toMatchObject({ homePath: privateHome, shadowHomePath: "" });
    }).pipe(Effect.provideService(HostProcess.Platform, "linux"), Effect.scoped),
  );

  it.effect("signs an added Codex provider's terminal in to its own shadow home", () =>
    Effect.gen(function* () {
      const path = yield* Path.Path;
      const serverSettings = yield* ServerSettings.ServerSettingsService;
      const resolve = (rawProviderInstanceId: string) =>
        TerminalManager.resolveProviderInstanceTerminalEnvironment({
          deriveProviderInstanceConfigMap,
          serverSettings,
          path,
          stateDir: "/state",
          rawProviderInstanceId,
          env: undefined,
        }).pipe(Effect.provideService(HostProcess.Environment, {}));

      expect((yield* resolve("codex_added")).env.CODEX_HOME).toBe(
        path.resolve(path.join("/state", "providers", "codex", "codex_added", "shadow")),
      );
      expect((yield* resolve("codex")).env.CODEX_HOME).toBeUndefined();
    }).pipe(
      Effect.provide(
        ServerSettings.layerTest({
          providerInstances: {
            [ProviderInstanceId.make("codex")]: { driver: ProviderDriverKind.make("codex") },
            [ProviderInstanceId.make("codex_added")]: { driver: ProviderDriverKind.make("codex") },
          },
        }),
      ),
    ),
  );

  const writeSettings = Effect.fn(function* (text: string) {
    const { settingsPath } = yield* ServerConfig.ServerConfig;
    yield* (yield* FileSystem.FileSystem).writeFileString(settingsPath, text);
  });
  const codexInstances = (...ids: ReadonlyArray<string>) =>
    JSON.stringify({
      providerInstances: Object.fromEntries(ids.map((id) => [id, { driver: "codex" }])),
    });
  const signedIn = Effect.fn(function* (id: string) {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const shadowHome = yield* shadowOf(id);
    yield* fs.makeDirectory(shadowHome, { recursive: true });
    yield* fs.writeFileString(path.join(shadowHome, "auth.json"), "{}");
    return shadowHome;
  });
  // The registry's instances are `owners`; each change publishes like a reconcile does.
  const removedHomesWatcher = Effect.fn(function* (initialOwners: ReadonlyArray<string>) {
    let owners = initialOwners;
    const changes = yield* PubSub.unbounded<void>();
    const sweeps = yield* Queue.unbounded<void>();
    const registry = ProviderInstanceRegistry.ProviderInstanceRegistry.of({
      getInstance: () => Effect.undefined,
      listInstances: Effect.sync(() =>
        owners.map(
          (id) => ({ instanceId: ProviderInstanceId.make(id) }) as unknown as ProviderInstance,
        ),
      ).pipe(Effect.tap(() => Queue.offer(sweeps, undefined))),
      listUnavailable: Effect.succeed([]),
      streamChanges: Stream.empty,
      subscribeChanges: PubSub.subscribe(changes),
    });
    yield* Layer.build(
      ForkCodexHome.removedProviderHomesLayer.pipe(
        Layer.provide(Layer.succeed(ProviderInstanceRegistry.ProviderInstanceRegistry, registry)),
      ),
    );
    yield* Queue.take(sweeps);
    return {
      // Changes run one at a time, so the repeat's sweep starting means the first one's is done.
      change: (next: ReadonlyArray<string>) =>
        Effect.gen(function* () {
          owners = next;
          yield* PubSub.publishAll(changes, [undefined, undefined]);
          yield* Queue.take(sweeps);
          yield* Queue.take(sweeps);
        }),
    };
  });

  it.effect.skipIf(!symlinksSupported)(
    "deletes a removed Codex provider's sign-in folder, not another's nor the shared home it links",
    () =>
      Effect.gen(function* () {
        const { fs, path, sharedHome } = yield* sharedHomeIn();
        const sharedSessions = path.join(sharedHome, "sessions");
        yield* fs.makeDirectory(sharedSessions, { recursive: true });
        yield* fs.writeFileString(path.join(sharedSessions, "rollout.jsonl"), "");
        const personal = yield* signedIn("personal");
        const work = yield* signedIn("work");
        for (const home of [personal, work]) {
          yield* fs.symlink(sharedSessions, path.join(home, "sessions"));
        }
        yield* writeSettings(codexInstances("personal", "work"));
        const { change } = yield* removedHomesWatcher(["personal", "work"]);
        expect(yield* fs.exists(path.join(personal, "auth.json"))).toBe(true);

        yield* writeSettings(codexInstances("work"));
        yield* change(["work"]);
        expect(yield* fs.exists(path.dirname(personal))).toBe(false);
        expect(yield* fs.exists(path.join(work, "auth.json"))).toBe(true);
        expect(yield* fs.readDirectory(sharedSessions)).toEqual(["rollout.jsonl"]);
      }).pipe(Effect.scoped),
  );

  it.effect("deletes at start an old sign-in folder that no provider owns", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const old = yield* signedIn("old_personal");
      const kept = yield* signedIn("kept");
      yield* writeSettings(codexInstances("kept"));
      yield* removedHomesWatcher(["kept"]);
      expect(yield* fs.exists(old)).toBe(false);
      expect(yield* fs.exists(kept)).toBe(true);
    }).pipe(Effect.scoped),
  );

  it.effect(
    "deletes no sign-in folder the settings file names, nor any while it does not parse",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const named = yield* signedIn("named");
        const unnamed = yield* signedIn("unnamed");
        // The server runs on defaults then, so the registry lists none of them.
        yield* writeSettings('{ "providerInstances": { "named": ');
        const { change } = yield* removedHomesWatcher([]);
        expect(yield* fs.exists(named)).toBe(true);
        expect(yield* fs.exists(unnamed)).toBe(true);

        // Valid JSON the server still could not decode: the ids it names keep their folders.
        yield* writeSettings(codexInstances("named"));
        yield* change([]);
        expect(yield* fs.exists(named)).toBe(true);
        expect(yield* fs.exists(unnamed)).toBe(false);
      }).pipe(Effect.scoped),
  );
});

describe("codexCheckFailureMessage", () => {
  it("names the real reason a managed Codex check failed, and only for a Codex home problem", () => {
    const cause = new CodexShadowHomeFileSystemError({
      sharedHomePath: "C:\\Users\\me\\.codex",
      effectiveHomePath: "C:\\shadow",
      operation: "symlink",
      path: "C:\\shadow\\sessions",
      targetPath: "C:\\Users\\me\\.codex\\sessions",
      cause: new Error("EPERM"),
    });
    const message = ForkCodexHome.codexCheckFailureMessage(cause);
    expect(message).toContain(
      "Could not check Codex right now: Codex shadow home filesystem operation 'symlink' failed",
    );
    expect(message).toContain("turn on Developer Mode");
    // Other errors may carry received data, so they keep the plain text.
    for (const other of [undefined, new Error('decode failed: {"access_token":"x"}')]) {
      expect(ForkCodexHome.codexCheckFailureMessage(other)).toBe(
        "Could not check Codex right now. Retry, or reconnect in provider settings.",
      );
    }
  });
});
