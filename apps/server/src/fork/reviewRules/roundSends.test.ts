/**
 * Fork: the review round's sends (roundSends.ts) on a temp folder: kept across a restart (a new store on the same
 * folder), replaced by key, cut to the newest 500 (never a pending one), a missing, unreadable or older-version file read as none,
 * and a put that started finishes when interrupted (a closing server waits for it, never leaving a half-made write).
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import * as RoundSends from "./roundSends.ts";

const record = (n: number, state: RoundSends.RoundSendRecord["state"] = "pending") =>
  ({
    key: `review-round-fix:${n}:${"a".repeat(40)}:0123abcd`,
    idKey: `review-round-fix:${n}:${"a".repeat(40)}`,
    projectId: "project-a",
    pr: n,
    head: "a".repeat(40),
    reporter: "thread-lens",
    parent: "thread-orchestrator",
    role: "writer",
    to: "thread-writer",
    text: "the fix",
    fix: { round: 1, cap: 2, message: "the fix" },
    state,
  }) satisfies RoundSends.RoundSendRecord;

const folder = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  return yield* fs.makeTempDirectoryScoped({ prefix: "round-sends-" });
});

it.layer(NodeServices.layer)("the review round's stored sends", (it) => {
  it.effect("a send stored before a restart is there after it; the same key is replaced", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const dir = yield* folder;
        const before = yield* RoundSends.make(dir);
        assert.deepStrictEqual(yield* before.list, [], "empty state: none known");
        yield* before.put(record(1));
        yield* before.put(record(2));
        yield* before.put(record(1, "sent"));
        const after = yield* RoundSends.make(dir);
        assert.deepStrictEqual(
          (yield* after.list).map((r) => [r.pr, r.state]),
          [
            [2, "pending"],
            [1, "sent"],
          ],
        );
      }),
    ),
  );

  it.effect("keeps the newest 500", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const store = yield* RoundSends.make(yield* folder);
        for (let n = 1; n <= 501; n += 1) yield* store.put(record(n, "sent"));
        const kept = yield* store.list;
        assert.lengthOf(kept, 500);
        assert.strictEqual(kept[0]!.pr, 2);
        assert.strictEqual(kept.at(-1)!.pr, 501);
      }),
    ),
  );

  it.effect("the trim never drops a pending send: the oldest done ones go instead", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const dir = yield* folder;
        const store = yield* RoundSends.make(dir);
        // PR 1's send still waits for a slot while 500 newer ones are written.
        yield* store.put(record(1, "pending"));
        for (let n = 2; n <= 501; n += 1) yield* store.put(record(n, "sent"));
        const kept = yield* (yield* RoundSends.make(dir)).list;
        assert.lengthOf(kept, 500);
        assert.deepStrictEqual([kept[0]!.pr, kept[0]!.state], [1, "pending"]);
        assert.strictEqual(kept[1]!.pr, 3);
        assert.strictEqual(kept.at(-1)!.pr, 501);
      }),
    ),
  );

  it.effect(
    "an unreadable or other-version file is no sends known; the next put writes a good one",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          for (const text of ["{not json", JSON.stringify({ version: 2, sends: [] })]) {
            const dir = yield* folder;
            yield* fs.writeFileString(path.join(dir, "review-round-sends.json"), text);
            const store = yield* RoundSends.make(dir);
            assert.deepStrictEqual(yield* store.list, []);
            yield* store.put(record(3));
            assert.deepStrictEqual(
              (yield* (yield* RoundSends.make(dir)).list).map((r) => r.pr),
              [3],
            );
          }
        }),
      ),
  );

  it.effect("a put interrupted after it started still writes: the interrupt waits for it", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const dir = yield* folder;
        const store = yield* RoundSends.make(dir);
        // Started at once: it runs until its first file read, then the interrupt comes.
        const put = yield* Effect.forkChild(store.put(record(4, "sent")), {
          startImmediately: true,
        });
        yield* Fiber.interrupt(put);
        assert.deepStrictEqual(
          (yield* (yield* RoundSends.make(dir)).list).map((r) => [r.pr, r.state]),
          [[4, "sent"]],
        );
        // Nothing of the write is left behind for the folder's removal to trip on.
        assert.deepStrictEqual(yield* fs.readDirectory(dir), ["review-round-sends.json"]);
      }),
    ),
  );
});
