// oxlint-disable effecttsgo/node-builtin-import -- Runs the generated launcher in a real shell.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { assert, describe, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { ORCHESTRATION_PROTOCOL_VERSION } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as NetService from "@t3tools/shared/Net";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Result from "effect/Result";
import * as Sink from "effect/Sink";
import * as Stream from "effect/Stream";
import { HttpClient, HttpClientResponse } from "effect/http";
import { ChildProcessSpawner } from "effect/process";

import * as SshAuth from "../auth.ts";
import { SshCommandError } from "../errors.ts";
import {
  buildRemoteLaunchScript,
  type RemoteT3RunnerOptions,
  SshEnvironmentManager,
} from "../tunnel.ts";
import { buildToLaunch, withMissingBuild } from "./missingBuild.ts";

const BASE = "0.1.18-nightly.20261222.6600.fork";
const OWN = `${BASE}.131`;

const release = (version: string, over: object = {}) => ({
  tag_name: `v${version}`,
  draft: false,
  assets: [{ name: "SHA256SUMS" }, { name: `t3-${version}-linux-x64.tar.gz` }],
  ...over,
});

const failed = (stderr: string) =>
  new SshCommandError({ command: ["ssh"], exitCode: 1, stderr, message: stderr.trim() });
const cannotDownload = (version: string) =>
  failed(
    `Could not download t3 ${version} from https://github.com/example/app/releases/download.\n`,
  );

/** A host that has the builds in `installed`, can download the ones in `onGitHub`, and nothing else. */
const connect = (input: {
  readonly list: ReadonlyArray<object> | "unreachable";
  readonly onGitHub?: ReadonlyArray<string>;
  readonly runner?: RemoteT3RunnerOptions;
  readonly error?: SshCommandError;
}) => {
  const tried: Array<string> = [];
  let reads = 0;
  const http = HttpClient.make((request) =>
    Effect.sync(() => {
      reads += 1;
      return HttpClientResponse.fromWeb(
        request,
        input.list === "unreachable"
          ? new Response("", { status: 503 })
          : new Response(JSON.stringify(input.list)),
      );
    }),
  );
  const own = input.runner ?? { archiveVersion: OWN };
  const manager = withMissingBuild(Effect.succeed(own), () =>
    Effect.gen(function* () {
      const runner = yield* buildToLaunch(own);
      const version = runner?.archiveVersion ?? "";
      tried.push(version);
      if (input.onGitHub?.includes(version)) return runner;
      return yield* input.error ?? cannotDownload(version);
    }),
  );
  const once = manager.ensureEnvironment!().pipe(
    Effect.result,
    Effect.provideService(HttpClient.HttpClient, http),
  );
  return { once, tried, reads: () => reads };
};
const messageOf = (result: Result.Result<unknown, { readonly message: string }>) =>
  Result.isFailure(result) ? result.failure.message : "connected";

describe("an app whose own release is gone", () => {
  it.effect("sets the host up with the nearest newer whole build of its track", () =>
    Effect.gen(function* () {
      const host = connect({
        list: [
          release(`${BASE}.152`),
          release(`${BASE}.147`),
          release(`${BASE}.146`),
          release(`${BASE}.139`, { assets: [] }), // half removed
          release(`${BASE}.138`, { assets: [{ name: "SHA256SUMS" }] }), // half made
          release(`${BASE}.137`, { draft: true }),
          release("0.1.19-nightly.20270102.7171"), // another track
          release(OWN, { assets: [] }), // the app's own, half removed
          release(`${BASE}.128`), // older
          release("update-feed"),
        ],
        onGitHub: [`${BASE}.146`],
      });
      const result = yield* host.once;
      assert.isTrue(Result.isSuccess(result));
      if (Result.isSuccess(result)) {
        // Pairing runs the same build, and the launch checks what it speaks.
        assert.deepEqual(result.success, {
          archiveVersion: `${BASE}.146`,
          standsInFor: OWN,
        });
      }
      assert.deepEqual(host.tried, [OWN, `${BASE}.146`]);
      // A reconnect tries the app's own build first again, without another read of the list.
      yield* host.once;
      assert.deepEqual(host.tried.slice(2), [OWN, `${BASE}.146`]);
      assert.equal(host.reads(), 1);
    }),
  );

  it.effect("keeps to its own build wherever the host has or gets it", () =>
    Effect.gen(function* () {
      const host = connect({ list: [release(`${BASE}.146`)], onGitHub: [OWN] });
      assert.isTrue(Result.isSuccess(yield* host.once));
      assert.deepEqual([host.tried, host.reads()], [[OWN], 0]);
    }),
  );

  it.effect("says to update the app when nothing newer is published", () =>
    Effect.gen(function* () {
      for (const list of [[], [release(`${BASE}.128`)]]) {
        const host = connect({ list });
        assert.include(messageOf(yield* host.once), "Update the app, then connect again.");
        assert.deepEqual(host.tried, [OWN]);
      }
    }),
  );

  it.effect("leaves every other failure as it is, and installs nothing else", () =>
    Effect.gen(function* () {
      const newer = release(`${BASE}.146`);
      const own = cannotDownload(OWN).message;
      const cases = [
        { list: [newer, release(OWN)], want: own }, // published: the host cannot reach GitHub
        { list: "unreachable" as const, want: own },
        {
          list: [newer],
          runner: { archiveVersion: OWN, releaseBaseUrl: "https://mirror.example/t3" },
          want: own,
        },
        { list: [newer], error: failed("no space left on device"), want: "no space left" },
        {
          list: [newer],
          error: failed("'sh' は、内部コマンドまたは外部コマンドとして認識されていません。"),
          want: "runs Windows",
        },
      ];
      for (const { want, ...input } of cases) {
        const host = connect(input);
        assert.include(messageOf(yield* host.once), want);
        assert.deepEqual(host.tried, [OWN]);
      }
    }),
  );
});

