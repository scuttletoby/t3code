/**
 * Fork: the review round's sends (roundSends.ts) on a temp folder: kept across a restart (a new store on the same
 * folder), replaced by key, cut to the newest 500 (never a pending one), a missing, unreadable or older-version file read as
 * none, and a write already begun when the server stops finishes whole.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Deferred from "effect/Deferred";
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

  it.effect(
    "a write begun when the server stops finishes: the file holds it, no temp folder is left",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const dir = yield* folder;
          // The write's temp folder is made only once `gate` opens: the stop lands while the write is under way.
          const started = yield* Deferred.make<void>();
          const gate = yield* Deferred.make<void>();
          const gated = FileSystem.FileSystem.of({
            ...fs,
            makeTempDirectory: (options) =>
              Deferred.succeed(started, undefined).pipe(
                Effect.andThen(Deferred.await(gate)),
                Effect.andThen(fs.makeTempDirectory(options)),
              ),
          });
          const store = yield* RoundSends.make(dir).pipe(
            Effect.provideService(FileSystem.FileSystem, gated),
          );
          const writing = yield* Effect.forkChild(store.put(record(4)));
          yield* Deferred.await(started);
          const stopping = yield* Effect.forkChild(Fiber.interrupt(writing));
          yield* Effect.yieldNow.pipe(Effect.repeat({ times: 10 }));
          yield* Deferred.succeed(gate, undefined);
          yield* Fiber.join(stopping);
          assert.deepStrictEqual(
            (yield* (yield* RoundSends.make(dir)).list).map((r) => [r.pr, r.state]),
            [[4, "pending"]],
          );
          assert.deepStrictEqual(yield* fs.readDirectory(dir), ["review-round-sends.json"]);
        }),
      ),
  );
});
