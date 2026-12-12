// @effect-diagnostics nodeBuiltinImport:off
// Fork: the known-flake list (knownFlakes.ts): the file's rules, the repository's own list, and when a red
// head still counts as readable for the lenses.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";

import {
  changedPaths,
  flakeIssues,
  judgeRedHead,
  KNOWN_FLAKES_PATH,
  parseKnownFlakes,
  redPartOf,
  type CheckAnnotation,
  type IssueState,
  type KnownFlake,
  type RedCheck,
  type RedHeadInput,
} from "./knownFlakes.ts";

const ROOT = new URL("../../../../../", import.meta.url);
const DRAG = "apps/web/src/components/chat/ComposerDrag.browser.test.tsx";
const QUEUE = "apps/server/src/fork/queue.test.ts";
const FLAKES: ReadonlyArray<KnownFlake> = [
  { test: DRAG, issue: 1280 },
  { test: QUEUE, issue: 1300, note: "teardown race" },
];
const OPEN = new Map<number, IssueState>([
  [1280, "open"],
  [1300, "open"],
]);
const judge = (over: Partial<RedHeadInput>) =>
  judgeRedHead({ flakes: FLAKES, failures: [], changed: [], issues: OPEN, ...over });
const reasonsOf = (over: Partial<RedHeadInput>) => {
  const verdict = judge(over);
  assert.isFalse(verdict.readable);
  return verdict.readable ? [] : verdict.reasons;
};

