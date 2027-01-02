// oxlint-disable effecttsgo/node-builtin-import -- This test takes a real local socket or Windows named pipe, as another account could.
/**
 * Fork: somebody else holds the name of T3's local pipe. What T3 sends there is only its random
 * question, on every system; with the key the work goes through.
 */
import * as NodeFSP from "node:fs/promises";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  answerPipeProof,
  appPipeKey,
  newPipeKey,
  resolveDesktopAppControlAddress,
} from "@t3tools/shared/desktopAppControl";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as NetService from "@t3tools/shared/Net";
import * as ConfigProvider from "effect/ConfigProvider";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { Command } from "effect/cli";
import * as FetchHttpClient from "effect/http/FetchHttpClient";

import { appCommand } from "../cli/app.ts";
import { runManagedChatGptTokenCli } from "../cli/managedChatGptToken.ts";

const SECRET = "secret-project-name";

const folder = Effect.acquireRelease(
  Effect.promise(() => NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "t3-pipe-"))),
  (root) => Effect.promise(() => NodeFSP.rm(root, { recursive: true, force: true })),
);

/** Takes `address`, notes all it is sent, and answers each line with `answer`'s text. */
const listener = (
  address: string,
  answer: (line: string) => string,
  serve: (socket: NodeNet.Socket) => void = () => undefined,
) =>
  Effect.acquireRelease(
    Effect.promise(async () => {
      const received: Array<string> = [];
      const server = NodeNet.createServer((socket) => {
        serve(socket);
        socket.on("error", () => undefined);
        socket.on("data", (chunk) => {
          received.push(String(chunk));
          socket.write(answer(String(chunk)));
        });
      });
      await new Promise<void>((resolve, reject) => {
        server.once("error", reject);
        server.listen(address, resolve);
      });
      return { server, received };
    }),
    ({ server }) =>
      Effect.promise(() => new Promise<void>((resolve) => server.close(() => resolve()))),
  );

const openApp = (baseDir: string) =>
  Command.runWith(appCommand, { version: "0.0.0" })([
    NodePath.join(baseDir, SECRET),
    "--base-dir",
    baseDir,
  ]).pipe(
    Effect.provide(
      Layer.mergeAll(
        NodeServices.layer,
        NodeCrypto.layer,
        NetService.layer,
        FetchHttpClient.layer,
        ConfigProvider.layer(ConfigProvider.fromEnv({ env: {} })),
      ),
    ),
    Effect.exit,
  );

const opened = (line: string) =>
  line.startsWith("{")
    ? `${JSON.stringify({
        version: 1,
        requestId: (JSON.parse(line) as { requestId: string }).requestId,
        ok: true,
        projectId: "project-1",
        threadId: "thread-1",
      })}\n`
    : `t3-proof ${"0".repeat(64)}\n`;

const withApp = Effect.gen(function* () {
  const baseDir = yield* folder;
  const userId = yield* HostProcess.UserId;
  const target = resolveDesktopAppControlAddress({
    stateDir: NodePath.join(baseDir, "userdata"),
    platform: yield* HostProcess.Platform,
    tempDir: NodeOS.tmpdir(),
    userId,
    joinPath: NodePath.join,
  });
  const { directory } = target;
  if (directory !== null) {
    yield* Effect.promise(() => NodeFSP.mkdir(directory, { recursive: true, mode: 0o700 }));
  }
  const makeKey = Effect.promise(() =>
    appPipeKey({
      stateDir: target.stateDir!,
      userId,
      onReclaimError: (error) => assert.fail(String(error)),
    }),
  );
  return { baseDir, userId, target, makeKey };
});

describe("t3 app", () => {
  it.live("sends nothing to a listener that cannot prove the app's key", () =>
    Effect.gen(function* () {
      const { baseDir, target, makeKey } = yield* withApp;
      yield* makeKey;
      const { received } = yield* listener(target.address, opened);
      assert.strictEqual((yield* openApp(baseDir))._tag, "Failure");
      assert.strictEqual(received.length, 1);
      assert.match(received[0]!, /^t3-prove [a-f0-9]{64}\n$/);
    }).pipe(Effect.scoped),
  );

  it.live("opens the project with the app that holds the key, and an app that has none yet", () =>
    Effect.gen(function* () {
      const { baseDir, target, makeKey } = yield* withApp;
      let key: string | undefined;
      const { received } = yield* listener(target.address, opened, (socket) => {
        if (key !== undefined) answerPipeProof(socket, key, { required: false });
      });
      assert.strictEqual((yield* openApp(baseDir))._tag, "Success");
      key = yield* makeKey;
      assert.strictEqual((yield* openApp(baseDir))._tag, "Success");
      assert.strictEqual(received.length, 2);
      for (const line of received) assert.include(line, SECRET);
    }).pipe(Effect.scoped),
  );

  it.live("makes the key once, and refuses one that is damaged or open to others", () =>
    Effect.gen(function* () {
      const { baseDir, userId, target, makeKey } = yield* withApp;
      const keys = yield* Effect.all([makeKey, makeKey, makeKey], { concurrency: "unbounded" });
      assert.strictEqual(new Set([...keys, yield* makeKey]).size, 1);
      const file = NodePath.join(target.stateDir!, "pipe-key");
      assert.deepStrictEqual(yield* Effect.promise(() => NodeFSP.readdir(target.stateDir!)), [
        "pipe-key",
      ]);
      const { received } = yield* listener(target.address, opened);
      if (userId !== undefined) {
        yield* Effect.promise(() => NodeFSP.chmod(file, 0o644));
        assert.strictEqual((yield* openApp(baseDir))._tag, "Failure");
        yield* Effect.promise(() => NodeFSP.chmod(file, 0o600));
      }
      yield* Effect.promise(() => NodeFSP.writeFile(file, ""));
      assert.strictEqual((yield* openApp(baseDir))._tag, "Failure");
      assert.deepStrictEqual(received, []);
    }).pipe(Effect.scoped),
  );
});

describe("the managed token helper", () => {
  it.live("sends nothing to, and takes no token from, a listener without the server's key", () =>
    Effect.gen(function* () {
      const root = yield* folder;
      const address =
        (yield* HostProcess.Platform) === "win32"
          ? `\\\\.\\pipe\\t3-token-test-${newPipeKey()}`
          : NodePath.join(root, "s");
      const { received } = yield* listener(address, () => `{"token":"somebody-elses"}\n`);
      const printed: Array<string> = [];
      const write = process.stdout.write;
      const exitCode = process.exitCode;
      process.stdout.write = ((text: string) => printed.push(text) > 0) as typeof write;
      yield* Effect.promise(() =>
        runManagedChatGptTokenCli([address, "codex", SECRET, "0".repeat(64), newPipeKey()]),
      ).pipe(
        Effect.ensuring(
          Effect.sync(() => {
            process.stdout.write = write;
            process.exitCode = exitCode;
          }),
        ),
      );
      assert.deepStrictEqual(printed, []);
      assert.strictEqual(received.length, 1);
      assert.match(received[0]!, /^t3-prove [a-f0-9]{64}\n$/);
    }).pipe(Effect.scoped),
  );
});
