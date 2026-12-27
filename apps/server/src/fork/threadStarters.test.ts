/**
 * Fork (issue 808): the starter store (threadStarters.ts) over a real folder: the first record
 * stays, and a file that cannot be read is read as no record and kept as it is.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ThreadStarters from "./threadStarters.ts";

const STARTED = ThreadId.make("thread:started");
const FIRST = { environmentId: null, threadId: ThreadId.make("thread:first") };
const LATER = {
  environmentId: EnvironmentId.make("environment-box"),
  threadId: ThreadId.make("thread:later"),
};

const withStore = <A, E, R>(
  body: (
    store: ThreadStarters.ThreadStarters["Service"],
    directory: string,
  ) => Effect.Effect<A, E, R>,
) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const directory = path.join(
      yield* fs.makeTempDirectoryScoped({ prefix: "t3-thread-starters-" }),
      "thread-starters",
    );
    return yield* body(yield* ThreadStarters.make({ directory }), directory);
  }).pipe(Effect.scoped, Effect.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)));

describe("thread starters", () => {
  it.effect("the first record stays; a thread with none has none", () =>
    withStore((store) =>
      Effect.gen(function* () {
        expect(yield* store.startedBy(STARTED)).toBeNull();
        yield* store.record(STARTED, FIRST);
        yield* store.record(STARTED, LATER);
        expect(yield* store.startedBy(STARTED)).toEqual(FIRST);
      }),
    ),
  );

  it.effect("a sweep removes the records of gone threads, keeps the rest and foreign files", () =>
    withStore((store, directory) =>
      Effect.gen(function* () {
        const kept = ThreadId.make("thread:kept");
        yield* store.record(STARTED, FIRST);
        yield* store.record(kept, FIRST);
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        yield* fs.writeFileString(path.join(directory, "foreign.json"), "{ not json");
        const asked: Array<ThreadId> = [];
        const removed = yield* store.prune((threadId) => {
          asked.push(threadId);
          return Effect.succeed(threadId === STARTED);
        });
        expect(removed).toBe(1);
        expect(asked.toSorted()).toEqual([kept, STARTED].toSorted());
        expect(yield* store.startedBy(STARTED)).toBeNull();
        expect(yield* store.startedBy(kept)).toEqual(FIRST);
        expect(yield* fs.exists(path.join(directory, "foreign.json"))).toBe(true);
        // Run again: nothing more to remove.
        expect(yield* store.prune(() => Effect.succeed(true))).toBe(1);
        expect(yield* store.prune(() => Effect.succeed(true))).toBe(0);
      }),
    ),
  );

  it.each([
    { name: "a deleted thread", shell: { deletedAt: "2026-01-01" }, ageMs: 0, gone: true },
    { name: "a live thread", shell: { deletedAt: null }, ageMs: 10 * 86_400_000, gone: false },
    { name: "no thread, a fresh record (a launch now)", shell: null, ageMs: 60_000, gone: false },
    { name: "no thread, a record over a day old", shell: null, ageMs: 2 * 86_400_000, gone: true },
  ])("the sweep counts gone: $name", ({ shell, ageMs, gone }) => {
    expect(ThreadStarters.starterGone(shell, ageMs)).toBe(gone);
  });

  it.effect("a file that cannot be read is no record, and a new start keeps it as it is", () =>
    withStore((store, directory) =>
      Effect.gen(function* () {
        yield* store.record(STARTED, FIRST);
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const [name] = yield* fs.readDirectory(directory);
        const file = path.join(directory, name!);
        yield* fs.writeFileString(file, "{ not json");
        expect(yield* store.startedBy(STARTED)).toBeNull();
        yield* store.record(STARTED, LATER);
        expect(yield* fs.readFileString(file)).toBe("{ not json");
      }),
    ),
  );
});
