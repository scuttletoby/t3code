/** Fork (issue 808): a role thread's question call is written to the store before it returns. */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import { type ServerSettings } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import { ServerSettingsService } from "../serverSettings.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { keepRoleQuestion } from "./roleQuestionKeep.ts";
import type { RoleQuestionThread } from "./roleQuestion.ts";

const PROJECT = ProjectId.make("project-1");
const ORCHESTRATOR = ThreadId.make("thread-orchestrator");
const WORKER = ThreadId.make("thread-worker");

const which: OrchestrationV2UserInputQuestion = {
  id: "Which branch?",
  header: "Branch",
  question: "Which branch?",
  options: [{ label: "main", description: "the default branch" }],
};

const thread = (id: ThreadId): RoleQuestionThread => ({
  id,
  projectId: PROJECT,
  lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: id },
});

const ask = (id: ThreadId = ORCHESTRATOR, toolCallId = "toolu_1") => ({
  thread: thread(id),
  toolCallId,
  questions: [which],
});

const settingsLayer = (
  roleQuestionsWait: boolean | "unreadable",
  assistantEnabled = true,
  assistantId: ThreadId | null = null,
) =>
  Layer.mock(ServerSettingsService)({
    getSettings:
      roleQuestionsWait === "unreadable"
        ? Effect.die("settings cannot be read")
        : Effect.succeed({
            assistant: { enabled: assistantEnabled },
            roleQuestionsWait,
            threadRoles: { assistant: assistantId, orchestrators: { [PROJECT]: ORCHESTRATOR } },
          } as unknown as ServerSettings),
  });

const harness = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const directory = `${yield* fs.makeTempDirectoryScoped({ prefix: "role-q-keep-" })}/owner-questions`;
  const store = yield* OwnerQuestionStore.make({ directory });
  const keepWith = (
    roleQuestionsWait: boolean | "unreadable",
    input = ask(),
    over: Partial<OwnerQuestionStore.OwnerQuestionStore["Service"]> = {},
    assistant?: { readonly enabled: boolean; readonly id: ThreadId | null },
  ) =>
    keepRoleQuestion(input).pipe(
      Effect.provide(
        Layer.merge(
          settingsLayer(roleQuestionsWait, assistant?.enabled ?? true, assistant?.id ?? null),
          Layer.succeed(OwnerQuestionStore.OwnerQuestionStore, { ...store, ...over }),
        ),
      ),
    );
  const files = fs.readDirectory(directory).pipe(Effect.orElseSucceed(() => []));
  return { store, keepWith, files };
});

