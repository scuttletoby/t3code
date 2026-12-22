// oxlint-disable effecttsgo/node-builtin-import -- the test writes a broken file the way a hand edit would.
// The file that keeps the steps that need a person (#808 row 7): a missing file has none, an
// unreadable one is never read as none and is not overwritten, and a change is written back.
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import type * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import type * as Path from "effect/Path";

import * as ServerConfig from "../../config.ts";
import { makeNeedsYouStore, NEEDS_YOU_STEPS_FILE } from "./needsYouStore.ts";
import type { StepRecord } from "./needsYouSteps.ts";

const withConfig = <A, E>(
  effect: Effect.Effect<A, E, ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path>,
) =>
  effect.pipe(
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-needs-you-steps-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

const STEP: StepRecord = {
  id: "step_1",
  threadId: "thread:a",
  step: "Allow the dialog",
  why: "",
  createdAt: 1,
  state: "open",
  settledAt: null,
};

it.effect("a missing file has no steps, and a change writes the file", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = NodePath.join(config.stateDir, NEEDS_YOU_STEPS_FILE);
      const store = yield* makeNeedsYouStore;
      assert.deepStrictEqual(yield* store.read, { ok: true, records: [] });
      const answer = yield* store.update(() => ({ records: [STEP], answer: "saved" }));
      assert.strictEqual(answer, "saved");
      assert.deepStrictEqual(JSON.parse(NodeFS.readFileSync(file, "utf8")), {
        version: 1,
        steps: [STEP],
      });
      assert.deepStrictEqual(yield* store.read, { ok: true, records: [STEP] });
      // A change that returns no records writes nothing.
      yield* store.update(() => ({ records: null, answer: null }));
      assert.deepStrictEqual(yield* store.read, { ok: true, records: [STEP] });
    }),
  ),
);

it.effect("an unreadable file is never read as no steps, and a change leaves it as it is", () =>
  withConfig(
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const file = NodePath.join(config.stateDir, NEEDS_YOU_STEPS_FILE);
      NodeFS.mkdirSync(config.stateDir, { recursive: true });
      const store = yield* makeNeedsYouStore;
      for (const [text, issue] of [
        ["", "it is not JSON"],
        ["{not json", "it is not JSON"],
        ['{"steps": []}', "it has no version"],
        ['{"version": 2, "steps": []}', "its version is not 1, the one this T3 Code reads"],
        ['{"version": 1, "steps": [{"id": "x"}]}', "its steps are not a list of steps"],
      ] as const) {
        NodeFS.writeFileSync(file, text);
        assert.deepStrictEqual(yield* store.read, { ok: false, issue });
        const failed = yield* store
          .update(() => ({ records: [STEP], answer: "saved" }))
          .pipe(Effect.flip);
        assert.include(failed, issue);
        assert.strictEqual(NodeFS.readFileSync(file, "utf8"), text);
      }
    }),
  ),
);

it.effect(
  "steps the removed child-ask guess recorded show nowhere and go with the next change",
  () =>
    withConfig(
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const file = NodePath.join(config.stateDir, NEEDS_YOU_STEPS_FILE);
        NodeFS.mkdirSync(config.stateDir, { recursive: true });
        const guessed = { ...STEP, id: "step_child_task-1", step: "A delegated task asks you: x" };
        const settled = { ...guessed, id: "step_child_task-2", state: "done", settledAt: 2 };
        NodeFS.writeFileSync(file, JSON.stringify({ version: 1, steps: [guessed, STEP, settled] }));
        const store = yield* makeNeedsYouStore;
        assert.deepStrictEqual(yield* store.read, { ok: true, records: [STEP] });
        assert.deepStrictEqual(yield* store.read, { ok: true, records: [STEP] });
        yield* store.update((records) => ({ records, answer: null }));
        assert.deepStrictEqual(JSON.parse(NodeFS.readFileSync(file, "utf8")).steps, [STEP]);
      }),
    ),
);

it.effect("without the server's config nothing is listed and nothing reads as recorded", () =>
  Effect.gen(function* () {
    const store = yield* makeNeedsYouStore;
    assert.deepStrictEqual(yield* store.read, { ok: true, records: [] });
    const failed = yield* store.update(() => ({ records: [STEP], answer: 1 })).pipe(Effect.flip);
    assert.include(failed, "keeps no steps");
  }),
);
