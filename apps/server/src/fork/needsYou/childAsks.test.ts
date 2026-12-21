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

  it("ignores feature names, quoted/code/parenthesised spans, table rows, and descriptive prose while keeping real asks", () => {
    expect(
      ownerAskLine(
        [
          '- Shows a compact "Allow this once?" banner ... plus "Waiting on you") ...',
          "| **One assistant across projects** (... Waiting on you) | Live ...",
          "Updated the `Waiting on you` list.",
          "Added a banner (shown under Waiting on you) for approvals.",
          "Updated the Waiting on you page to sort oldest first.",
          "Shows a banner when a task is waiting on you.",
        ].join("\n"),
      ),
    ).toBeNull();
    expect(ownerAskLine("The owner must sign in to X")).toBe("The owner must sign in to X");
    expect(ownerAskLine('The owner must sign in to "Example App" (on the laptop).')).toBe(
      'The owner must sign in to "Example App" (on the laptop).',
    );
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
