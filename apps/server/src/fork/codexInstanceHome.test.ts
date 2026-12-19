import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { CodexSettings, ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as Schema from "effect/Schema";

import * as ServerConfig from "../config.ts";
import {
  CodexShadowHomeFileSystemError,
  materializeCodexShadowHome,
  resolveCodexHomeLayout,
} from "../provider/Drivers/CodexHomeLayout.ts";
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
