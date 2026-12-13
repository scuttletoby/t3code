// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: the port of review_config.parse_review's refusals (reviewConfig.ts). It replays the gate's own shared
// `review_configs` vectors, which review_judge.test.py runs through the gate's parser, and every valid `configs` block.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";

import { globWitness, reviewBlockProblems } from "./reviewConfig.ts";

const V = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../../fork-ci/actions/pr-queue/review.vectors.json", import.meta.url),
    "utf8",
  ),
);

describe("T3 refuses exactly the review blocks the gate's parser refuses", () => {
  it("every review_configs vector: refused here exactly when review_config.parse_review refuses it", () => {
    assert.isAtLeast(V.review_configs.length, 30);
    for (const v of V.review_configs) {
      const problems = reviewBlockProblems(v.review);
      assert.strictEqual(problems.length > 0, v.refused, `${v.name}: ${problems.join("; ")}`);
    }
  });

  it("every round_configs vector: a review.rounds value is taken exactly when review_config._rounds takes it", () => {
    assert.isAtLeast(V.round_configs.length, 39);
    for (const v of V.round_configs) {
      const problems = reviewBlockProblems({ ...V.configs.basic, rounds: v.rounds });
      assert.strictEqual(problems.length === 0, v.reads, `${v.name}: ${problems.join("; ")}`);
    }
  });

  it("every valid `configs` block parses here too", () => {
    for (const [name, block] of Object.entries(V.configs)) {
      assert.deepStrictEqual(reviewBlockProblems(block), [], name);
    }
  });

  it("globWitness finds a path both globs match, or none", () => {
    assert.isNotNull(globWitness("**/*.md", "src/**"));
    assert.isNull(globWitness("docs/*.md", "src/**"));
    assert.isNull(globWitness("a/?", "a/bc"));
    assert.strictEqual(globWitness("**", "**"), "x");
  });
});