it.layer(NodeServices.layer)("keepRoleQuestion", (it) => {
  it.effect("waits as upstream does by default, and writes nothing", () =>
    Effect.gen(function* () {
      const { keepWith, files } = yield* harness;
      assert.deepStrictEqual(yield* keepWith(true), { type: "wait" });
      assert.deepStrictEqual(yield* files, []);
    }),
  );

  it.effect("waits when the settings cannot be read", () =>
    Effect.gen(function* () {
      const { keepWith, files } = yield* harness;
      assert.deepStrictEqual(yield* keepWith("unreadable"), { type: "wait" });
      assert.deepStrictEqual(yield* files, []);
    }),
  );

  it.effect("waits for a thread that holds no role, including a disabled assistant pointer", () =>
    Effect.gen(function* () {
      const { keepWith, files } = yield* harness;
      assert.deepStrictEqual(yield* keepWith(false, ask(WORKER)), { type: "wait" });
      assert.deepStrictEqual(
        yield* keepWith(false, ask(WORKER), {}, { enabled: false, id: WORKER }),
        { type: "wait" },
      );
      assert.deepStrictEqual(yield* files, []);
    }),
  );

  it.effect("keeps a role thread's question: the record is stored when the reply comes", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const plan = yield* keepWith(false);
      assert.strictEqual(plan.type, "keep");
      if (plan.type !== "keep") return;
      assert.include(plan.reply, "Not answered yet.");
      assert.include(plan.reply, plan.record.id);
      assert.deepStrictEqual(yield* store.get(plan.record.id), plan.record);
      assert.deepStrictEqual(
        (yield* store.listOpen).map((record) => record.id),
        [plan.record.id],
      );
    }),
  );

  it.effect("no reply before the record is written: a store that fails gives upstream's wait", () =>
    Effect.gen(function* () {
      const { keepWith, files } = yield* harness;
      const plan = yield* keepWith(false, ask(), {
        insertNew: () =>
          Effect.fail(
            new OwnerQuestionStore.OwnerQuestionStoreError({
              reason: "unwritable",
              detail: "disk full",
            }),
          ),
      });
      assert.deepStrictEqual(plan, { type: "wait" });
      assert.deepStrictEqual(yield* files, []);
    }),
  );

  it.effect("stopped half-way through the write: no reply is given", () =>
    Effect.gen(function* () {
      const { keepWith } = yield* harness;
      let replied = false;
      const exit = yield* keepWith(false, ask(), { insertNew: () => Effect.interrupt }).pipe(
        Effect.tap(() =>
          Effect.sync(() => {
            replied = true;
          }),
        ),
        Effect.exit,
      );
      assert.isTrue(exit._tag === "Failure");
      assert.isFalse(replied);
    }),
  );

  it.effect("a replay after the answer gets the answer, not a new open question", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const first = yield* keepWith(false);
      if (first.type !== "keep") return assert.fail("not kept");
      yield* store.answer(first.record.id, { "Which branch?": "main" }, "2026-11-29T12:00:00.000Z");

      const replay = yield* keepWith(false);
      assert.strictEqual(replay.type, "keep");
      if (replay.type !== "keep") return;
      assert.strictEqual(replay.record.status, "answered");
      assert.notInclude(replay.reply, "Not answered yet.");
      assert.include(replay.reply, "- Which branch? main");
      assert.deepStrictEqual(yield* store.listOpen, []);
    }),
  );

  it.effect("a replay after the owner dismissed it says so and does not reopen it", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const first = yield* keepWith(false);
      if (first.type !== "keep") return assert.fail("not kept");
      yield* store.withdraw(first.record.id, "dismissed", "2026-11-29T12:00:00.000Z");

      const replay = yield* keepWith(false);
      if (replay.type !== "keep") return assert.fail("not kept");
      assert.strictEqual(replay.record.status, "withdrawn");
      assert.include(replay.reply, "dismissed");
      assert.include(replay.reply, "Do not ask it again.");
      assert.deepStrictEqual(yield* store.listOpen, []);
    }),
  );
  it.effect("a replay of an answered call gets the answer after the setting is back on", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const first = yield* keepWith(false);
      if (first.type !== "keep") return assert.fail("not kept");
      yield* store.answer(first.record.id, { "Which branch?": "main" }, "2026-11-29T12:00:00.000Z");

      const replay = yield* keepWith(true);
      if (replay.type !== "keep") return assert.fail("the owner was asked again");
      assert.strictEqual(replay.record.status, "answered");
      assert.include(replay.reply, "- Which branch? main");
    }),
  );

  it.effect("a replay of a dismissed call says so after the thread lost its role", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const first = yield* keepWith(false);
      if (first.type !== "keep") return assert.fail("not kept");
      yield* store.withdraw(first.record.id, "dismissed", "2026-11-29T12:00:00.000Z");

      // The project's orchestrator is now another thread: the asking one holds no role.
      const lostRole = {
        ...ask(),
        thread: { ...thread(ORCHESTRATOR), projectId: ProjectId.make("project-2") },
      };
      const replay = yield* keepWith(false, lostRole);
      if (replay.type !== "keep") return assert.fail("the owner was asked again");
      assert.strictEqual(replay.record.status, "withdrawn");
      assert.include(replay.reply, "Do not ask it again.");
    }),
  );

  it.effect("open records kept while the setting was off stay listed once it is back on", () =>
    Effect.gen(function* () {
      const { keepWith, store } = yield* harness;
      const first = yield* keepWith(false);
      if (first.type !== "keep") return assert.fail("not kept");

      assert.deepStrictEqual(yield* keepWith(true, ask(ORCHESTRATOR, "toolu_2")), { type: "wait" });
      // Its own replay is not asked twice: the card already shows it.
      const replay = yield* keepWith(true);
      if (replay.type !== "keep") return assert.fail("the owner was asked twice");
      assert.include(replay.reply, "Not answered yet.");
      assert.deepStrictEqual(
        (yield* store.listOpen).map((record) => record.id),
        [first.record.id],
      );
      const answered = yield* store.answer(
        first.record.id,
        { "Which branch?": "main" },
        "2026-11-29T12:00:00.000Z",
      );
      assert.strictEqual(answered.type, "answered");
    }),
  );
});
