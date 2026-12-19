import { describe, expect, it } from "@effect/vitest";

import { childAskChange, ownerAskLine } from "./childAsks.ts";
import type { StepRecord } from "./needsYouSteps.ts";

const task = (result: string | null) =>
  ({
    id: "node-1",
    threadId: "parent-1",
    title: "Fix the lint",
    prompt: "Fix the lint",
    result,
  }) as Parameters<typeof childAskChange>[1];

describe("child asks", () => {
  it("finds a plain-text ask, not a NEED line, a negation, a quote or code", () => {
    expect(ownerAskLine("Done.\nThe merge is waiting on you: approve the deploy.")).toBe(
      "The merge is waiting on you: approve the deploy.",
    );
    expect(ownerAskLine("The owner needs to sign in again.")).toBe(
      "The owner needs to sign in again.",
    );
    expect(
      ownerAskLine(
        [
          "NEED: the owner must pick a name.",
          "Nothing needs you here.",
          "> waiting on you",
          "```",
          "needs you",
          "```",
        ].join("\n"),
      ),
    ).toBeNull();
  });

  it("records the ask once on the parent, also after the owner marked it done", () => {
    const first = childAskChange([], task("PR is green. Needs your review."), 1_000);
    expect(first.answer).toBe("recorded");
    expect(first.records).toHaveLength(1);
    const record = first.records![0]!;
    expect(record).toMatchObject({ id: "step_child_node-1", threadId: "parent-1" });
    expect(record.step).toContain("Needs your review.");

    // The same event again (a replay or a later update of the ended task): nothing new.
    expect(childAskChange(first.records!, task("PR is green. Needs your review."), 2_000)).toEqual({
      records: null,
      answer: "already",
    });
    const done: StepRecord = { ...record, state: "done", settledAt: 3_000 };
    expect(childAskChange([done], task("PR is green. Needs your review."), 4_000)).toEqual({
      records: null,
      answer: "already",
    });
    // No result or no ask: nothing to write.
    expect(childAskChange([], task(null), 1_000)).toEqual({ records: null, answer: "none" });
    expect(childAskChange([], task("All done."), 1_000)).toEqual({ records: null, answer: "none" });
  });
});
