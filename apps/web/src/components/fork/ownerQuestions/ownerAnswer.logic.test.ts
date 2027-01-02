import {
  DEFAULT_OWNER_QUESTION_RULE,
  type IssueDetail,
  type OwnerQuestionRule,
} from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  answerEach,
  answerQuestion,
  labelsAfterAnswer,
  ownerAnswerWarning,
  ownerDecisionBody,
  postOwnerAnswer,
  shouldHideAfterPost,
} from "./ownerAnswer.logic";

const RULE = DEFAULT_OWNER_QUESTION_RULE;

// What does the Inbox post, so the rule then reads the question as answered?
describe("ownerDecisionBody", () => {
  it("starts a plain answer with the rule's decision prefix", () => {
    const body = ownerDecisionBody("  yes, B  ", RULE);
    expect(body).toBe("Owner decision: yes, B");
  });

  it("keeps an answer that already starts as a decision", () => {
    expect(ownerDecisionBody("Owner decision (in chat): no", RULE)).toBe(
      "Owner decision (in chat): no",
    );
  });

  it("prefixes 'Owner decision needed', which is not an answer", () => {
    expect(ownerDecisionBody("Owner decision needed later", RULE)).toBe(
      "Owner decision: Owner decision needed later",
    );
  });

  it("posts nothing for an empty answer", () => {
    expect(ownerDecisionBody("   \n", RULE)).toBeNull();
  });

  it("uses a renamed rule's prefix", () => {
    const rule: OwnerQuestionRule = { ...RULE, decisionPrefix: "Decision" };
    expect(ownerDecisionBody("go", rule)).toBe("Decision: go");
  });
});

// Which labels does the issue keep once answered?
describe("labelsAfterAnswer", () => {
  const labels = (...names: string[]) => names.map((name) => ({ name }));

  it("drops the waiting label, whatever its case, and keeps the rest", () => {
    expect(labelsAfterAnswer(labels("bug", "Status:Needs-Owner-Decision"), RULE)).toEqual(["bug"]);
  });

  it("writes nothing when the issue does not carry the label (asked by title)", () => {
    expect(labelsAfterAnswer(labels("bug"), RULE)).toBeNull();
    expect(labelsAfterAnswer([], RULE)).toBeNull();
  });
});

// In which order does posting write, and what is left when a step fails?
describe("postOwnerAnswer", () => {
  const ok = { _tag: "Success" } as const;
  const refused = { _tag: "Failure", why: "refused" } as const;
  const run = (options: {
    readonly body?: string;
    readonly labels?: ReadonlyArray<string>;
    readonly mayChangeLabels?: boolean;
    readonly comment?: typeof ok | typeof refused;
    readonly setLabels?: typeof ok | typeof refused;
  }) => {
    const writes: string[] = [];
    const outcome = postOwnerAnswer({
      body: options.body ?? "Owner decision: yes",
      labels: (options.labels ?? ["bug", RULE.label]).map((name) => ({ name })),
      rule: RULE,
      mayChangeLabels: options.mayChangeLabels ?? true,
      comment: async (body) => {
        writes.push(`comment ${body}`);
        return options.comment ?? ok;
      },
      setLabels: async (labels) => {
        writes.push(`labels ${labels.join(",")}`);
        return options.setLabels ?? ok;
      },
    });
    return outcome.then((result) => ({ result, writes }));
  };

  it.each([
    ["later", "when"],
    ["Owner decision: parked", "when"],
    ["not sure, you decide", "decision"],
    ["Replace X with Y?", "decision"],
  ])("warns before posting %s and keeps the question labelled", async (text, reason) => {
    const body = ownerDecisionBody(text, RULE)!;
    expect(ownerAnswerWarning(body, RULE)).toBe(reason);
    const { writes } = await run({ body });
    expect(writes).toEqual([`comment ${body}`]);
  });

  it("hides only a posted decision and takes the waiting label off after posting", async () => {
    const clear = ownerAnswerWarning("Owner decision: yes. What about the rest?", RULE);
    const unclear = ownerAnswerWarning("Owner decision: later", RULE);
    expect(shouldHideAfterPost(true, unclear)).toBe(false);
    expect(shouldHideAfterPost(true, clear)).toBe(true);
    expect(shouldHideAfterPost(false, clear)).toBe(false);
    const { result, writes } = await run({});
    expect(writes).toEqual(["comment Owner decision: yes", "labels bug"]);
    expect(result).toEqual({ kind: "posted", labelLeft: null });
  });

  it("leaves the label alone when the post fails, so the question still waits", async () => {
    const { result, writes } = await run({ comment: refused });
    expect(writes).toEqual(["comment Owner decision: yes"]);
    expect(result).toEqual({ kind: "not-posted", failure: refused });
  });

  it("sends no label write for a question asked by title", async () => {
    const { result, writes } = await run({ labels: ["bug"] });
    expect(writes).toEqual(["comment Owner decision: yes"]);
    expect(result).toEqual({ kind: "posted", labelLeft: null });
  });

  it("says why the label stayed: not allowed, or the write failed", async () => {
    const notAllowed = await run({ mayChangeLabels: false });
    expect(notAllowed.writes).toEqual(["comment Owner decision: yes"]);
    expect(notAllowed.result).toEqual({ kind: "posted", labelLeft: { reason: "not-allowed" } });
    const failed = await run({ setLabels: refused });
    expect(failed.result).toEqual({ kind: "posted", labelLeft: { failure: refused } });
  });
});

