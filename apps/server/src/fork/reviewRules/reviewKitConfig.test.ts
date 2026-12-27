// oxlint-disable effecttsgo/node-builtin-import -- the test reads the shared vectors file from disk synchronously.
// Fork: TypeScript replay of `fork-kit/review/review-kit.vectors.json`, keeping `reviewKitConfig.ts`
// and Python `review_kit.py` in lockstep on every config and runner-assignment rule.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";
import type { ReviewWeight } from "@t3tools/contracts/settings";

import {
  parseReviewKitConfig,
  type ReviewKitBaseRunner,
  type ReviewKitConfig,
  type ReviewKitRunner,
  type ReviewKitWeightEntry,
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

const isRunnerList = (entry: ReviewKitWeightEntry): entry is ReadonlyArray<ReviewKitRunner> =>
  Array.isArray(entry);

/**
 * Test-only: `review_kit.assign_runners` (kit-only, for `plan`). lens_start puts T3's own lens,
 * approach and second-reviewer runners first (`resolveLensRunner`), so this pins the kit's half only.
 */
function assignReviewKitRunners(
  config: ReviewKitConfig,
  lenses: ReadonlyArray<string>,
  weight: ReviewWeight,
): Map<string, ReviewKitRunner> {
  const tier = Object.hasOwn(config.weightRunners, weight)
    ? config.weightRunners[weight]
    : undefined;
  const out = new Map<string, ReviewKitRunner>();
  let slot = 0;
  for (const name of lenses) {
    if (Object.hasOwn(config.lensRunners, name)) {
      out.set(name, config.lensRunners[name]!);
    } else if (tier !== undefined && isRunnerList(tier)) {
      out.set(name, tier[slot % tier.length]!);
      slot += 1;
    } else if (tier !== undefined) {
      out.set(name, tier);
    } else {
      out.set(name, config.runner);
    }
  }
  return out;
}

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
