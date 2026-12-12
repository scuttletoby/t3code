/** Fork (issue 808): the providers' seat answers a role thread's question at once and keeps it. */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  type OrchestrationV2AppThread,
  ProjectId,
  type ServerSettings,
  ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import { ServerConfig } from "../config.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { ownerQuestionId } from "./roleQuestion.ts";
import * as RoleQuestionSeat from "./roleQuestionSeat.ts";

const PROJECT = ProjectId.make("project-1");
const ORCHESTRATOR = ThreadId.make("thread-orchestrator");
const WORKER = ThreadId.make("thread-worker");

const turn = (id: ThreadId): RoleQuestionSeat.RoleQuestionTurn => ({
  input: {
    appThread: {
      id,
      projectId: PROJECT,
      lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: id },
    } as unknown as OrchestrationV2AppThread,
  },
});

const settingsLayer = (roleQuestionsWait: boolean) =>
  Layer.mock(ServerSettingsService)({
    getSettings: Effect.succeed({
      assistant: { enabled: true },
      roleQuestionsWait,
      threadRoles: { assistant: null, orchestrators: { [PROJECT]: ORCHESTRATOR } },
    } as unknown as ServerSettings),
  });

const configLayer = ServerConfig.layerTest(process.cwd(), { prefix: "t3code-role-q-seat-" });

const claudeInput = {
  questions: [
    {
      question: " Which branch? ",
      header: "Branch",
      options: [{ label: "main", description: "" }, { label: " " }],
      multiSelect: false,
    },
    { question: "   " },
  ],
};

const codexPayload = {
  itemId: "item-7",
  questions: [
    { id: "q1", header: "Branch", question: "Which branch?", options: [{ label: "main" }] },
    { id: " ", header: "", question: "Ship it?", options: null },
  ],
} as unknown as Parameters<Effect.Success<typeof RoleQuestionSeat.make>["codex"]>[1];

it.layer(NodeServices.layer)("RoleQuestionSeat", (it) => {
  it.effect("keeps a role thread's Claude question and denies the call with the reply", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const kept = yield* seat.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_1" }, claudeInput);
      assert.strictEqual(kept?.behavior, "deny");
      if (kept?.behavior !== "deny") return;
      assert.include(kept.message, "Not answered yet.");
      assert.strictEqual(kept.toolUseID, "toolu_1");
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      const record = yield* store.get(ownerQuestionId(ORCHESTRATOR, "toolu_1"));
      assert.deepStrictEqual(record?.questions, [
        {
          id: "Which branch?",
          header: "Branch",
          question: "Which branch?",
          options: [{ label: "main", description: "main" }],
          multiSelect: false,
        },
      ]);
      // A replay of the same call gets the same reply, not a new question.
      const again = yield* seat.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_1" }, claudeInput);
      assert.deepStrictEqual(again, kept);
      assert.lengthOf(yield* store.listOpen, 1);
      // A thread with no role waits as upstream's does.
      assert.isNull(yield* seat.claude(turn(WORKER), { toolUseID: "toolu_2" }, claudeInput));
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("answers each Codex question with the reply, under the ids Codex sent", () =>
    Effect.gen(function* () {
      const seat = yield* RoleQuestionSeat.make;
      const config = yield* ServerConfig;
      const kept = yield* seat.codex(turn(ORCHESTRATOR), codexPayload);
      assert.deepStrictEqual(Object.keys(kept?.answers ?? {}), ["q1", " "]);
      assert.include(kept?.answers["q1"]?.answers[0] ?? "", "Not answered yet.");
      const store = yield* OwnerQuestionStore.forStateDir(config.stateDir);
      const record = yield* store.get(ownerQuestionId(ORCHESTRATOR, "item-7"));
      assert.deepStrictEqual(
        record?.questions.map((question) => [question.id, question.header, question.options]),
        [
          ["q1", "Branch", [{ label: "main", description: "main" }]],
          ["question-2", "Question", []],
        ],
      );
    }).pipe(Effect.provide(Layer.merge(settingsLayer(false), configLayer))),
  );

  it.effect("waits with roleQuestionsWait on, or without the server's config", () =>
    Effect.gen(function* () {
      const on = yield* RoleQuestionSeat.make.pipe(
        Effect.provide(Layer.merge(settingsLayer(true), configLayer)),
      );
      assert.isNull(yield* on.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_3" }, claudeInput));
      assert.isNull(yield* on.codex(turn(ORCHESTRATOR), codexPayload));
      const bare = yield* RoleQuestionSeat.make.pipe(Effect.provide(settingsLayer(false)));
      assert.isNull(yield* bare.claude(turn(ORCHESTRATOR), { toolUseID: "toolu_4" }, claudeInput));
    }),
  );
});
