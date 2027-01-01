import * as NodeAssert from "node:assert";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeSqlite from "node:sqlite";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as CryptoLayer from "@effect/platform-node/NodeCrypto";
import { CodexSettings } from "@t3tools/contracts";
import { withVendorCliInstallPath } from "@t3tools/provider-core/server/instanceEnvironment";
import { vendorCliInstallCommand } from "@t3tools/shared/vendorCliInstall";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as Option from "effect/Option";
import { hostChecks } from "./src/cli/forkWindowsHost.ts";
import * as Vendor from "./src/provider/VendorCliInstallation.ts";
import { checkCodexProviderStatus } from "./src/provider/CodexProvider.ts";

NodeAssert.strict.equal(HostProcess.Platform.defaultValue(), "win32");
NodeAssert.strict.equal(process.env.RUNNER_ENVIRONMENT, "github-hosted");
const home = NodeFS.mkdtempSync(NodePath.join(process.env.RUNNER_TEMP, "codex-proof-"));
const sys = NodePath.join(process.env.SystemRoot, "System32");
const bin = NodePath.join(sys, "WindowsPowerShell", "v1.0");
const safePath = [bin, sys, process.env.SystemRoot].join(";");
const cli = process.argv[3];
const bash = NodePath.join(process.env.ProgramFiles, "Git", "bin", "bash.exe");
const env = {
  HOME: home,
  USERPROFILE: home,
  LOCALAPPDATA: home,
  APPDATA: home,
  TEMP: home,
  TMP: home,
  CODEX_HOME: home,
  CODEX_RELEASE: "0.180.0",
  PATH: safePath,
  OS: "Windows_NT",
};
for (const key of [
  "SystemRoot",
  "windir",
  "ComSpec",
  "PATHEXT",
  "PROCESSOR_ARCHITECTURE",
  "ProgramFiles",
  "ProgramData",
  "USERDOMAIN",
  "USERNAME",
]) {
  if (process.env[key]) env[key] = process.env[key];
}
process.chdir(home);
process.env.PATH = safePath;
Object.assign(process.env, env);
const decodeSettings = Schema.decodeSync(CodexSettings);
const main = Effect.gen(function* () {
  if (process.argv[2] === "tools") {
    const result = yield* hostChecks(() => Effect.void)
      .check()
      .pipe(Effect.flip);
    NodeAssert.strict.match(result.userMessage, /Install Git for Windows/);
    console.log("PASS missing Git produced Windows setup guidance");
    const sh = NodeChildProcess.spawnSync(
      bash,
      [
        "--noprofile",
        "--norc",
        "-c",
        "PATH=/not-installed; " + vendorCliInstallCommand("codex", "linux"),
      ],
      { encoding: "utf8" },
    );
    NodeAssert.strict.equal(sh.status, 127);
    NodeAssert.strict.match(sh.stderr, /Install curl/);
    console.log("PASS missing curl stopped the POSIX installer with exit 127");
  } else if (process.argv[2] === "install") {
    const paths = yield* withVendorCliInstallPath(env);
    const install = Effect.fn(function* (service) {
      const job = yield* service.start({ driver: "codex", env: paths });
      return yield* service.changes("codex").pipe(
        Stream.filter(
          (s) =>
            s.operationId === job.operationId &&
            ["succeeded", "failed", "cancelled"].includes(s.phase),
        ),
        Stream.runHead,
        Effect.map(Option.getOrThrow),
      );
    });
    let requests = 0;
    const offline = yield* Vendor.make({
      scriptCommand: () => {
        requests++;
        return {
          command: "powershell.exe",
          args: [
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Net.WebRequest]::DefaultWebProxy = New-Object Net.WebProxy('http://127.0.0.1:1'); " +
              vendorCliInstallCommand("codex", "windows"),
          ],
        };
      },
    });
    const failed = yield* install(offline);
    NodeAssert.strict.equal(failed.phase, "failed");
    NodeAssert.strict.equal(requests, 1);
    console.log("PASS unavailable network reported", failed.message);
    const actual = yield* Vendor.make();
    const first = yield* install(actual);
    NodeAssert.strict.equal(first.phase, "succeeded", first.message);
    NodeAssert.strict.equal(first.installedVersion, "0.180.0");
    NodeAssert.strict.ok(
      first.executablePath.toLowerCase().startsWith(home.toLowerCase() + NodePath.sep),
    );
    console.log("PASS vendor PowerShell installer returned a runnable CLI", first.installedVersion);
    const again = yield* install(offline);
    NodeAssert.strict.equal(again.phase, "succeeded");
    NodeAssert.strict.equal(again.installedVersion, first.installedVersion);
    NodeAssert.strict.ok(again.executablePath === first.executablePath);
    NodeAssert.strict.equal(requests, 1);
    console.log("PASS offline reuse without running installer");
  } else {
    NodeFS.writeFileSync(
      "config.toml",
      'model_provider = "fixture"\n[model_providers.fixture]\nname = "Fixture"\nbase_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n',
    );
    const folder = "sessions/2026/12/01";
    NodeFS.mkdirSync(folder, { recursive: true });
    const count = 14000;
    const timestamp = "2026-12-01T12:00:00.000Z";
    for (let i = 0; i < count; i++) {
      const id = NodeCrypto.randomUUID();
      const session = {
        timestamp,
        type: "session_meta",
        payload: {
          id,
          timestamp,
          cwd: home,
          originator: "codex_cli_rs",
          cli_version: "0.180.0",
          source: "cli",
          model_provider: "openai",
        },
      };
      const question = {
        timestamp,
        type: "event_msg",
        payload: { type: "user_message", message: "test" },
      };
      NodeFS.writeFileSync(
        NodePath.join(folder, "rollout-2026-12-01T12-00-00-" + id + ".jsonl"),
        JSON.stringify(session) + "\n" + JSON.stringify(question) + "\n",
      );
    }
    const settings = decodeSettings({
      enabled: true,
      binaryPath: cli,
      homePath: home,
    });
    for (const mode of ["cold", "warm"]) {
      const start = Date.now();
      const result = yield* checkCodexProviderStatus(settings, undefined, env);
      const ms = Date.now() - start;
      console.log(mode, "status", result.status, "version", result.version, "elapsed ms", ms);
      NodeAssert.strict.equal(result.status, "ready");
      NodeAssert.strict.equal(result.version, "0.180.0");
      const db = new NodeSqlite.DatabaseSync(
        NodeFS.readdirSync(home).find((s) => /^state_\d+\.sqlite$/.test(s)),
        { readOnly: true },
      );
      const rows = db.prepare("select count(*) as n from threads").get().n;
      const status = db.prepare("select status from backfill_state").get().status;
      db.close();
      console.log(mode, "rows", rows, "index status", status);
      NodeAssert.strict.equal(rows, count);
      NodeAssert.strict.equal(status, "complete");
      if (mode === "warm") NodeAssert.strict.ok(ms < 20000);
    }
  }
});
await Effect.runPromise(
  main.pipe(
    Effect.scoped,
    Effect.provideService(HostProcess.HomeDirectory, home),
    Effect.provide(Layer.mergeAll(NodeServices.layer, CryptoLayer.layer)),
  ),
);
