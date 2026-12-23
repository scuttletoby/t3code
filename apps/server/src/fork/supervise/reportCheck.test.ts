/**
 * Fork (issue 810, step 1): a child's report against the records, one row per claim the records
 * can prove or disprove. The state question: an empty report and a brief with no items check
 * nothing, and nothing not read is claimed.
 */
import { assert, describe, it } from "@effect/vitest";

import { checkReport, mismatchText, type ReportRecords } from "./reportCheck.ts";

const A = "a".repeat(40);
const B = "b".repeat(40);
const URL = "https://github.com/o/r/pull/7";
const COMMENT = "https://github.com/o/r/issues/5#issuecomment-123";
const line = (head: string, checks = "pending") =>
  `PR ${URL}, head ${head}, checks and reviews ${checks}`;
const records = (parts: Partial<ReportRecords> = {}): ReportRecords => ({
  comments: new Map(),
  login: "bot",
  startedAt: "2026-12-22T10:00:00Z",
  ...parts,
});
const pr = (
  head: string | null,
  extra: { checks?: "passing" | "failing" | "pending" | null } = {},
) => ({
  found: true as const,
  head,
  checks: extra.checks ?? null,
  earlierHeads: [A],
});

const table: ReadonlyArray<{
  readonly name: string;
  readonly report: string;
  readonly brief?: string;
  readonly records: ReportRecords;
  readonly expected: ReadonlyArray<string>;
}> = [
  {
    name: "a reported head the PR never had",
    report: `Done.\n${line("c".repeat(40))}`,
    records: records({ pr: pr(B) }),
    expected: [`PR o/r#7 head is ${B}, not the reported ${"c".repeat(40)}, which it never had`],
  },
  {
    name: "a head the forge read did not show is no proof against the report",
    report: `Done.\n${line("c".repeat(40), "green")}`,
    records: records({ pr: pr(null, { checks: "failing" }) }),
    expected: [],
  },
  {
    name: "a reported head the PR had before a later push is superseded, not a mismatch",
    report: line(A.slice(0, 9), "green"),
    records: records({ pr: pr(B, { checks: "failing" }) }),
    expected: [],
  },
  {
    name: "a reported short head of the PR's head, pending then, green now",
    report: `**${line(B.slice(0, 7))}**`,
    records: records({ pr: pr(B, { checks: "passing" }) }),
    expected: [],
  },
  {
    name: "reported green while the head is red",
    report: line(B, "green"),
    records: records({ pr: pr(B, { checks: "failing" }) }),
    expected: [`the report says checks passed, but they are failing on PR o/r#7 head ${B}`],
  },
  {
    name: "reported green while the head still runs",
    report: line(B, "all passed"),
    records: records({ pr: pr(B, { checks: "pending" }) }),
    expected: [`the report says checks passed, but they are pending on PR o/r#7 head ${B}`],
  },
  {
    name: "only the last PR line counts, and green with reviews pending claims no green",
    report: `${line("c".repeat(40), "green")}\n${line(B, "green, reviews pending")}`,
    records: records({ pr: pr(B, { checks: "pending" }) }),
    expected: [],
  },
  {
    name: "a PR the forge does not have",
    report: line(B),
    records: records({ pr: { found: false } }),
    expected: ["PR o/r#7 does not exist"],
  },
  {
    name: "a PR not read claims nothing",
    report: line(B, "green"),
    records: records(),
    expected: [],
  },
  {
    name: "brief items 1-3, the report answers 1 and 3",
    brief: "Do this.\n1. Fix it.\n  1. Not an item.\n2) Test it.\n```\n4. code\n```\n3. Push.",
    report: "1. done\n- 3. not done: blocked on #12",
    records: records(),
    expected: ["brief item 2 not reported"],
  },
  {
    name: "named comments: missing, another account's, older than the task, fine",
    report: [
      `Posted ${COMMENT} and ${COMMENT}.`,
      "https://github.com/o/r/pull/7#issuecomment-124",
      "https://github.com/o/r/issues/5#issuecomment-125",
      "https://github.com/o/r/issues/5#issuecomment-126",
      "https://github.com/o/r/issues/5#issuecomment-127 (not read)",
    ].join("\n"),
    records: records({
      comments: new Map([
        ["123", { found: false }],
        ["124", { found: true, author: "Someone", createdAt: "2026-12-22T11:00:00Z" }],
        ["125", { found: true, author: "BOT", createdAt: "2026-12-22T09:00:00Z" }],
        ["126", { found: true, author: "bot", createdAt: "2026-12-22T11:00:00Z" }],
      ]),
    }),
    expected: [
      `comment ${COMMENT} does not exist`,
      "comment https://github.com/o/r/pull/7#issuecomment-124 was posted by Someone, not this machine's login",
      "comment https://github.com/o/r/issues/5#issuecomment-125 was posted at 2026-12-22T09:00:00Z, before the task started",
    ],
  },
  {
    name: "an empty report and a brief with no numbered items check nothing",
    brief: "Fix the bug, then push.",
    report: "",
    records: records({ pr: pr(B) }),
    expected: [],
  },
];

describe("checkReport", () => {
  it.each(table)("$name", (row) => {
    const input = { report: row.report, brief: row.brief ?? null, records: row.records };
    assert.deepStrictEqual(checkReport(input).map(mismatchText), row.expected);
  });
});
