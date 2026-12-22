import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import { prepareAntigravityProfile } from "../provider/antigravityAuthSupport.ts";

it.layer(NodeServices.layer)("Antigravity guard hooks (fork-kit/provider-hooks)", (it) => {
  for (const platform of ["linux", "win32"] as const) {
    it.effect.skipIf(
      platform === "linux" &&
        (!symlinksSupported || HostProcess.Platform.defaultValue() === "win32"),
    )(`gives T3's private profile the machine's ~/.gemini/config/hooks.json on ${platform}`, () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const root = yield* fs.makeTempDirectoryScoped();
        const userHome = path.join(root, "home");
        const profileDirectory = path.join(root, "profile");
        const hooks = '{"hooks":{"BeforeTool":[]}}';
        yield* fs.makeDirectory(path.join(userHome, ".gemini", "config"), { recursive: true });
        yield* fs.writeFileString(path.join(userHome, ".gemini", "config", "hooks.json"), hooks);

        yield* prepareAntigravityProfile({ profileDirectory, userHome, platform });
        expect(
          yield* fs
            .readFileString(path.join(profileDirectory, "config", "hooks.json"))
            .pipe(Effect.orElseSucceed(() => "missing")),
        ).toBe(hooks);
      }),
    );
  }
});
