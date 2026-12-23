// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: the signing hook for macOS builds without Apple signing (scripts/fork-codesign.cjs) and the
// seam line in build-desktop-artifact.ts that picks it only for unsigned builds.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { createBuildConfig } from "./build-desktop-artifact.ts";

const hook = NodeURL.fileURLToPath(new URL("./fork-codesign.cjs", import.meta.url));

// The hook runs in a child Node with execFileSync replaced by a recorder, so no codesign or security
// runs. FAIL_CALL names a command that fails, with Node's message that repeats its arguments.
const runHook = (options: unknown, env: Record<string, string> = {}) =>
  NodeChildProcess.spawnSync(
    process.execPath,
    [
      "-e",
      `
      require("node:child_process").execFileSync = (file, args) => {
        console.log("call " + JSON.stringify([file, ...args]));
        if ([file, args[0]].join(" ") === process.env.FAIL_CALL) {
          throw Object.assign(new Error("Command failed: " + [file, ...args].join(" ")), { status: 1 });
        }
        if (file === "security" && args[0] === "list-keychains" && args.length === 3) {
          return '    "/Library/Keychains/System.keychain"\\n';
        }
      };
      require(${JSON.stringify(hook)})(${JSON.stringify(options)})
        .then(() => console.log("done"))
        .catch(error => { console.log("refused " + error.message); });
    `,
    ],
    {
      encoding: "utf8",
      env: {
        ...process.env,
        FORK_MAC_SIGNING_P12: "",
        FORK_MAC_SIGNING_P12_PASSWORD: "",
        ...env,
      },
    },
  );

const calls = (stdout: string) =>
  stdout
    .split("\n")
    .filter((line) => line.startsWith("call "))
    .map((line) => JSON.parse(line.slice("call ".length)) as string[]);

const appPath = "/out/mac-arm64/T3 Code.app";
const verifyCall = ["codesign", "--verify", "--deep", "--strict", "--verbose=2", appPath];

it("signs the app ad hoc without the fork certificate, then verifies it deep and strict", () => {
  const result = runHook({ app: appPath, identity: "-" });
  assert.equal(result.status, 0, result.stderr);
  assert.include(result.stdout, "done");
  assert.deepStrictEqual(calls(result.stdout), [
    ["codesign", "--force", "--deep", "--sign", "-", appPath],
    verifyCall,
  ]);
});

it("signs with the fork certificate from a temporary keychain only when both secrets are set", () => {
  const p12 = Buffer.from("not a real certificate").toString("base64");
  const password = "p12-password-value";
  const secrets = { FORK_MAC_SIGNING_P12: p12, FORK_MAC_SIGNING_P12_PASSWORD: password };
  const visible = (result: NodeChildProcess.SpawnSyncReturns<string>) =>
    result.stderr + result.stdout.replace(/^call .*$/gm, "");

  // A fleet job's HOME is a fresh folder: the search list needs its Library/Preferences.
  const home = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "fork-codesign-home-"));
  const signed = runHook({ app: appPath, identity: "-" }, { ...secrets, HOME: home });
  const preferences = NodeFS.existsSync(NodePath.join(home, "Library", "Preferences"));
  NodeFS.rmSync(home, { recursive: true, force: true });
  assert.isTrue(preferences);
  assert.equal(signed.status, 0, signed.stderr);
  assert.include(signed.stdout, "done");
  const made = calls(signed.stdout);
  const keychain = made[0]![4]!;
  assert.match(keychain, /[\\/]t3-fork-codesign-[^/\\]+[\\/]signing\.keychain-db$/);
  assert.deepStrictEqual(
    made.map((call) => call.slice(0, 2).join(" ")),
    [
      "security create-keychain",
      "security set-keychain-settings",
      "security unlock-keychain",
      "security import",
      "security set-key-partition-list",
      "security list-keychains",
      "security list-keychains",
      "codesign --force",
      "security list-keychains",
      "security list-keychains",
      "security delete-keychain",
      "codesign --verify",
    ],
  );
  assert.include(made[3]!, password);
  assert.deepStrictEqual(made[6], [
    "security",
    "list-keychains",
    "-d",
    "user",
    "-s",
    keychain,
    "/Library/Keychains/System.keychain",
  ]);
  assert.deepStrictEqual(made[7], [
    "codesign",
    "--force",
    "--deep",
    "--timestamp=none",
    "--keychain",
    keychain,
    "--sign",
    "T3 fork code signing",
    appPath,
  ]);
  assert.deepStrictEqual(made[9]!.slice(4), ["-s", "/Library/Keychains/System.keychain"]);
  assert.deepStrictEqual(made[10], ["security", "delete-keychain", keychain]);
  assert.isFalse(NodeFS.existsSync(NodePath.dirname(keychain)));
  assert.notInclude(visible(signed), password);

  // A failed import still deletes the keychain, and the error names no password.
  const failed = runHook(
    { app: appPath, identity: "-" },
    { ...secrets, FAIL_CALL: "security import" },
  );
  assert.include(failed.stdout, "refused fork-codesign: security import failed (exit 1)");
  assert.notInclude(visible(failed), password);
  assert.deepStrictEqual(calls(failed.stdout).at(-1)?.slice(0, 2), ["security", "delete-keychain"]);

  for (const only of [{ FORK_MAC_SIGNING_P12: p12 }, { FORK_MAC_SIGNING_P12_PASSWORD: password }]) {
    const refused = runHook({ app: appPath, identity: "-" }, only);
    assert.include(
      refused.stdout,
      "refused fork-codesign: set FORK_MAC_SIGNING_P12 and FORK_MAC_SIGNING_P12_PASSWORD together",
    );
    assert.deepStrictEqual(calls(refused.stdout), []);
  }
});

it("refuses a path that is not an .app", () => {
  for (const app of ["/out/mac-arm64/T3 Code", "/out/T3-Code.dmg", undefined]) {
    const result = runHook({ app, identity: "-" });
    assert.equal(result.status, 0, result.stderr);
    assert.include(result.stdout, "refused fork-codesign: expected an .app path");
    assert.deepStrictEqual(calls(result.stdout), []);
  }
});

it("refuses any identity but ad hoc, so it never replaces a Developer ID signature", () => {
  for (const identity of [
    "Developer ID Application: Someone (TEAM123456)",
    "ABCDEF0123",
    undefined,
  ]) {
    const result = runHook({ app: "/out/mac-arm64/T3 Code.app", identity });
    assert.equal(result.status, 0, result.stderr);
    assert.include(result.stdout, 'refused fork-codesign: only ad hoc signing (identity "-")');
    assert.deepStrictEqual(calls(result.stdout), []);
  }
});

it.layer(NodeServices.layer)("createBuildConfig macOS signing", (it) => {
  const macConfig = (signed: boolean) =>
    createBuildConfig("mac", "dmg", "0.0.33", signed, false, undefined, undefined).pipe(
      Effect.map((config) => config.mac as Record<string, unknown>),
    );

  it.effect("an unsigned build signs ad hoc through the fork hook", () =>
    Effect.gen(function* () {
      const mac = yield* macConfig(false);
      assert.equal(mac.identity, "-");
      assert.match(String(mac.sign), /[\\/]scripts[\\/]fork-codesign\.cjs$/);
    }),
  );

  it.effect("a signed build keeps upstream's sign-macos.ts and no ad hoc identity", () =>
    Effect.gen(function* () {
      const mac = yield* macConfig(true);
      assert.notEqual(mac.identity, "-");
      assert.match(String(mac.sign), /[\\/]scripts[\\/]sign-macos\.ts$/);
    }),
  );
});
