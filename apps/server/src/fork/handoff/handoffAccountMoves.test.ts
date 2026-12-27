/**
 * Fork (issue 881): the kept account moves, on a real state folder: what a restart reads back, an
 * unreadable file, and the week after which a move is dropped.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../../config.ts";
import type { AccountMove } from "./handoffAccount.ts";
import * as HandoffAccountMoves from "./handoffAccountMoves.ts";

const NOW_MS = Date.parse("2026-11-15T12:00:00.000Z");
const DAY_MS = 24 * 60 * 60_000;
const isoAt = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));
const one = ThreadId.make("thread-one");
const two = ThreadId.make("thread-two");
const move = (atMs: number, until: string | null = isoAt(atMs + DAY_MS)): AccountMove => ({
  from: ProviderInstanceId.make("claude"),
  to: ProviderInstanceId.make("claude-two"),
  at: isoAt(atMs),
  until,
});

/** A fresh state folder; each `store()` is a new server start on it. */
const stateFolder = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-fork-handoff-moves-" });
  const config = ServerConfig.layerTest(process.cwd(), baseDir);
  const { stateDir } = yield* ServerConfig.ServerConfig.pipe(Effect.provide(config));
  const store = () => HandoffAccountMoves.make.pipe(Effect.provide(config));
  return {
    store,
    file: path.join(stateDir, HandoffAccountMoves.HANDOFF_ACCOUNT_MOVES_FILE),
    fs,
  };
});

const layer = Layer.mergeAll(NodeServices.layer);

describe("HandoffAccountMoves", () => {
  it.layer(layer)((it) => {
    it.effect("no file: no move; a kept move is read back after a restart, per thread", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store } = yield* stateFolder;
          const first = yield* store();
          expect(yield* first.last(one)).toBeNull();
          yield* first.keep(one, move(NOW_MS));
          const again = yield* store();
          expect(yield* again.last(one)).toEqual(move(NOW_MS));
          expect(yield* again.last(two)).toBeNull();
          // A later move replaces the thread's last one; a null reset time stays null.
          yield* again.keep(one, move(NOW_MS + 60_000, null));
          expect(yield* (yield* store()).last(one)).toEqual(move(NOW_MS + 60_000, null));
        }),
      ),
    );

    it.effect.each([
      ["not JSON", "{"],
      ["another version", JSON.stringify({ version: 2, moves: {} })],
    ] as const)("a file that is %s: no move held, and the next keep replaces it", ([, text]) =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store, file, fs } = yield* stateFolder;
          yield* fs.writeFileString(file, text);
          const moves = yield* store();
          expect(yield* moves.last(one)).toBeNull();
          yield* moves.keep(one, move(NOW_MS));
          expect(yield* moves.last(one)).toEqual(move(NOW_MS));
        }),
      ),
    );

    it.effect("an entry that is not a move is left out; the others still count", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store, file, fs } = yield* stateFolder;
          yield* fs.writeFileString(
            file,
            JSON.stringify({
              version: 1,
              moves: {
                [one]: { from: "claude", to: 7, at: "x", until: null },
                [two]: move(NOW_MS),
              },
            }),
          );
          const moves = yield* store();
          expect(yield* moves.last(one)).toBeNull();
          expect(yield* moves.last(two)).toEqual(move(NOW_MS));
        }),
      ),
    );

    it.effect("a keep drops moves older than a week, never the one it keeps", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store } = yield* stateFolder;
          const moves = yield* store();
          yield* moves.keep(two, move(NOW_MS - 8 * DAY_MS));
          yield* moves.keep(one, move(NOW_MS - 6 * DAY_MS));
          expect(yield* moves.last(two)).toBeNull();
          expect(yield* moves.last(one)).toEqual(move(NOW_MS - 6 * DAY_MS));
        }),
      ),
    );

    it.effect("a state folder that cannot be written: the keep fails and says why", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store, file, fs } = yield* stateFolder;
          // The file's place is a folder: the rename onto it fails.
          yield* fs.makeDirectory(file, { recursive: true });
          const moves = yield* store();
          // Windows waits between tries at a rename that is refused, so this needs a clock that moves.
          const failed = yield* Effect.flip(moves.keep(one, move(NOW_MS))).pipe(TestClock.withLive);
          expect(failed).toContain("could not be written");
        }),
      ),
    );
  });
});
