import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import type { ProviderInstallState } from "@t3tools/contracts";
import { withVendorCliInstallPath } from "@t3tools/provider-core/server/instanceEnvironment";
import * as HostProcess from "@t3tools/shared/HostProcess";
import type { VendorCliInstallDriver } from "@t3tools/shared/vendorCliInstall";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";

import * as VendorCliInstallation from "../provider/VendorCliInstallation.ts";

const testLayer = Layer.mergeAll(NodeServices.layer, NodeCrypto.layer);

const isTerminal = (state: ProviderInstallState) =>
  state.phase === "succeeded" || state.phase === "failed" || state.phase === "cancelled";

const makeHarness = Effect.fn("CodexInstall.test.makeHarness")(function* () {
  const fs = yield* FileSystem.FileSystem;
  const home = yield* fs.makeTempDirectoryScoped({ prefix: "t3-vendor-install-" });
  const service = yield* VendorCliInstallation.make().pipe(
    Effect.provideService(HostProcess.HomeDirectory, home),
  );
  // Only the tools the fixtures use, so a real CLI on this machine never answers the verify.
  const tools = `${home}/tools`;
  yield* fs.makeDirectory(tools);
  for (const tool of ["sh", "touch"]) {
    const target = (yield* fs.exists(`/bin/${tool}`)) ? `/bin/${tool}` : `/usr/bin/${tool}`;
    yield* fs.symlink(target, `${tools}/${tool}`);
  }
  const env = yield* withVendorCliInstallPath({ HOME: home, PATH: tools }).pipe(
    Effect.provideService(HostProcess.HomeDirectory, home),
  );
  const finished = (driver: VendorCliInstallDriver, operationId: string | null) =>
    service.changes(driver).pipe(
      Stream.filter((state) => state.operationId === operationId && isTerminal(state)),
      Stream.runHead,
      Effect.map(Option.getOrThrow),
    );
  return { fs, home, service, env, finished };
});

// Every case runs a POSIX shell script.
describe.skipIf(HostProcess.Platform.defaultValue() === "win32")("VendorCliInstallation", () => {
  it.live("rejects a missing downloader and never runs a partial Codex installer", () =>
    Effect.gen(function* () {
      const { fs, home, service, env, finished } = yield* makeHarness();
      const install = Effect.gen(function* () {
        const started = yield* service.start({ driver: "codex", env });
        return yield* finished("codex", started.operationId);
      });
      const missing = yield* install;
      assert.strictEqual(missing.phase, "failed");
      assert.match(missing.message ?? "", /curl/);
      yield* fs.writeFileString(
        `${home}/tools/curl`,
        `#!/bin/sh\nprintf '%s\\n' 'touch "$HOME/partial"'\nexit 6\n`,
        { mode: 0o755 },
      );
      const offline = yield* install;
      assert.strictEqual(offline.phase, "failed");
      assert.match(offline.message ?? "", /download/i);
      assert.isFalse(yield* fs.exists(`${home}/partial`));
    }).pipe(Effect.scoped, Effect.provide(testLayer)),
  );

  it.live("requires a real Codex version and reuses a working CLI offline without Git", () =>
    Effect.gen(function* () {
      const { fs, home, service, env, finished } = yield* makeHarness();
      yield* fs.writeFileString(
        `${home}/tools/curl`,
        `#!/bin/sh
echo 'touch "$HOME/ran"'
`,
        { mode: 0o755 },
      );
      const codex = `${home}/tools/codex`;
      yield* fs.writeFileString(codex, "#!/bin/sh\necho 'another tool 1.2.3'\n", { mode: 0o755 });
      const broken = yield* service.start({ driver: "codex", env });
      assert.strictEqual((yield* finished("codex", broken.operationId)).phase, "failed");
      assert.isTrue(yield* fs.exists(`${home}/ran`));
      yield* fs.remove(`${home}/ran`);
      yield* fs.writeFileString(codex, "#!/bin/sh\necho 'codex-cli 1.2.3'\n");
      const valid = yield* service.start({ driver: "codex", env });
      assert.deepInclude(yield* finished("codex", valid.operationId), {
        phase: "succeeded",
        executablePath: codex,
        installedVersion: "1.2.3",
      });
      assert.isFalse(yield* fs.exists(`${home}/ran`));
    }).pipe(Effect.scoped, Effect.provide(testLayer)),
  );
});