describe("parseKnownFlakes: the list file", () => {
  it("a missing file is an empty list; a valid one keeps each entry, its note and the rollups", () => {
    assert.deepStrictEqual(parseKnownFlakes(null), { flakes: [], rollups: [] });
    assert.deepStrictEqual(parseKnownFlakes(JSON.stringify({ version: 1, flakes: FLAKES })), {
      flakes: FLAKES,
      rollups: [],
    });
    assert.deepStrictEqual(
      parseKnownFlakes(JSON.stringify({ version: 1, rollups: ["ci-result"], flakes: [] })),
      { flakes: [], rollups: ["ci-result"] },
    );
  });

  it("a wrong file is refused as a whole, with the reason", () => {
    const cases: ReadonlyArray<[unknown, RegExp]> = [
      [[], /not a JSON object/u],
      [{ version: 2, flakes: [] }, /`version` is not 1/u],
      [{ version: 1 }, /`flakes` is not a list/u],
      [{ version: 1, flakes: [], skip: [] }, /keys this version does not know: skip/u],
      [{ version: 1, flakes: [], rollups: "ci-result" }, /`rollups` is not a list/u],
      [{ version: 1, flakes: [], rollups: [" ci-result"] }, /rollups\[0\] is not a check name/u],
      [{ version: 1, flakes: [], rollups: ["a", "a"] }, /rollups\[1\] a is listed twice/u],
      [{ version: 1, flakes: ["a.test.ts"] }, /flakes\[0\] is not an object/u],
      [{ version: 1, flakes: [{ test: DRAG }] }, /flakes\[0\]\.issue is not an issue number/u],
      [{ version: 1, flakes: [{ test: DRAG, issue: 0 }] }, /issue is not an issue number/u],
      [{ version: 1, flakes: [{ test: DRAG, issue: 1.5 }] }, /issue is not an issue number/u],
      [{ version: 1, flakes: [{ test: DRAG, issue: "1280" }] }, /issue is not an issue number/u],
      [
        { version: 1, flakes: [{ test: DRAG, issue: 1, why: "x" }] },
        /keys this version does not know: why/u,
      ],
      [{ version: 1, flakes: [{ test: DRAG, issue: 1, note: 3 }] }, /note is not text/u],
      [{ version: 1, flakes: [{ test: 3, issue: 1 }] }, /test is not a path/u],
      [{ version: 1, flakes: [{ test: "", issue: 1 }] }, /is empty/u],
      [{ version: 1, flakes: [{ test: "/abs/a.test.ts", issue: 1 }] }, /starts with \//u],
      [{ version: 1, flakes: [{ test: "apps\\a.test.ts", issue: 1 }] }, /backslash/u],
      [{ version: 1, flakes: [{ test: "apps/**/*.test.ts", issue: 1 }] }, /glob character/u],
      [
        { version: 1, flakes: [{ test: "apps/../a.test.ts", issue: 1 }] },
        /empty, \. or \.\. folder/u,
      ],
      [
        { version: 1, flakes: [{ test: "apps//a.test.ts", issue: 1 }] },
        /empty, \. or \.\. folder/u,
      ],
      [{ version: 1, flakes: [{ test: " a.test.ts", issue: 1 }] }, /spaces around it/u],
      [
        {
          version: 1,
          flakes: [
            { test: DRAG, issue: 1 },
            { test: DRAG, issue: 2 },
          ],
        },
        /flakes\[1\]\.test .* is listed twice/u,
      ],
    ];
    for (const [value, reason] of cases) {
      const parsed = parseKnownFlakes(JSON.stringify(value));
      assert.isString(parsed, JSON.stringify(value));
      assert.match(parsed as string, reason);
    }
    assert.match(parseKnownFlakes("{") as string, /not JSON/u);
  });

  it("the repository's own list is valid, and every test it lists exists", () => {
    const text = NodeFS.readFileSync(new URL(KNOWN_FLAKES_PATH, ROOT), "utf8");
    const list = parseKnownFlakes(text);
    if (typeof list === "string") throw new Error(list);
    for (const flake of list.flakes) {
      assert.isTrue(
        NodeFS.existsSync(new URL(flake.test, ROOT)),
        `${flake.test} is listed but missing`,
      );
    }
  });
});

describe("judgeRedHead: a red head the lenses may still read", () => {
  it("red only on listed tests with open issues the pull request does not change: readable, naming them", () => {
    assert.deepStrictEqual(
      judge({
        failures: [
          { where: "web browser tests", tests: [DRAG] },
          { where: "server tests (shard 2)", tests: [QUEUE, DRAG] },
        ],
        changed: ["apps/server/src/fork/queue.ts"],
      }),
      { readable: true, flakes: FLAKES },
    );
  });

  it("an unlisted test, or a part that names no test, leaves the head red", () => {
    const reasons = reasonsOf({
      failures: [
        { where: "server tests", tests: [QUEUE, "apps/server/src/other.test.ts"] },
        { where: "lint", tests: null },
        { where: "typecheck", tests: [] },
      ],
    });
    assert.deepStrictEqual(reasons, [
      "apps/server/src/other.test.ts failed in server tests and is not on the known-flake list",
      "lint failed without naming a failed test",
      "typecheck failed without naming a failed test",
    ]);
  });

  it("a closed issue means fix first; an unread issue or a pull request's number never counts", () => {
    const reasons = reasonsOf({
      failures: [{ where: "tests", tests: [DRAG, QUEUE] }],
      issues: new Map([[1280, "closed"]]),
    });
    assert.deepStrictEqual(reasons, [
      `${DRAG} failed in tests; its issue #1280 is closed, so fix it first`,
      `${QUEUE} failed in tests; its issue #1300 could not be read`,
    ]);
    assert.deepStrictEqual(
      reasonsOf({
        failures: [{ where: "tests", tests: [DRAG] }],
        issues: new Map([[1280, "pull"]]),
      }),
      [`${DRAG} failed in tests; #1280 is a pull request, not an issue`],
    );
  });

  it("a rollup check is read past beside another red part, never alone", () => {
    const rollup = { where: "ci-result", tests: null };
    assert.deepStrictEqual(
      judge({ rollups: ["ci-result"], failures: [rollup, { where: "web", tests: [DRAG] }] }),
      { readable: true, flakes: [FLAKES[0]!] },
    );
    assert.deepStrictEqual(reasonsOf({ rollups: ["ci-result"], failures: [rollup] }), [
      "ci-result failed and no other part did, so its red is its own",
    ]);
  });

  it("a listed test the pull request changes may be really red: not read past", () => {
    for (const rows of [
      [["M", DRAG]],
      [["R100", "apps/web/old.browser.test.tsx", DRAG]],
      [["R090", DRAG, "apps/web/new.browser.test.tsx"]],
    ]) {
      const reasons = reasonsOf({
        failures: [{ where: "web", tests: [DRAG] }],
        changed: changedPaths(rows),
      });
      assert.deepStrictEqual(reasons, [
        `${DRAG} failed in web, and this pull request changes it, so its red may be real`,
      ]);
    }
  });

  it("nothing read, or a list with no entries, is never readable", () => {
    assert.deepStrictEqual(reasonsOf({}), ["no failed part of its CI was read"]);
    assert.deepStrictEqual(reasonsOf({ flakes: [], failures: [{ where: "web", tests: [DRAG] }] }), [
      `${DRAG} failed in web and is not on the known-flake list`,
    ]);
  });

  it("the issues to read are each listed once, in list order", () => {
    assert.deepStrictEqual(
      flakeIssues([...FLAKES, { test: "a/b.test.ts", issue: 1280 }]),
      [1280, 1300],
    );
  });
});

describe("redPartOf: the failed tests one red check names", () => {
  const STEP = {
    level: "failure",
    path: ".github",
    title: "",
    message: "Process completed with exit code 1.",
  };
  const vitest = (path: string, title: string): CheckAnnotation => ({
    level: "failure",
    path,
    title,
    message: "AssertionError: expected 4 to equal 3",
  });
  const RUNNER = "fork-kit/common/tests/kit_install.test.py";
  const runner = (message: string): CheckAnnotation => ({
    level: "failure",
    path: RUNNER,
    title: null,
    message,
  });
  const check = (over: Partial<RedCheck>): RedCheck => ({
    name: "Test Web 2",
    conclusion: "failure",
    steps: ["success", "failure", "success"],
    annotations: [STEP],
    ...over,
  });
  const WEB = vitest(
    DRAG,
    "[browser (chromium)] src/components/chat/ComposerDrag.browser.test.tsx > drag > drops",
  );

  it("names a Vitest test's file and the fork runner's failed or timed-out file; the runner's step line is no test", () => {
    const cases: ReadonlyArray<[ReadonlyArray<CheckAnnotation>, ReadonlyArray<string>]> = [
      [[STEP, WEB, { ...WEB, message: "second error" }], [DRAG]],
      [[STEP, vitest(QUEUE, "src/fork/queue.test.ts > queue > drains")], [QUEUE]],
      [[STEP, runner(`${RUNNER} failed (exit 1)`)], [RUNNER]],
      [[runner(`${RUNNER} --run Kit.test_a timed out after 300 s`)], [RUNNER]],
      [
        [{ level: "warning", path: ".github", title: "", message: "git failed" }, STEP, WEB],
        [DRAG],
      ],
    ];
    for (const [annotations, tests] of cases) {
      assert.deepStrictEqual(redPartOf(check({ annotations })), { where: "Test Web 2", tests });
    }
  });

  it("names nothing for an incomplete job, another error, or as many errors as GitHub keeps", () => {
    const none: ReadonlyArray<Partial<RedCheck>> = [
      { conclusion: "cancelled", annotations: [STEP, WEB] },
      { conclusion: "timed_out", annotations: [STEP, WEB] },
      { steps: null, annotations: [STEP, WEB] },
      { steps: ["failure", "failure"], annotations: [STEP, WEB] },
      { annotations: [STEP] },
      // A list-entry problem of the runner names a file, but no failed test.
      { annotations: [STEP, runner(`${RUNNER} is not listed; add its entry file`)] },
      { annotations: [STEP, WEB, { ...WEB, title: "Unhandled error" }] },
      { annotations: [STEP, vitest(DRAG, "src/other.browser.test.tsx > x")] },
      { annotations: Array.from({ length: 10 }, () => WEB) },
    ];
    for (const over of none) {
      assert.deepStrictEqual(
        redPartOf(check(over)),
        { where: "Test Web 2", tests: null },
        JSON.stringify(over),
      );
    }
  });
});
