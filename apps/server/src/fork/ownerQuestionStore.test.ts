/** Fork (issue 808): the owner-question store over a real folder, one store per server start. */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import { ServerConfig } from "../config.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { makeOwnerQuestionThreadEnd } from "./ownerQuestionThreadEnd.ts";
import { type OwnerQuestionRecord, ownerQuestionId } from "./roleQuestion.ts";

const THREAD = ThreadId.make("thread-orchestrator");
const ASKED = "2026-11-29T10:00:00.000Z";
const LATER = "2026-11-29T12:00:00.000Z";

const which: OrchestrationV2UserInputQuestion = {
  id: "Which branch?",
  header: "Branch",
  question: "Which branch?",
  options: [
    { label: "main", description: "the default branch" },
    { label: "next", description: "the next release" },
  ],
};

const open = (toolCallId = "toolu_1"): OwnerQuestionRecord & { readonly status: "open" } => ({
  id: ownerQuestionId(THREAD, toolCallId),
  threadId: THREAD,
  role: "orchestrator",
  toolCallId,
  questions: [which],
  askedAt: ASKED,
  status: "open",
});

const harness = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const directory = path.join(
    yield* fs.makeTempDirectoryScoped({ prefix: "owner-questions-" }),
    "owner-questions",
  );
  /** One server start: a new store over the same folder. */
  const start = OwnerQuestionStore.make({ directory });
  const fileOf = (record: OwnerQuestionRecord) =>
    path.join(directory, `${record.id.slice("owner-question:".length)}.json`);
  return { fs, start, fileOf, directory };
});

const failureReason = <A>(exit: Exit.Exit<A, OwnerQuestionStore.OwnerQuestionStoreError>) =>
  Exit.isFailure(exit) && exit.cause.reasons[0]?._tag === "Fail"
    ? (exit.cause.reasons[0].error as OwnerQuestionStore.OwnerQuestionStoreError).reason
    : Exit.isSuccess(exit)
      ? "ok"
      : "defect";

