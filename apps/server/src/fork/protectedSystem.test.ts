/**
 * Fork: the answers of the system this test runs on, for a protected project's record. CI asks Linux
 * and the nightly suites Windows and a Mac; the other systems' rules are protectedGate.test.ts.
 */
// oxlint-disable effecttsgo/node-builtin-import -- which drive this is, as the system says it.
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";

import { askLinuxRecord, hostSystem, linuxRecordKeptBack } from "./protectedSystem.ts";

it.live("knows a folder by its number, whatever its name, and never takes another for it", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const platform = yield* HostProcess.Platform;
    const system = yield* hostSystem(platform);
    assert.isDefined(system);
    const root = yield* fs.makeTempDirectoryScoped();
    const [folder, moved] = [`${root}/app`, `${root}/moved`];
    yield* fs.makeDirectory(folder);
    const number = yield* system!.folderNumber(folder);
    // Some Linux drives give no lasting number. There a record is refused. btrfs is not one of them.
    if (number === undefined) {
      assert.strictEqual(platform, "linux");
      return assert.notStrictEqual(NodeFS.statfsSync(root).type, 0x9123683e);
    }
    assert.deepStrictEqual(yield* system!.folderNumber(folder), number);
    yield* fs.rename(folder, moved);
    assert.isUndefined(yield* system!.folderNumber(folder));
    assert.deepStrictEqual(yield* system!.folderNumber(moved), number);
    yield* fs.makeDirectory(folder);
    assert.notDeepEqual(yield* system!.folderNumber(folder), number);
    yield* fs.remove(moved, { recursive: true });
    yield* fs.makeDirectory(moved);
    assert.notDeepEqual(yield* system!.folderNumber(moved), number);
  }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
);

it.live("knows the account T3 runs in and the system's version", () =>
  Effect.gen(function* () {
    const platform = yield* HostProcess.Platform;
    const system = yield* hostSystem(platform);
    const account = yield* system!.account;
    assert.match(account?.number ?? "", platform === "win32" ? /^S-1-[\d-]+$/ : /^\d+$/);
    const version = yield* system!.version;
    assert.match(version?.version ?? "", /^\d/);
    assert.isNotEmpty(version?.system);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.live(
  "takes only the system's own no at the Linux part's door for another account's record",
  () =>
    Effect.gen(function* () {
      if ((yield* HostProcess.Platform) === "win32" || process.geteuid?.() === 0) return;
      const fs = yield* FileSystem.FileSystem;
      const door = `${yield* fs.makeTempDirectoryScoped()}/door.sock`;
      // No part here, or a door this account cannot even see.
      assert.isFalse(yield* linuxRecordKeptBack(door));
      let answer = '{"record":{"version":1}}';
      const server = NodeNet.createServer((socket) => {
        socket.on("error", () => undefined);
        socket.on("data", () => socket.end(answer));
      });
      yield* Effect.acquireRelease(
        Effect.callback<void>((resume) => {
          server.listen(door, () => resume(Effect.void));
        }),
        () => Effect.sync(() => server.close()),
      );
      assert.strictEqual(yield* askLinuxRecord(door), '{"version":1}');
      assert.isFalse(yield* linuxRecordKeptBack(door));
      answer = "";
      assert.isUndefined(yield* askLinuxRecord(door));
      assert.isFalse(yield* linuxRecordKeptBack(door));

      yield* fs.chmod(door, 0);
      assert.isTrue(yield* linuxRecordKeptBack(door));
      assert.isUndefined(yield* askLinuxRecord(door));

      // A file where the door should be, which nobody listens behind.
      yield* fs.remove(door);
      yield* fs.writeFileString(door, "");
      assert.isFalse(yield* linuxRecordKeptBack(door));
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
);
