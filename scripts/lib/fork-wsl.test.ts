// oxlint-disable effecttsgo/node-builtin-import -- Exercise the real ASAR, gzip and POSIX installer with isolated files.
import * as NodeServices from "@effect/platform-node/NodeServices";
import { createPackageWithOptions } from "@electron/asar";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Stream from "effect/Stream";
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as NodePath from "node:path";
import * as NodeUtil from "node:util";
import * as NodeZlib from "node:zlib";
import { buildWslRuntimeInstallScript } from "../../apps/desktop/src/wsl/DesktopWslEnvironment.ts";
import { forkCopyArgs, forkSource, resolveForkWsl } from "../../apps/desktop/src/wsl/forkWsl.ts";
import { packForkWsl, checkWsl } from "./fork-wsl.ts";
import { rebuild } from "./fork-wsl-stream.ts";

const digest = (bytes: Buffer) => NodeCrypto.createHash("sha256").update(bytes).digest("hex");
const version = "1.2.3";
const stem = "t3-" + version + "-linux-x64";
const fixture = Effect.gen(function* () {
  const root = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
  const resources = NodePath.join(root, "apps/desktop/prod-resources");
  const server = NodePath.join(resources, "server.asar");
  const archive = NodePath.join(resources, "wsl-runtime.tar.gz");
  const linux = NodePath.join(root, stem);
  const win = NodePath.join(root, "win/apps/server/dist");
  const original = yield* Effect.promise(async () => {
    await NodeFSP.writeFile(NodePath.join(root, "package.json"), JSON.stringify({ version }));
    for (const dir of [linux, win]) {
      await NodeFSP.mkdir(NodePath.join(dir, "client/assets"), { recursive: true });
      await NodeFSP.writeFile(NodePath.join(dir, "client/index.html"), Buffer.alloc(70001, 42));
      await NodeFSP.writeFile(NodePath.join(dir, "client/assets/font.wasm"), "shared font");
      await NodeFSP.writeFile(
        NodePath.join(dir, "client/different"),
        dir === linux ? "Lin" : "Win",
      );
    }
    await NodeFSP.writeFile(NodePath.join(linux, "t3"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    await NodeFSP.mkdir(resources, { recursive: true });
    await createPackageWithOptions(NodePath.join(root, "win"), server, { unpack: "**/*.wasm" });
    NodeChildProcess.execFileSync("tar", ["-czf", "linux.tar.gz", stem], { cwd: root });
    const bytes = await NodeFSP.readFile(NodePath.join(root, "linux.tar.gz"));
    await NodeFSP.writeFile(archive, bytes);
    await NodeFSP.writeFile(archive + ".sha256", digest(bytes));
    return bytes;
  });
  const pin = yield* packForkWsl(root, server, version, {
    arch: "x64",
    wslRuntime: NodePath.join(root, "linux.tar.gz"),
  });
  assert.isDefined(pin);
  return { root, resources, server, archive, pin, original };
});

it.layer(NodeServices.layer)("offline WSL", (it) => {
  it.effect(
    "rebuilds the exact Linux tar from packed and unpacked files and refuses mismatched inputs",
    () =>
      Effect.gen(function* () {
        const { root, resources, server, archive, pin, original } = yield* fixture;
        const appPath = NodePath.join(root, "app.asar");
        yield* Effect.promise(async () => {
          await NodeFSP.mkdir(appPath);
          await NodeFSP.copyFile(
            NodePath.join(root, "package.json"),
            NodePath.join(appPath, "package.json"),
          );
          await createPackageWithOptions(appPath, NodePath.join(resources, "app.asar"), {});
        });
        const input = { appVersion: version, targetArch: "x64", forkWsl: pin };
        const checked = yield* checkWsl(resources, input);
        const system = yield* FileSystem.FileSystem;
        const output = yield* system.readFile(NodePath.join(checked, NodePath.basename(archive)));
        assert.deepEqual(NodeZlib.gunzipSync(output), NodeZlib.gunzipSync(original));
        assert.equal(pin.original, digest(original));
        assert.isTrue(
          yield* Effect.isFailure(
            checkWsl(resources, { ...input, forkWsl: { ...pin, raw: "0".repeat(64) } }),
          ),
        );
        const env = {
          appPath,
          path: NodePath,
          isPackaged: true,
          appVersion: version,
          runtimeInfo: { appArch: "x64" },
        };
        const resolved = yield* resolveForkWsl(env, archive, pin.sha256);
        assert.isTrue(!!resolved && "split" in resolved);
        for (const [appVersion, appArch, hash] of [
          [version, "arm64", pin.sha256],
          ["2.0.0", "x64", pin.sha256],
          [version, "x64", null],
        ] as const) {
          assert.propertyVal(
            yield* resolveForkWsl({ ...env, appVersion, runtimeInfo: { appArch } }, archive, hash),
            "_tag",
            "Failed",
          );
        }
        yield* system.writeFileString(NodePath.join(appPath, "package.json"), "{}");
        assert.propertyVal(yield* resolveForkWsl(env, archive, pin.sha256), "_tag", "Failed");
        const loose = NodePath.join(server + ".unpacked/apps/server/dist/client/assets/font.wasm");
        for (const file of [loose, server, archive]) {
          const bytes = yield* system.readFile(file);
          const bad = Uint8Array.from(bytes);
          const index =
            file === server ? Buffer.from(bytes).indexOf(Buffer.alloc(100, 42)) : bytes.length - 1;
          assert.isAtLeast(index, 0);
          bad[index] = bad[index]! ^ 1;
          yield* system.writeFile(file, bad);
          const source = forkSource(
            { windowsPath: archive, runtimeId: "test", sha256: pin.sha256, split: pin },
            Stream.empty,
          );
          assert.isTrue(yield* Effect.isFailure(Stream.runDrain(source.stream)));
          assert.isFalse(source.verified());
          yield* system.writeFile(file, bytes);
        }
        yield* system.remove(loose);
        assert.isTrue(yield* Effect.isFailure(checkWsl(resources, input)));
      }),
  );

  it.effect.skipIf(HostProcess.Platform.defaultValue() !== "linux")(
    "survives a partial copy, no space, racing starts, repair and rollback",
    () =>
      Effect.gen(function* () {
        const { root, archive, pin, original } = yield* fixture;
        yield* Effect.promise(async () => {
          const home = NodePath.join(root, "test user's home");
          const parent = NodePath.join(home, "wsl-runtime");
          const selected = () => NodeFSP.readlink(NodePath.join(parent, "current"));
          const install = async (file: string | null, sha = pin.sha256) => {
            const script = buildWslRuntimeInstallScript(file, "sha256-" + sha, sha, home);
            const { stdout } = await NodeUtil.promisify(NodeChildProcess.execFile)(
              "sh",
              ["-c", script],
              { cwd: root },
            );
            return stdout.trim();
          };
          const oldFile = NodePath.join(root, "linux.tar.gz");
          const old = digest(original);
          const oldRoot = await install(oldFile, old);
          await NodeFSP.writeFile(NodePath.join(home, "user-data"), "keep");
          const stage = async () =>
            NodePath.join((await install(null)).slice("archiveStage:".length), "runtime.tar.gz");
          const first = await stage();
          const bytes = Buffer.concat(await Array.fromAsync(rebuild(archive, pin)));
          const copy = (file: string, input: Buffer, disk = pin.disk) => {
            const [, command, ...args] = forkCopyArgs([], file, { ...pin, disk });
            return NodeChildProcess.spawnSync(command!, args, { input });
          };
          await NodeFSP.writeFile(first + ".part", bytes.subarray(0, bytes.length >> 1));
          await NodeAssert.rejects(install(first + ".part"));
          const full = copy(first, bytes, Number.MAX_SAFE_INTEGER);
          assert.notEqual(full.status, 0);
          assert.include(full.stderr.toString(), "KiB free");
          const blocked = await stage();
          await NodeFSP.symlink("/dev/full", blocked + ".part");
          assert.notEqual(copy(blocked, bytes).status, 0);
          await NodeAssert.rejects(NodeFSP.stat(blocked));
          assert.equal(await selected(), "sha256-" + old);
          const a = await stage(),
            b = await stage();
          assert.notEqual(a, b);
          for (const file of [a, b]) assert.equal(copy(file, bytes).status, 0);
          const [one, two] = await Promise.all([install(a), install(b)]);
          assert.equal(one, two);
          assert.equal(await install(null), one);
          const entry = NodePath.join(parent, "sha256-" + pin.sha256, "t3");
          await NodeFSP.writeFile(entry, "#!/bin/sh\ntouch executed-bad-entry\n");
          const repair = await stage();
          assert.equal(copy(repair, bytes).status, 0);
          assert.equal(await install(repair), one);
          await NodeAssert.rejects(NodeFSP.stat(NodePath.join(root, "executed-bad-entry")));
          assert.equal(await install(null, old), oldRoot);
          assert.equal(await selected(), "sha256-" + old);
          assert.equal(await NodeFSP.readFile(NodePath.join(home, "user-data"), "utf8"), "keep");
        });
      }),
  );
});