it.layer(NodeServices.layer)("OwnerQuestionStore", (it) => {
  it.effect("keeps a new record across a restart", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const first = yield* start;
      const record = open();
      assert.deepStrictEqual(yield* first.insertNew(record), { record, inserted: true });

      const again = yield* start;
      assert.deepStrictEqual(yield* again.get(record.id), record);
      assert.deepStrictEqual(yield* again.listOpen, [record]);
    }),
  );

  it.effect("a replay of an answered call keeps the answer and does not reopen the question", () =>
    Effect.gen(function* () {
      const { fs, start, fileOf } = yield* harness;
      const store = yield* start;
      const record = open();
      yield* store.insertNew(record);
      const answered = yield* store.answer(record.id, { "Which branch?": "next" }, LATER);
      assert.strictEqual(answered.type, "answered");
      const onDisk = yield* fs.readFileString(fileOf(record));

      // The same tool call again (a replay, or a restart): the same id, a new open record.
      const replay = yield* (yield* start).insertNew({ ...open(), askedAt: LATER });
      assert.strictEqual(replay.inserted, false);
      assert.strictEqual(replay.record.status, "answered");
      assert.strictEqual(yield* fs.readFileString(fileOf(record)), onDisk);
      assert.deepStrictEqual(yield* store.listOpen, []);
    }),
  );

  it.effect("a replay of a withdrawn call stays withdrawn", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const store = yield* start;
      const record = open();
      yield* store.insertNew(record);
      const withdrawn = yield* store.withdraw(record.id, "dismissed", LATER);
      assert.strictEqual(withdrawn?.status, "withdrawn");

      const replay = yield* store.insertNew(open());
      assert.strictEqual(replay.inserted, false);
      assert.strictEqual(replay.record.status, "withdrawn");
      assert.deepStrictEqual(yield* store.answer(record.id, { "Which branch?": "main" }, LATER), {
        type: "refused",
        reason: "withdrawn",
      });
    }),
  );

  it.effect("a second open copy of the same call writes nothing", () =>
    Effect.gen(function* () {
      const { fs, start, fileOf } = yield* harness;
      const store = yield* start;
      const record = open();
      yield* store.insertNew(record);
      const onDisk = yield* fs.readFileString(fileOf(record));
      const again = yield* store.insertNew({ ...record, askedAt: LATER });
      assert.deepStrictEqual(again, { record, inserted: false });
      assert.strictEqual(yield* fs.readFileString(fileOf(record)), onDisk);
    }),
  );

  it.effect("answers once: the second answer is refused and the first stands", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const store = yield* start;
      const record = open();
      yield* store.insertNew(record);
      const first = yield* store.answer(record.id, { "Which branch?": "next" }, LATER);
      assert.strictEqual(first.type, "answered");
      if (first.type !== "answered") return;
      assert.include(first.message, "- Which branch? next");

      assert.deepStrictEqual(yield* store.answer(record.id, { "Which branch?": "main" }, LATER), {
        type: "refused",
        reason: "answered",
      });
      const stored = yield* (yield* start).get(record.id);
      assert.strictEqual(stored?.status, "answered");
      assert.deepStrictEqual(stored?.status === "answered" ? stored.answers : null, {
        "Which branch?": "next",
      });
    }),
  );

  it.effect("refuses an answer to a record it does not have, and an empty one", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const store = yield* start;
      assert.deepStrictEqual(yield* store.answer(open().id, { "Which branch?": "main" }, LATER), {
        type: "refused",
        reason: "unknown_record",
      });
      assert.deepStrictEqual(yield* store.answer("owner-question:../../x", {}, LATER), {
        type: "refused",
        reason: "unknown_record",
      });
      const record = open();
      yield* store.insertNew(record);
      assert.deepStrictEqual(yield* store.answer(record.id, {}, LATER), {
        type: "refused",
        reason: "empty",
      });
      assert.deepStrictEqual(yield* store.get(record.id), record);
    }),
  );

  it.effect("withdraws an open record only; a record it does not have is null", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const store = yield* start;
      assert.strictEqual(yield* store.withdraw(open().id, "thread_gone", LATER), null);
      const record = open();
      yield* store.insertNew(record);
      yield* store.answer(record.id, { "Which branch?": "next" }, LATER);
      const after = yield* store.withdraw(record.id, "thread_gone", LATER);
      assert.strictEqual(after?.status, "answered");
    }),
  );

  it.effect(
    "withdraws the open records of a deleted thread on its event, and keeps an archived one's",
    () =>
      Effect.gen(function* () {
        const { start } = yield* harness;
        const store = yield* start;
        const other = ThreadId.make("thread-other");
        const first = open("toolu_1");
        const second = open("toolu_2");
        const elsewhere = {
          ...open("toolu_3"),
          id: ownerQuestionId(other, "toolu_3"),
          threadId: other,
        };
        for (const record of [first, second, elsewhere]) yield* store.insertNew(record);
        const ends = makeOwnerQuestionThreadEnd({ store, readShell: () => Effect.succeed(null) });
        // Another thread's delete withdraws only its own records; an archive can be undone: none.
        yield* ends.onEvent({ type: "thread.deleted", threadId: other });
        yield* ends.onEvent({ type: "thread.archived", threadId: THREAD });
        assert.deepStrictEqual(
          (yield* store.listOpen).map((record) => record.id).toSorted(),
          [first.id, second.id].toSorted(),
        );
        yield* ends.onEvent({ type: "thread.deleted", threadId: THREAD });
        assert.deepStrictEqual(yield* store.listOpen, []);
        assert.strictEqual((yield* store.get(first.id))?.status, "withdrawn");
        assert.strictEqual((yield* store.get(elsewhere.id))?.status, "withdrawn");
      }),
  );

  it.effect(
    "the start sweep withdraws deleted threads' records, never archived or unread ones",
    () =>
      Effect.gen(function* () {
        const { start } = yield* harness;
        const store = yield* start;
        const thread = (name: string) => ThreadId.make(`thread-${name}`);
        // As ProjectionStore.getThreadShell answers: a deleted thread is null.
        const shells: Record<string, object | null | "unreadable"> = {
          "thread-live": { archivedAt: null },
          "thread-archived": { archivedAt: LATER },
          "thread-deleted": null,
          "thread-unreadable": "unreadable",
        };
        const records = Object.keys(shells).map((name) => ({
          ...open(name),
          id: ownerQuestionId(ThreadId.make(name), name),
          threadId: ThreadId.make(name),
        }));
        for (const record of records) yield* store.insertNew(record);
        const ends = makeOwnerQuestionThreadEnd({
          store,
          readShell: (id) => {
            const shell = shells[id];
            return shell === "unreadable"
              ? Effect.fail("store down")
              : Effect.succeed(shell ?? null);
          },
        });
        yield* ends.sweep;
        assert.deepStrictEqual(
          (yield* store.listOpen).map((record) => record.threadId).toSorted(),
          [thread("live"), thread("archived"), thread("unreadable")].toSorted(),
        );
      }),
  );

  it.effect("lists open records only, oldest first", () =>
    Effect.gen(function* () {
      const { start } = yield* harness;
      const store = yield* start;
      assert.deepStrictEqual(yield* store.listOpen, []);
      const late = { ...open("toolu_late"), askedAt: LATER };
      const early = open("toolu_early");
      const gone = open("toolu_gone");
      yield* store.insertNew(late);
      yield* store.insertNew(early);
      yield* store.insertNew(gone);
      yield* store.withdraw(gone.id, "thread_gone", LATER);
      assert.deepStrictEqual(yield* store.listOpen, [early, late]);
    }),
  );

  it.effect("never overwrites a record file it cannot read", () =>
    Effect.gen(function* () {
      const { fs, start, fileOf, directory } = yield* harness;
      const store = yield* start;
      const record = open();
      yield* fs.makeDirectory(directory, { recursive: true });
      yield* fs.writeFileString(fileOf(record), "{ not json");

      assert.strictEqual(failureReason(yield* Effect.exit(store.insertNew(record))), "unreadable");
      assert.strictEqual(
        failureReason(yield* Effect.exit(store.answer(record.id, { "Which branch?": "x" }, LATER))),
        "unreadable",
      );
      assert.strictEqual(yield* fs.readFileString(fileOf(record)), "{ not json");
      // A file another record's id fills is not this record either.
      const other = open("toolu_other");
      yield* fs.writeFileString(fileOf(other), `${JSON.stringify({ v: 1, ...open("toolu_3") })}\n`);
      assert.strictEqual(failureReason(yield* Effect.exit(store.get(other.id))), "unreadable");
      // The list skips what it cannot read and still shows the rest.
      const fine = open("toolu_fine");
      yield* store.insertNew(fine);
      assert.deepStrictEqual(yield* store.listOpen, [fine]);
    }),
  );

  it.effect("the layer keeps records under the server's state folder", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const record = open();
      const config = yield* ServerConfig;
      const store = yield* OwnerQuestionStore.OwnerQuestionStore;
      yield* store.insertNew(record);
      const file = path.join(
        config.stateDir,
        "owner-questions",
        `${record.id.slice("owner-question:".length)}.json`,
      );
      assert.isTrue(yield* fs.exists(file));
    }).pipe(
      Effect.provide(
        OwnerQuestionStore.layer.pipe(
          Layer.provideMerge(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-owner-q-" })),
        ),
      ),
    ),
  );
});
