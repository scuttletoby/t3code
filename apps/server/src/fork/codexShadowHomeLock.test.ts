import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { CodexSettings } from "@t3tools/contracts/settings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import {
  materializeCodexShadowHome,
  resolveCodexHomeLayout,
} from "../provider/Drivers/CodexHomeLayout.ts";

const decodeCodexSettings = Schema.decodeSync(CodexSettings);

const writeTextFile = Effect.fn("codexShadowHomeLock.test.writeTextFile")(function* (
  filePath: string,
  contents: string,
) {
  const fileSystem = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  yield* fileSystem.makeDirectory(path.dirname(filePath), { recursive: true });
  yield* fileSystem.writeFileString(filePath, contents);
});

it.layer(NodeServices.layer)("fork Codex shadow home auth.json.lock", (it) => {
  describe("materializeCodexShadowHome", () => {
    it.effect.skipIf(!symlinksSupported)(
      "keeps both shared and shadow auth.json.lock as separate real files",
      () =>
        Effect.gen(function* () {
          const fileSystem = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          const sharedHome = yield* fileSystem.makeTempDirectoryScoped({
            prefix: "t3code-codex-shared-",
          });
          const shadowRoot = yield* fileSystem.makeTempDirectoryScoped({
            prefix: "t3code-codex-shadow-root-",
          });
          const shadowHome = path.join(shadowRoot, "shadow");
          const sharedLock = path.join(sharedHome, "auth.json.lock");
          const shadowLock = path.join(shadowHome, "auth.json.lock");

          yield* writeTextFile(path.join(sharedHome, "config.toml"), 'model = "gpt-5-codex"\n');
          yield* writeTextFile(sharedLock, "shared-lock");
          yield* writeTextFile(shadowLock, "shadow-lock");

          const layout = yield* resolveCodexHomeLayout(
            decodeCodexSettings({
              homePath: sharedHome,
              shadowHomePath: shadowHome,
            }),
          );

          yield* materializeCodexShadowHome(layout).pipe(
            Effect.provideService(HostProcess.Platform, "linux"),
          );

          const sharedLockLink = yield* fileSystem.readLink(sharedLock).pipe(Effect.result);
          const shadowLockLink = yield* fileSystem.readLink(shadowLock).pipe(Effect.result);

          expect(sharedLockLink._tag).toBe("Failure");
          expect(shadowLockLink._tag).toBe("Failure");
          expect(yield* fileSystem.readFileString(sharedLock)).toBe("shared-lock");
          expect(yield* fileSystem.readFileString(shadowLock)).toBe("shadow-lock");
          expect(yield* fileSystem.readLink(path.join(shadowHome, "config.toml"))).toBe(
            path.join(sharedHome, "config.toml"),
          );
        }),
    );

    it.effect.skipIf(!symlinksSupported)(
      "removes a stale auth.json.lock symlink from an older build and stays idempotent",
      () =>
        Effect.gen(function* () {
          const fileSystem = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          const sharedHome = yield* fileSystem.makeTempDirectoryScoped({
            prefix: "t3code-codex-shared-",
          });
          const shadowRoot = yield* fileSystem.makeTempDirectoryScoped({
            prefix: "t3code-codex-shadow-root-",
          });
          const shadowHome = path.join(shadowRoot, "shadow");
          const sharedLock = path.join(sharedHome, "auth.json.lock");
          const shadowLock = path.join(shadowHome, "auth.json.lock");

          yield* writeTextFile(sharedLock, "shared-lock");
          yield* fileSystem.makeDirectory(shadowHome, { recursive: true });
          yield* fileSystem.symlink(sharedLock, shadowLock);

          const layout = yield* resolveCodexHomeLayout(
            decodeCodexSettings({
              homePath: sharedHome,
              shadowHomePath: shadowHome,
            }),
          );

          const runMaterialize = materializeCodexShadowHome(layout).pipe(
            Effect.provideService(HostProcess.Platform, "linux"),
          );

          yield* runMaterialize;

          expect(yield* fileSystem.exists(shadowLock)).toBe(false);
          expect(yield* fileSystem.readFileString(sharedLock)).toBe("shared-lock");

          yield* runMaterialize;

          expect(yield* fileSystem.exists(shadowLock)).toBe(false);
          expect(yield* fileSystem.readFileString(sharedLock)).toBe("shared-lock");
        }),
    );
  });
});
