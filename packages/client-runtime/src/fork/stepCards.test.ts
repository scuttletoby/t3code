import type { ForkOwnerReadAnswer, MirrorEntry, ScopedThreadRef } from "@t3tools/contracts";
import { mSource } from "gt-i18n";
import { describe, expect, it } from "vite-plus/test";

import { stepCardFrom, stepCards } from "./stepCards.ts";

const NOW = 1_800_000_000_000;
const thread = { environmentId: "home", threadId: "thread:top" } as unknown as ScopedThreadRef;
const answer = (...entries: ReadonlyArray<object>) =>
  ({
    view: "mirror",
    mirror: {
      threadId: thread.threadId,
      entries: entries.map((entry) => ({
        taskId: null,
        task: "Fix login",
        machine: null,
        childThreadId: "thread:helper",
        promptId: "step_1",
        kind: "step",
        label: "Sign in",
        since: NOW - 5 * 60_000,
        status: "open",
        reason: null,
        ...entry,
      })) as unknown as ReadonlyArray<MirrorEntry>,
    },
  }) as ForkOwnerReadAnswer;

describe("the steps a phone shows above the composer", () => {
  it("says which thread asks and since when, here and on a linked machine", () => {
    const box = { environmentId: "box", label: "build box" };
    const cards = stepCards(
      answer({}, { promptId: "step_2", machine: box, since: NOW - 26 * 3_600_000 }),
      thread,
      NOW,
    );
    expect(cards.map((card) => [card.id, card.environmentId, card.step])).toEqual([
      ["step_1", "home", "Sign in"],
      ["step_2", "box", "Sign in"],
    ]);
    expect(cards.map((card) => stepCardFrom(card, mSource))).toEqual([
      "Asked by Fix login · waiting 5 min",
      "Asked by Fix login on build box · waiting 1 day",
    ]);
  });

  it("shows open steps only, an unsafe link not at all, and an older server's without its age", () => {
    const cards = stepCards(
      answer(
        { kind: "question" },
        { status: "offline" },
        { link: "javascript:alert(1)", since: undefined },
      ),
      thread,
      NOW,
    );
    expect(cards).toHaveLength(1);
    expect(cards[0]!.link).toBeUndefined();
    expect(stepCardFrom(cards[0]!, mSource)).toBe("Asked by Fix login");
    expect(stepCards({ view: "unavailable", why: "not_run" }, thread, NOW)).toEqual([]);
  });
});
