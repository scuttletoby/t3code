// Fork: the record of the overrides lens_arm posted (lensArmOverrides.ts): a missing file is none posted, and an
// unreadable one refuses, naming the file and what a person does (it never clears by itself).
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import * as LensArmOverrides from "./lensArmOverrides.ts";

const KEY = { repo: "owner/repo", pr: 7, head: "a".repeat(40) };

it.layer(NodeServices.layer)("lens_arm's record of its overrides", (it) => {
  it.effect("missing: none posted; written: found by repo, pull request and head", () =>
    Effect.gen(function* () {
      const dir = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
      const store = yield* LensArmOverrides.make(dir);
      assert.strictEqual(yield* store.find(KEY), null);
      yield* store.add({ ...KEY, commentId: 9, url: null, postedAt: "2026-11-29T00:00:00Z" });
      assert.strictEqual((yield* store.find({ ...KEY, repo: "Owner/Repo" }))?.commentId, 9);
      assert.strictEqual(yield* store.find({ ...KEY, head: "b".repeat(40) }), null);
    }),
  );

  it.effect("corrupt: a LensArmRecordError naming the file and that a person moves it aside", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const dir = yield* fs.makeTempDirectoryScoped();
      const file = (yield* Path.Path).join(dir, "lens-arm-overrides.json");
      yield* fs.writeFileString(file, "{not json");
      const store = yield* LensArmOverrides.make(dir);
      const error = yield* Effect.flip(store.find(KEY));
      assert.strictEqual(error._tag, "LensArmRecordError");
      assert.include(error.message, file);
      assert.include(error.message, "moves that file aside");
    }),
  );
});