it.effect("the SSH manager launches and pairs with the build that stands in", () =>
  Effect.gen(function* () {
    const ran: Array<string> = [];
    const process = (over: {
      stdout?: string;
      stderr?: string;
      code?: number;
      running?: boolean;
    }) => {
      const exitCode = over.running
        ? Effect.never
        : Effect.succeed(ChildProcessSpawner.ExitCode(over.code ?? 0));
      const text = (value = "") => Stream.make(new TextEncoder().encode(value));
      return ChildProcessSpawner.makeHandle({
        pid: ChildProcessSpawner.ProcessId(123),
        stdout: text(over.stdout),
        stderr: text(over.stderr),
        all: Stream.empty,
        exitCode,
        exitStatus: Effect.map(exitCode, (code) => ({ _tag: "Exited" as const, code })),
        isRunning: Effect.succeed(over.running === true),
        kill: () => Effect.void,
        stdin: Sink.drain,
        getInputFd: () => Sink.drain,
        getOutputFd: () => Stream.empty,
        unref: Effect.succeed(Effect.void),
      });
    };
    const spawner = ChildProcessSpawner.make((command) =>
      Effect.gen(function* () {
        if (command._tag !== "StandardCommand") return process({ code: 1 });
        const args = command.args.map(String);
        if (args.includes("-G"))
          return process({ stdout: "hostname 127.0.0.1\nuser dev\nport 22\n" });
        if (args.includes("-N")) return process({ running: true });
        const stdin = command.options.stdin;
        const script =
          typeof stdin === "object" && "stream" in stdin && Stream.isStream(stdin.stream)
            ? yield* stdin.stream.pipe(Stream.decodeText(), Stream.mkString)
            : args.join(" ");
        const version = /T3_ARCHIVE_VERSION='([^']+)'/u.exec(script)?.[1];
        if (version !== undefined) ran.push(version); // not the stop at the end
        return version === OWN
          ? process({ code: 1, stderr: cannotDownload(OWN).stderr })
          : process({ stdout: '{"remotePort":3773,"credential":"fake"}\n' });
      }),
    );
    const http = HttpClient.make((request) =>
      Effect.succeed(
        HttpClientResponse.fromWeb(
          request,
          new Response(
            request.url.includes("/releases") ? JSON.stringify([release(`${BASE}.146`)]) : "",
          ),
        ),
      ),
    );
    const layer = Layer.mergeAll(
      NodeServices.layer,
      NodeCrypto.layer,
      Layer.succeed(ChildProcessSpawner.ChildProcessSpawner, spawner),
      Layer.succeed(HttpClient.HttpClient, http),
      Layer.succeed(
        NetService.NetService,
        NetService.NetService.of({
          canListenOnHost: () => Effect.succeed(true),
          probeListenOnHost: () => Effect.succeed(true),
          isPortAvailableOnLoopback: () => Effect.succeed(true),
          hasListenerOnHost: () => Effect.succeed(true),
          reserveLoopbackPort: () => Effect.succeed(41_773),
          findAvailablePort: (preferred) => Effect.succeed(preferred),
        }),
      ),
      SshAuth.SshPasswordPrompt.disabledLayer,
      SshEnvironmentManager.layer({ resolveCliRunner: Effect.succeed({ archiveVersion: OWN }) }),
    );
    yield* Effect.gen(function* () {
      const manager = yield* SshEnvironmentManager;
      const connected = yield* manager.ensureEnvironment(
        { alias: "devbox", hostname: "devbox", username: null, port: null },
        { issuePairingToken: true },
      );
      assert.equal(connected.pairingToken, "fake");
    }).pipe(Effect.provide(layer), Effect.scoped);
    assert.deepEqual(ran, [OWN, `${BASE}.146`, `${BASE}.146`]);
  }),
);