// Is every answer posted once, to the question as it was shown?
describe("answerQuestion and answerEach", () => {
  const issue = (key: string, extra: Partial<IssueDetail> = {}) =>
    ({
      key,
      title: `Question ${key}?`,
      body: "Recommendation: yes",
      state: { category: "open", name: "Open" },
      labels: [{ name: RULE.label }],
      comments: [],
      events: [],
      ...extra,
    }) as unknown as IssueDetail;

  /** A tracker that loses the connection for the keys in `lost`, before or after it posted. */
  const tracker = (issues: ReadonlyArray<IssueDetail>) => {
    const now = new Map(issues.map((each) => [each.key, each]));
    const lost = new Map<string, "before" | "after">();
    const answer = (shown: IssueDetail) =>
      answerQuestion({
        shown,
        body: "Owner decision: yes",
        rule: RULE,
        read: async () => now.get(shown.key) ?? null,
        access: () => ({ comment: true, labels: true }),
        comment: async (body) => {
          const when = lost.get(shown.key);
          lost.delete(shown.key);
          if (when !== "before") {
            const current = now.get(shown.key)!;
            const comment = { body, createdAt: "2026-10-02T00:00:00.000Z" } as never;
            now.set(shown.key, { ...current, comments: [...current.comments, comment] });
          }
          return when ? { _tag: "Failure", when } : { _tag: "Success" };
        },
        setLabels: async () => ({ _tag: "Success" }),
        outcomeUnknown: () => true,
      });
    return { now, lost, answer };
  };

  it("posts nothing to an issue that was closed, answered, changed or cannot be read", async () => {
    const shown = issue("1");
    const decided = { body: "Owner decision: no", createdAt: "2026-10-02T00:00:00.000Z" } as never;
    for (const [why, fresh] of [
      ["closed", issue("1", { state: { category: "closed", name: "Closed" } })],
      ["answered", issue("1", { comments: [decided] })],
      ["changed", issue("1", { body: "Recommendation: no" })],
      ["changed", issue("1", { title: "Something else", labels: [] })],
      ["unread", issue("1", { commentsUnavailable: true })],
      ["unread", null],
    ] as const) {
      const world = tracker([]);
      if (fresh) world.now.set("1", fresh);
      expect(await world.answer(shown)).toEqual({ kind: "not-posted", why });
      expect(world.now.get("1")).toBe(fresh ?? undefined);
    }
  });

  it("answers one by one, stops before the next, and a second run posts only what is left", async () => {
    const issues = ["1", "2", "3", "4"].map((key) => issue(key));
    const world = tracker(issues);
    world.lost.set("1", "before").set("2", "after");
    const run = async (stopAfter: string) => {
      const ends: string[] = [];
      await answerEach(issues, {
        answer: world.answer,
        stopped: () => ends.some((end) => end.startsWith(stopAfter)),
        ended: ({ key }, end) =>
          void ends.push(`${key} ${end.kind === "posted" ? "posted" : end.why}`),
      });
      return ends;
    };
    expect(await run("3")).toEqual(["1 unknown", "2 unknown", "3 posted"]);
    expect(await run("none")).toEqual(["1 posted", "2 answered", "3 answered", "4 posted"]);
    for (const { comments } of world.now.values()) expect(comments).toHaveLength(1);
  });
});
