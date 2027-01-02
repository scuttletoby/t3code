// Is "Waiting on you" one list in the right order, and may one yes settle a question?
import {
  DEFAULT_OWNER_QUESTION_RULE,
  type IssueDetail,
  type OwnerQuestionEntry,
  type WaitingFacts,
} from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  questionChecksOf,
  versionSince,
  waitingAge,
  waitingGroups,
  waitingQuestion,
} from "./waitingList.logic";

const RULE = DEFAULT_OWNER_QUESTION_RULE;
const ASKED = Date.parse("2026-10-01T00:00:00.000Z");
const DAY = 24 * 60 * 60_000;

const detail = (body: string, extra: Partial<IssueDetail> = {}) =>
  ({
    tracker: "github",
    scope: "example/app",
    key: "7",
    title: "Owner question: Show prices with tax?",
    createdAt: new Date(ASKED).toISOString(),
    author: { login: "sam" },
    viewer: "sam",
    labels: [{ name: RULE.label }],
    events: [],
    writable: true,
    capabilities: { comment: true },
    viewerPermissions: { comment: true },
    body,
    ...extra,
  }) as unknown as IssueDetail;
const EASY =
  "**Recommendation:** yes, with tax (fairly sure).\n**If no answer:** The prices stay without tax.\n**Quick yes:** yes";
const question = (
  issue: IssueDetail,
  checks: Parameters<typeof waitingQuestion>[2] = [],
): ReturnType<typeof waitingQuestion> =>
  waitingQuestion(issue as unknown as OwnerQuestionEntry, issue, checks, RULE);

it("puts stopped work first, then the longest waiting, and counts every row once", () => {
  const row = (key: string, stops: boolean, since: number | null, quick = false) => ({
    key,
    stops,
    since,
    quick,
  });
  const rows = [
    row("question today", false, 30),
    row("quick today", false, 30, true),
    row("question last week", false, 10),
    row("device, unknown since when", true, null),
    row("command", true, 29),
    row("sign-in", true, 20),
    row("quick last week", false, 11, true),
  ];
  const groups = waitingGroups(rows, (each) => each.quick);
  expect(groups.thought.map(({ key }) => key)).toEqual([
    "sign-in",
    "command",
    "device, unknown since when",
    "question last week",
    "question today",
  ]);
  expect(groups.quick.map(({ key }) => key)).toEqual(["quick last week", "quick today"]);
  expect(groups.count).toBe(groups.thought.length + groups.quick.length);
  expect(groups.stopped).toBe(3);
});

it("says how long in whole minutes, hours or days", () => {
  const ages = [-5, 0.5, 59, 60, 23 * 60 + 59, 24 * 60, 16 * 24 * 60].map((minutes) => {
    const { count, unit } = waitingAge(0, minutes * 60_000);
    return `${count} ${unit}`;
  });
  expect(ages).toEqual(["1 min", "1 min", "59 min", "1 h", "23 h", "1 day", "16 day"]);
});

describe("waitingQuestion", () => {
  it("shows only the question, its recommendation and what happens until then", () => {
    expect(question(detail(EASY))).toMatchObject({
      text: "Show prices with tax?",
      recommendation: "yes, with tax (fairly sure).",
      answer: "yes, with tax",
      until: "the prices stay without tax",
      askedAt: ASKED,
      quick: true,
    });
    const topic = detail("Question: Which plan?\nRecommendation: the small one", {
      title: "Hosting plan",
    });
    expect(question(topic).text).toBe("Which plan?");
  });

  it("settles nothing with one yes unless the issue says so, clearly and from someone trusted", () => {
    const label = (isBot: boolean) =>
      ({ kind: "labeled", detail: RULE.label, actor: { isBot }, createdAt: "2026-10-02" }) as never;
    const stranger = { author: { login: "eve" } } as Partial<IssueDetail>;
    const quick = (issue: IssueDetail) => question(issue).quick;
    expect(quick(detail("Recommendation: yes"))).toBe(false);
    expect(quick(detail("Recommendation: later\nQuick yes: yes"))).toBe(false);
    expect(quick(detail(EASY, stranger))).toBe(false);
    expect(quick(detail(EASY, { ...stranger, events: [label(true)] }))).toBe(false);
    expect(quick(detail(EASY, { ...stranger, events: [label(false)] }))).toBe(true);
    expect(quick(detail(EASY, { writable: false }))).toBe(false);
  });

  it("keeps a question the daily check flagged out of Quick yes, until it is asked again", () => {
    const flag = (checkedAt: number) => ({
      repository: "Example/App",
      number: 7,
      reason: "issue-closed",
      issue: 3,
      checkedAt,
    });
    const flagged = question(detail(EASY), [flag(ASKED + DAY)]);
    expect([flagged.quick, flagged.again?.reason]).toEqual([false, "issue-closed"]);
    expect(question(detail(EASY), [flag(ASKED - DAY)])).toMatchObject({ quick: true, again: null });
    // Not known yet whether it is flagged.
    expect(question(detail(EASY), null).quick).toBe(false);
  });
});

it("takes an older machine as flagging nothing, and an unreadable check as not known", () => {
  const facts = (extra: Partial<WaitingFacts> = {}): WaitingFacts => ({
    signedOutSince: {},
    questionChecks: { state: "read", questions: [] },
    ...extra,
  });
  const unreadable = facts({ questionChecks: { state: "unreadable" } });
  expect(questionChecksOf([null, facts()])).toEqual({ checks: [], unreadable: false });
  expect(questionChecksOf([undefined, facts()])).toEqual({ checks: null, unreadable: false });
  expect(questionChecksOf([null, unreadable])).toEqual({ checks: null, unreadable: true });
  const runs = (version: string, since: number) => facts({ build: { version, since } });
  expect(versionSince("2.0.0", [runs("2.0.0", 8), runs("2.0.0", 5), runs("1.0.0", 1), null])).toBe(
    5,
  );
  expect(versionSince("2.0.0", [runs("1.0.0", 1), null, undefined])).toBeNull();
});
