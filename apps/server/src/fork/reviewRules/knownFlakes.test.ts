// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: the known-flake list (knownFlakes.ts): the file's rules, the repository's own list, and when a red
// head still counts as readable for the lenses.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { type CiRerunWorld, knownFailingRerun } from "./ciRerunKnownFailing.ts";
import {
  changedPaths,
  type FailedTest,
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
/** Failed tests as the fork runner names them: the files alone. */
const failed = (...files: ReadonlyArray<string>): ReadonlyArray<FailedTest> =>
  files.map((file) => ({ file, name: null }));
const judge = (over: Partial<RedHeadInput>) =>
  judgeRedHead({ flakes: FLAKES, failures: [], changed: [], issues: OPEN, ...over });
const reasonsOf = (over: Partial<RedHeadInput>) => {
  const verdict = judge(over);
  assert.isFalse(verdict.readable);
  return verdict.readable ? [] : verdict.reasons;
};

describe("parseKnownFlakes: the list file", () => {
  it("a missing file is an empty list; a valid one keeps each entry, its note and the rollups", () => {
    assert.deepStrictEqual(parseKnownFlakes(null), {
      flakes: [],
      rollups: [],
      oneProcess: [],
    });
    assert.deepStrictEqual(parseKnownFlakes(JSON.stringify({ version: 1, flakes: FLAKES })), {
      flakes: FLAKES,
      rollups: [],
      oneProcess: [],
    });
    assert.deepStrictEqual(
      parseKnownFlakes(
        JSON.stringify({
          version: 1,
          rollups: ["ci-result"],
          oneProcess: ["Test Web"],
          flakes: [
            { test: DRAG, name: "drag > drops", issue: 1 },
            { test: DRAG, name: "drag > lifts", issue: 2 },
          ],
        }),
      ),
      {
        flakes: [
          { test: DRAG, name: "drag > drops", issue: 1 },
          { test: DRAG, name: "drag > lifts", issue: 2 },
        ],
        rollups: ["ci-result"],
        oneProcess: ["Test Web"],
      },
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
      [{ version: 1, flakes: [], oneProcess: [3] }, /oneProcess\[0\] is not a check name/u],
      [{ version: 1, flakes: [{ test: DRAG, issue: 1, name: "" }] }, /name is not a test's name/u],
      [
        {
          version: 1,
          flakes: [
            { test: DRAG, issue: 1 },
            { test: DRAG, name: "drag > drops", issue: 2 },
          ],
        },
        /flakes\[1\]\.test .* is listed twice/u,
      ],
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
          { where: "web browser tests", tests: failed(DRAG) },
          { where: "server tests (shard 2)", tests: failed(QUEUE, DRAG) },
        ],
        changed: ["apps/server/src/fork/queue.ts"],
      }),
      {
        readable: true,
        past: [
          { file: DRAG, name: null, issue: 1280 },
          { file: QUEUE, name: null, issue: 1300 },
        ],
      },
    );
  });

  it("an unlisted test, or a part that names no test, leaves the head red", () => {
    const reasons = reasonsOf({
      failures: [
        { where: "server tests", tests: failed(QUEUE, "apps/server/src/other.test.ts") },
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

  it("an entry that names one test leaves any other test of its file red", () => {
    const flakes: ReadonlyArray<KnownFlake> = [{ test: DRAG, name: "drag > drops", issue: 1280 }];
    const drops = { file: DRAG, name: "drag > drops" };
    assert.deepStrictEqual(judge({ flakes, failures: [{ where: "web", tests: [drops] }] }), {
      readable: true,
      past: [{ ...drops, issue: 1280 }],
    });
    const other = { file: DRAG, name: "drag > lifts" };
    assert.deepStrictEqual(
      reasonsOf({ flakes, failures: [{ where: "web", tests: [drops, other, ...failed(DRAG)] }] }),
      [
        `${DRAG} > drag > lifts failed in web and is not on the known-flake list`,
        `${DRAG} failed in web and is not on the known-flake list`,
      ],
    );
  });

  it("a closed issue means fix first; an unread issue or a pull request's number never counts", () => {
    const reasons = reasonsOf({
      failures: [{ where: "tests", tests: failed(DRAG, QUEUE) }],
      issues: new Map([[1280, "closed"]]),
    });
    assert.deepStrictEqual(reasons, [
      `${DRAG} failed in tests; its issue #1280 is closed, so fix it first`,
      `${QUEUE} failed in tests; its issue #1300 could not be read`,
    ]);
    assert.deepStrictEqual(
      reasonsOf({
        failures: [{ where: "tests", tests: failed(DRAG) }],
        issues: new Map([[1280, "pull"]]),
      }),
      [`${DRAG} failed in tests; #1280 is a pull request, not an issue`],
    );
  });

  it("a rollup check is read past beside another red part, never alone", () => {
    const rollup = { where: "ci-result", tests: null };
    assert.deepStrictEqual(
      judge({ rollups: ["ci-result"], failures: [rollup, { where: "web", tests: failed(DRAG) }] }),
      { readable: true, past: [{ file: DRAG, name: null, issue: 1280 }] },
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
        failures: [{ where: "web", tests: failed(DRAG) }],
        changed: changedPaths(rows),
      });
      assert.deepStrictEqual(reasons, [
        `${DRAG} failed in web, and this pull request changes it, so its red may be real`,
      ]);
    }
  });

  it("nothing read, or a list with no entries, is never readable", () => {
    assert.deepStrictEqual(reasonsOf({}), ["no failed part of its CI was read"]);
    assert.deepStrictEqual(
      reasonsOf({ flakes: [], failures: [{ where: "web", tests: failed(DRAG) }] }),
      [`${DRAG} failed in web and is not on the known-flake list`],
    );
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
  const RUNNER = "scripts/tests/sample.test.py";
  const ONE = ["Test Web"];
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

  const DROPS: FailedTest = { file: DRAG, name: "drag > drops" };

  it("names a Vitest test's file and name, and the fork runner's failed or timed-out file; the runner's step line is no test", () => {
    const cases: ReadonlyArray<[ReadonlyArray<CheckAnnotation>, ReadonlyArray<FailedTest>]> = [
      [[STEP, WEB, { ...WEB, message: "second error" }], [DROPS]],
      [
        [STEP, vitest(QUEUE, "src/fork/queue.test.ts > queue > drains")],
        [{ file: QUEUE, name: "queue > drains" }],
      ],
      [[STEP, runner(`${RUNNER} failed (exit 1)`)], failed(RUNNER)],
      [[runner(`${RUNNER} --run Kit.test_a timed out after 300 s`)], failed(RUNNER)],
      [
        [{ level: "warning", path: ".github", title: "", message: "git failed" }, STEP, WEB],
        [DROPS],
      ],
    ];
    for (const [annotations, tests] of cases) {
      assert.deepStrictEqual(redPartOf(check({ annotations }), ONE), {
        where: "Test Web 2",
        tests,
      });
    }
  });

  it("Vitest errors name all that failed only in a one-process job; the fork runner's do in any", () => {
    const at = (name: string, annotations: ReadonlyArray<CheckAnnotation>) =>
      redPartOf(check({ name, annotations }), ONE).tests;
    assert.deepStrictEqual(at("Test Web", [STEP, WEB]), [DROPS]);
    for (const name of ["Test 1", "Test Web extra", "Test Web 2 x"]) {
      assert.isNull(at(name, [STEP, WEB]), name);
    }
    assert.deepStrictEqual(
      at("Fork kit 3", [STEP, runner(`${RUNNER} failed (exit 1)`)]),
      failed(RUNNER),
    );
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
        redPartOf(check(over), ONE),
        { where: "Test Web 2", tests: null },
        JSON.stringify(over),
      );
    }
  });
});

describe("knownFailingRerun: ci_rerun on a known-failing red", () => {
  const BASE = "b".repeat(40);
  const red = (name: string, file: string): RedCheck => ({
    name,
    conclusion: "failure",
    steps: ["success", "failure"],
    annotations: [
      { level: "failure", path: file, title: null, message: `${file} failed (exit 1)` },
    ],
  });
  const world = (checks: ReadonlyArray<RedCheck>): CiRerunWorld => ({
    repo: "o/r",
    readPullRefs: (pr) =>
      Effect.succeed(pr === 7 ? { open: true, base: BASE, head: "a".repeat(40) } : null),
    readFile: (ref, path) =>
      Effect.succeed(
        ref === BASE && path === KNOWN_FLAKES_PATH
          ? JSON.stringify({ version: 1, flakes: FLAKES })
          : null,
      ),
    readRedChecks: () => Effect.succeed(checks),
  });
  const OTHER = "scripts/other.test.py";

  it.effect(
    "a red whose failed test is listed is refused; an unlisted red, or another check, re-runs",
    () =>
      Effect.gen(function* () {
        const both = [red("Fork kit 1", QUEUE), red("Fork kit 2", OTHER)];
        assert.include(
          (yield* knownFailingRerun(world(both), { pr: 7 })) ?? "",
          `${QUEUE} (#1300)`,
        );
        assert.isNull(yield* knownFailingRerun(world([red("Fork kit 2", OTHER)]), { pr: 7 }));
        assert.isNull(yield* knownFailingRerun(world(both), { pr: 7, check: "Fork kit 2" }));
      }),
  );
});
