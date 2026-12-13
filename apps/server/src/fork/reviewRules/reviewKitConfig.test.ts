// @effect-diagnostics nodeBuiltinImport:off
// Fork: TypeScript replay of `fork-kit/review/review-kit.vectors.json`, keeping `reviewKitConfig.ts`
// and Python `review_kit.py` in lockstep on every config and runner-assignment rule.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";

import {
  assignReviewKitRunners,
  parseReviewKitConfig,
  type ReviewKitBaseRunner,
  type ReviewKitRunner,
} from "./reviewKitConfig.ts";

interface VectorConfigCase {
  readonly name: string;
  readonly raw?: string;
  readonly config?: unknown;
  readonly reads: boolean;
  readonly error_contains?: string;
}

interface VectorAssignmentCase {
  readonly name: string;
  readonly config: unknown;
  readonly weight: "critical" | "normal" | "light";
  readonly lenses: ReadonlyArray<string>;
  readonly expected: Record<string, Record<string, unknown>>;
}

const V = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../../fork-kit/review/review-kit.vectors.json", import.meta.url),
    "utf8",
  ),
) as {
  readonly configs: ReadonlyArray<VectorConfigCase>;
  readonly assignments: ReadonlyArray<VectorAssignmentCase>;
};

const toRawRunner = (runner: ReviewKitBaseRunner | ReviewKitRunner): Record<string, unknown> => ({
  ...(runner.driver === undefined ? {} : { driver: runner.driver }),
  model: runner.model,
  effort: runner.effort,
  ...(runner.effortOption === undefined ? {} : { effort_option: runner.effortOption }),
  ...("fallback" in runner && runner.fallback !== undefined
    ? { fallback: toRawRunner(runner.fallback) }
    : {}),
});

describe("reviewKitConfig: shared review-kit.vectors.json", () => {
  it("parses and refuses every config vector identically to review_kit.py", () => {
    assert.isAtLeast(V.configs.length, 20);
    for (const v of V.configs) {
      const raw = v.raw ?? JSON.stringify(v.config);
      const result = parseReviewKitConfig(raw);
      if (v.reads) {
        assert.isObject(result, `${v.name}: ${String(result)}`);
      } else {
        assert.isString(result, `${v.name}: expected refusal`);
        if (v.error_contains !== undefined) {
          assert.include(result as string, v.error_contains, v.name);
        }
      }
    }
  });

  it("assigns runners identically to review_kit.py for every assignment vector", () => {
    assert.isAtLeast(V.assignments.length, 5);
    for (const v of V.assignments) {
      const parsed = parseReviewKitConfig(JSON.stringify(v.config));
      if (typeof parsed === "string") throw new Error(`${v.name}: ${parsed}`);
      const assigned = assignReviewKitRunners(parsed, v.lenses, v.weight);
      const got: Record<string, Record<string, unknown>> = {};
      for (const [lens, runner] of assigned) {
        got[lens] = toRawRunner(runner);
      }
      assert.deepStrictEqual(got, v.expected, v.name);
    }
  });
});