// The remote side is a POSIX shell script; a Windows host has no shell for it (above).
describe.skipIf(HostProcess.Platform.defaultValue() === "win32")("the remote launcher", () => {
  const STAND_IN = `${BASE}.146`;
  /** Runs the launch script against a fake GitHub that has `STAND_IN` for Linux only. */
  const launch = (protocol: string, machine = "Linux x86_64") => {
    const root = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-missing-build-"));
    try {
      const write = (name: string, body: string) => {
        const file = NodePath.join(root, name);
        NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
        NodeFS.writeFileSync(file, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
      };
      const archive = `t3-${STAND_IN}-linux-x64.tar.gz`;
      // Every call after the protocol answer fails, so the launch ends there.
      write(
        "build/t3/t3",
        `echo "$*" >> "$HOME/calls"
case "$*" in
  --version) echo "t3 v${STAND_IN}" ;;
  "__ssh-helper orchestration-protocol") ${protocol} ;;
  *) exit 1 ;;
esac`,
      );
      NodeFS.mkdirSync(NodePath.join(root, "github"));
      NodeFS.mkdirSync(NodePath.join(root, "home"));
      NodeChildProcess.execFileSync("tar", [
        "-czf",
        NodePath.join(root, "github", archive),
        "-C",
        NodePath.join(root, "build"),
        "t3",
      ]);
      const [os = "", cpu = ""] = machine.split(" ");
      write("bin/uname", `case "$1" in -s) echo ${os} ;; -m) echo ${cpu} ;; esac`);
      write("bin/sleep", "exit 0");
      // curl -fsSL ... URL -o FILE
      write(
        "bin/curl",
        `while [ "$1" != -o ]; do url="$1"; shift; done
case "$url" in */v${STAND_IN}/*) cp "${root}/github/\${url##*/}" "$2" ;; *) exit 22 ;; esac`,
      );
      const sum = NodeChildProcess.execFileSync(
        "sh",
        [
          "-c",
          `(sha256sum || shasum -a 256) < "$0" | cut -d' ' -f1`,
          NodePath.join(root, "github", archive),
        ],
        { encoding: "utf8" },
      ).trim();
      NodeFS.writeFileSync(NodePath.join(root, "github/SHA256SUMS"), `${sum}  ${archive}\n`);
      const result = NodeChildProcess.spawnSync("sh", ["-s", "--", "key"], {
        encoding: "utf8",
        input: buildRemoteLaunchScript({ archiveVersion: STAND_IN, standsInFor: OWN }),
        env: {
          HOME: NodePath.join(root, "home"),
          PATH: `${NodePath.join(root, "bin")}:/usr/bin:/bin`,
        },
      });
      const calls = NodePath.join(root, "home/calls");
      return {
        status: result.status,
        stderr: result.stderr,
        // The first is the unpacked build's own check, the second the launch's.
        calls: NodeFS.existsSync(calls) ? NodeFS.readFileSync(calls, "utf8").split("\n") : [],
      };
    } finally {
      NodeFS.rmSync(root, { recursive: true, force: true });
    }
  };

  it("starts a build that stands in only when it speaks the app's protocol", () => {
    const fits = launch(`printf ${ORCHESTRATION_PROTOCOL_VERSION}`);
    assert.notInclude(fits.stderr, "does not work with it");
    assert.isAbove(fits.calls.filter((call) => call !== "").length, 3);

    // A build with another protocol, and one that does not know the question.
    for (const answer of [`printf ${ORCHESTRATION_PROTOCOL_VERSION + 1}`, "exit 1"]) {
      const other = launch(answer);
      assert.equal(other.status, 1);
      assert.include(other.stderr, `(${STAND_IN}) does not work with it. Nothing was started`);
      assert.deepEqual(other.calls, [
        "--version",
        "--version",
        "__ssh-helper orchestration-protocol",
        "",
      ]);
    }
  });

  it("names a host the release has no build for", () => {
    const mac = launch("exit 1", "Darwin arm64");
    assert.equal(mac.status, 1);
    assert.include(mac.stderr, "has no build for this host (Darwin arm64)");
    assert.deepEqual(mac.calls, []);
  });
});
