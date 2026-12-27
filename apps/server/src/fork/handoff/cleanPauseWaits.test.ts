/**
 * Fork (issue 881): the clean pause's kept `pause` waits, on a real state folder: what a restart
 * reads back, which drop removes one, an unreadable file, and the week after which one is dropped.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { ThreadId, TurnId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../../config.ts";
import type { CleanPauseHold } from "../cleanPause.ts";
import * as CleanPauseWaits from "./cleanPauseWaits.ts";

const NOW_MS = Date.parse("2026-11-15T12:00:00.000Z");
const DAY_MS = 24 * 60 * 60_000;
const isoAt = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));
const one = ThreadId.make("thread-one");
const two = ThreadId.make("thread-two");
const wait = (
  threadId: ThreadId,
  heldAtMs: number,
  until: string | null = null,
): CleanPauseHold => ({
  id: `clean-pause:${threadId}:turn-1`,
  threadId,
  turnId: TurnId.make("turn-1"),
  instanceId: ProviderInstanceId.make("claude"),
  tool: { id: "toolu_1", name: "Bash" },
  alsoHeld: [{ id: "toolu_2", name: "Read" }],
  heldAt: isoAt(heldAtMs),
  next: "wait",
  to: null,
  until,
  reason: "claude is at its limit and the thread's rule is pause (accountThreadRules)",
});

/** A fresh state folder; each `store()` is a new server start on it. */
const stateFolder = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-fork-clean-pause-waits-" });
  const config = ServerConfig.layerTest(process.cwd(), baseDir);
  const { stateDir } = yield* ServerConfig.ServerConfig.pipe(Effect.provide(config));
  const store = () => CleanPauseWaits.make.pipe(Effect.provide(config));
  return { store, file: path.join(stateDir, CleanPauseWaits.CLEAN_PAUSE_WAITS_FILE), fs };
});

describe("CleanPauseWaits", () => {
  it.layer(NodeServices.layer)((it) => {
    it.effect("a kept wait is read back after a restart; only its own hold's drop removes it", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store } = yield* stateFolder;
          const first = yield* store();
          expect(yield* first.all).toEqual([]);
          yield* first.keep(wait(one, NOW_MS, isoAt(NOW_MS + DAY_MS)));
          yield* first.keep(wait(two, NOW_MS));
          const again = yield* store();
          expect(yield* again.all).toEqual([
            wait(one, NOW_MS, isoAt(NOW_MS + DAY_MS)),
            wait(two, NOW_MS),
          ]);
          // A drop for an older hold of the thread leaves the newer wait kept.
          yield* again.drop(one, "clean-pause:thread-one:turn-0");
          yield* again.drop(two, wait(two, NOW_MS).id);
          expect(yield* (yield* store()).all).toEqual([wait(one, NOW_MS, isoAt(NOW_MS + DAY_MS))]);
        }),
      ),
    );

    it.effect.each([
      ["not JSON", "{"],
      ["another version", JSON.stringify({ version: 2, waits: {} })],
      // A `move` hold, or one filed under another thread, is no wait: left out, the rest counts.
      [
        "a move hold and a misfiled wait",
        JSON.stringify({
          version: 1,
          waits: {
            [one]: { ...wait(one, NOW_MS), next: "move", to: "claude-two" },
            [two]: wait(one, NOW_MS),
          },
        }),
      ],
    ] as const)("a file with %s: no wait read, and the next keep replaces it", ([, text]) =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store, file, fs } = yield* stateFolder;
          yield* fs.writeFileString(file, text);
          const waits = yield* store();
          expect(yield* waits.all).toEqual([]);
          yield* waits.keep(wait(two, NOW_MS));
          expect(yield* waits.all).toEqual([wait(two, NOW_MS)]);
        }),
      ),
    );

    it.effect("a keep drops waits held over a week ago, never the one it keeps", () =>
      Effect.scoped(
        Effect.gen(function* () {
          yield* TestClock.setTime(NOW_MS);
          const { store } = yield* stateFolder;
          const waits = yield* store();
          yield* waits.keep(wait(two, NOW_MS - 8 * DAY_MS));
          yield* waits.keep(wait(one, NOW_MS - 6 * DAY_MS));
          expect(yield* waits.all).toEqual([wait(one, NOW_MS - 6 * DAY_MS)]);
        }),
      ),
    );
  });
});
