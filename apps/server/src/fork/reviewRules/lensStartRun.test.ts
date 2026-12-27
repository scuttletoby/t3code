// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: the `lens_start` tool's run (lensStartRun.ts): what it reads, which children it starts through the
// delegate_task path, its refusals, a repeat, and `afterCi` (a wait on the CI checks the config names).
import * as NodeFS from "node:fs";
import { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import { effectiveReviewRules, type EffectiveReviewRules } from "@t3tools/contracts/settings";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import {
  afterCiReport,
  afterRedCiReport,
  ciChecksOf,
  delegateInputOf,
  lensPosts,
  LensReadError,
  lensStartNamespace,
  ownerLineMemory,
  pacingTieOf,
  parseQueueConfig,
  runLensStart,
  type CheckoutState,
  type LensStartWorld,
  type PullRead,
  type RawPost,
  type StartAnswer,
  type StoredChild,
  type WaitForCiAnswer,
} from "./lensStartRun.ts";
import type { IssueState, RedCheck } from "./knownFlakes.ts";
import { gateReads, type LensStartChild } from "./lensStart.ts";

const ON = effectiveReviewRules({ preset: "recommended" });
const HEAD = "a".repeat(40);
const NEWER = "b".repeat(40);
const OLD = ["1", "2", "3", "4"].map((x) => x.repeat(40));
const LENS_PROMPT = "Read the code paths the change touches, and their callers.";

const CONFIG = {
  required_checks: ["ci-result", "head_check"],
  merge_method: "squash",
  bot_logins: ["robot"],
  lens_author_associations: ["OWNER"],
  override: { prefix: "override for head", author_association: "OWNER" },
  ready_command: "x",
  push_command: "git push",
  lens_format_doc: "doc",
  head_check: "head_check",
  review: {
    version: 1,
    mode: "enforce",
    rules: [
      { name: "gate", weight: "critical", paths: [".github/**"], lenses: ["code", "state"] },
      { name: "code", weight: "normal", paths: ["**"], lenses: ["code"] },
    ],
    lenses: {
      code: { prompt: "lenses/code.md" },
      state: { prompt: "lenses/state.md" },
      approach: { prompt: "lenses/approach.md" },
    },
    min_lenses: { critical: 2, normal: 1, light: 0 },
    rounds: { approach_at: 3, max: 4, approach_lens: "approach" },
    findings: true,
    override_authors: [],
    state_line: false,
  },
};

const lensPost = (
  lens: string,
  sha: string,
  when: string,
  extra: Partial<RawPost> = {},
): RawPost => ({
  body: `lens: ${lens} · reviewer: x · read at: ${sha}\nstate: fine\nblocker: none\nmajor: none`,
  when,
  url: `https://example.test/c/${lens}-${sha.slice(0, 4)}`,
  login: "owner",
  bot: false,
  association: "OWNER",
  edited: false,
  hidden: false,
  ...extra,
});
/** A lens report with a major: the read after it is a fix round (the cap counts fix rounds, not reads). */
const fixPost = (lens: string, sha: string, when: string): RawPost => {
  const clean = lensPost(lens, sha, when);
  return { ...clean, body: clean.body.replace("major: none", "major: fixed in the next round") };
};

interface Scene {
  rules?: EffectiveReviewRules;
  pull?: Partial<PullRead> | null;
  config?: unknown;
  files?: Record<string, string>;
  changes?: ReadonlyArray<ReadonlyArray<string>>;
  checkout?: CheckoutState | null;
  children?: StoredChild[];
  running?: (child: StoredChild) => boolean;
  start?: (child: LensStartChild) => StartAnswer;
  waitForCi?: () => WaitForCiAnswer;
  /** The head's failed checks (readRedChecks); absent: none. */
  redChecks?: ReadonlyArray<RedCheck>;
  /** Issue states readIssue answers; a missing number is unknown (null). */
  issues?: Record<number, IssueState>;
  /** The head GitHub names at the second read (just before the start). */
  headLater?: string;
  /** The waits whose owner line an earlier answer gave (ownerLineGivenBefore), shared across calls of one test. */
  told?: Set<string>;
}

/** A world over one made-up repo; records what it started and every wait it asked for. */
function world(scene: Scene = {}) {
  const started: LensStartChild[] = [];
  const waits: Array<{ number: number; head: string; checks: ReadonlyArray<string> }> = [];
  const children: StoredChild[] = [...(scene.children ?? [])];
  let reads = 0;
  const pull: PullRead | null =
    scene.pull === null
      ? null
      : {
          number: 7,
          state: "open",
          head: HEAD,
          base: "main",
          headBranch: "feat/x",
          posts: [],
          ...scene.pull,
        };
  const files: Record<string, string> = {
    ".github/pr-queue.json": JSON.stringify(scene.config ?? CONFIG),
    "lenses/code.md": LENS_PROMPT,
    "lenses/state.md": "Ask the state question.",
    "lenses/approach.md": "Judge the approach.",
    ...scene.files,
  };
  const w: LensStartWorld = {
    rules: scene.rules ?? ON,
    repo: "owner/repo",
    readPull: (number) =>
      Effect.sync(() => {
        reads += 1;
        if (pull === null || number !== pull.number) return null;
        return reads > 1 && scene.headLater !== undefined
          ? { ...pull, head: scene.headLater }
          : pull;
      }),
    readFile: (ref, path) =>
      Effect.sync(() => {
        assert.strictEqual(ref, "main", "every file is read at the base");
        return files[path] ?? null;
      }),
    readChanges: () => Effect.succeed(scene.changes ?? [["M", "src/x.ts"]]),
    readRedChecks: (head) =>
      Effect.sync(() => {
        assert.strictEqual(head, HEAD, "the failed checks are read at the head");
        return scene.redChecks ?? [];
      }),
    readIssue: (number) => Effect.succeed(scene.issues?.[number] ?? null),
    checkout: () => Effect.succeed(scene.checkout === undefined ? null : scene.checkout),
    children: {
      list: Effect.sync(() => [...children]),
      add: (child) => Effect.sync(() => void children.push(child)),
    },
    childRunning: (child) => Effect.succeed(scene.running?.(child) ?? true),
    start: (child) =>
      Effect.sync(() => {
        const answer = scene.start?.(child) ?? {
          type: "started" as const,
          taskId: `task-${started.length + 1}`,
          childThreadId: `child-${started.length + 1}`,
        };
        if (answer.type === "started") started.push(child);
        return answer;
      }),
    ...(scene.told === undefined
      ? {}
      : {
          ownerLineGivenBefore: (key: string) =>
            Effect.sync(() => {
              const before = scene.told!.has(key);
              scene.told!.add(key);
              return before;
            }),
        }),
    waitForCi: (args) =>
      Effect.sync(() => {
        waits.push(args);
        return scene.waitForCi?.() ?? { type: "waiting", waitId: "w_aaaaaaaaaa" };
      }),
  };
  return { w, started, waits, children };
}

describe("lens_start: starts", () => {
  it.effect(
    "plans from the config, prompts and comments at the base and starts one review child per lens",
    () =>
      Effect.gen(function* () {
        const { w, started, children } = world({ changes: [["M", ".github/ci.yml"]] });
        const result = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(result.state, "started");
        assert.deepStrictEqual(started.map((c) => c.lens).toSorted(), ["code", "state"]);
        const code = started.find((c) => c.lens === "code")!;
        assert.strictEqual(code.requestId, `lens/owner/repo#7/${HEAD}/code`);
        // The server's prompt: the frame, the base's lens prompt, the state question word for word.
        assert.include(code.prompt, "Read only");
        assert.include(code.prompt, LENS_PROMPT);
        assert.include(code.prompt, ON.preset === "recommended" ? ON.stateQuestion : "");
        assert.include(code.prompt, "Answer it in a line starting `state:`.");
        assert.include(code.prompt, "starting `blocker:`, `major:` or `minor:`");
        assert.include(code.prompt, "review round 1");
        // One child per lens, never two lenses in one child.
        assert.isTrue(started.every((c) => c.prs.length === 1));
        assert.strictEqual(children.length, 2);
        assert.deepStrictEqual(children[0]!.prs, [{ number: 7, head: HEAD }]);
      }),
  );

  it("starts each child through delegate_task as a review child, on the lens's runner", () => {
    if (ON.preset !== "recommended") throw new Error("off");
    const input = delegateInputOf({
      requestId: "lens/owner/repo#7/x/code",
      attempt: 1,
      replaces: [],
      lens: "code",
      key: "code",
      runner: ON.runner,
      title: "lens code #7",
      prompt: "p",
      prs: [{ number: 7, head: HEAD, round: 1 }],
    });
    assert.strictEqual(input.role, "review");
    assert.strictEqual(input.clientRequestId, "lens/owner/repo#7/x/code");
    assert.strictEqual(input.task, "p");
    assert.strictEqual(input.mode, "async");
    assert.deepStrictEqual(input.target, {
      driverKind: ON.runner.driver,
      model: ON.runner.model,
      options: [{ id: "effort", value: ON.runner.effort }],
    });
    // One request namespace per orchestrator thread, whatever its session: a repeat is the same task.
    assert.strictEqual(lensStartNamespace("thread-1"), lensStartNamespace("thread-1"));
  });

  it.effect(
    "each child started is tied, for the usage pacing gate, to the open head it was confirmed at (#1638)",
    () =>
      Effect.gen(function* () {
        const { w, started } = world({});
        yield* runLensStart(w, { pr: 7 });
        assert.isAbove(started.length, 0);
        for (const child of started) {
          assert.deepStrictEqual(pacingTieOf(child), {
            kind: "lens",
            prs: [{ number: 7, head: HEAD }],
          });
        }
      }),
  );

  it.effect(
    "from round 2 the prompt asks to check each earlier finding, then the changes since",
    () =>
      Effect.gen(function* () {
        const { w, started } = world({
          pull: { posts: [fixPost("code", OLD[0]!, "2026-11-20T00:00:00Z")] },
        });
        yield* runLensStart(w, { pr: 7 });
        assert.include(started[0]!.prompt, "review round 2");
        assert.include(
          started[0]!.prompt,
          "check each earlier finding first, then the changes since",
        );
      }),
  );
});

describe("lens_start: runs again", () => {
  it.effect("a second call for the same head returns the running child and starts nothing", () =>
    Effect.gen(function* () {
      const first = world();
      yield* runLensStart(first.w, { pr: 7 });
      assert.strictEqual(first.started.length, 1);
      const again = world({ children: first.children, running: () => true });
      const result = yield* runLensStart(again.w, { pr: 7 });
      assert.strictEqual(again.started.length, 0);
      assert.strictEqual(result.state, "nothing");
      assert.deepStrictEqual(
        result.running.map((r) => r.requestId),
        [`lens/owner/repo#7/${HEAD}/code`],
      );
    }),
  );

  it.effect("a lens whose newest read is this head is not started again", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        pull: { posts: [lensPost("code", HEAD, "2026-11-22T00:00:00Z")] },
      });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(started.length, 0);
      assert.deepStrictEqual(result.alreadyRead, ["code"]);
    }),
  );

  it.effect(
    "a child that ended without a read starts again as the next attempt, with a new id",
    () =>
      Effect.gen(function* () {
        const first = world();
        yield* runLensStart(first.w, { pr: 7 });
        const again = world({ children: first.children, running: () => false });
        yield* runLensStart(again.w, { pr: 7 });
        assert.strictEqual(again.started.length, 1);
        assert.strictEqual(again.started[0]!.attempt, 2);
        assert.notStrictEqual(again.started[0]!.requestId, first.started[0]!.requestId);
      }),
  );

  it.effect("old or empty state: no stored children and no comments is a first start", () =>
    Effect.gen(function* () {
      const { w, started } = world({ children: [] });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(result.state, "started");
      assert.strictEqual(started.length, 1);
    }),
  );
});

describe("lens_start: refusals", () => {
  const refused = (scene: Scene, request: { pr: number; head?: string } = { pr: 7 }) =>
    Effect.gen(function* () {
      const { w, started } = world(scene);
      const result = yield* runLensStart(w, request);
      assert.strictEqual(started.length, 0);
      assert.strictEqual(result.state, "refused");
      return result.refused.join(" | ");
    });

  it.effect("review rules off", () =>
    Effect.gen(function* () {
      const why = yield* refused({ rules: effectiveReviewRules(undefined) });
      assert.include(why, "review rules are off");
    }),
  );

  it.effect("no repo (no remote, no project repo): refused, saying how to name one", () =>
    Effect.gen(function* () {
      const { w, started } = world();
      const result = yield* runLensStart({ ...w, repo: null }, { pr: 7 });
      assert.strictEqual(started.length, 0);
      assert.strictEqual(result.state, "refused");
      assert.include(
        result.refused.join(" | "),
        "projectSettingsOverrides.<project id>.reviewRulesRepo",
      );
    }),
  );

  it.effect(
    "some lenses started and one refused: `next` names the refused one too (review r1)",
    () =>
      Effect.gen(function* () {
        const { w, started } = world({
          changes: [["M", ".github/ci.yml"]],
          start: (child) =>
            child.lens === "state"
              ? { type: "refused", code: "provider_unavailable", message: "no codex provider here" }
              : { type: "started", taskId: "task-x", childThreadId: null },
        });
        const result = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(result.state, "started");
        assert.deepStrictEqual(
          started.map((c) => c.lens),
          ["code"],
        );
        assert.lengthOf(result.refused, 1);
        assert.include(result.next, "lens state is not started: no codex provider here");
        assert.include(result.next, "lens_arm");
      }),
  );

  it.effect("a runner whose effort the model policy forbids: nothing more starts on it", () =>
    Effect.gen(function* () {
      let asked = 0;
      const { w, started } = world({
        changes: [["M", ".github/ci.yml"]],
        // The policy refuses the first child; a second on the same runner is never asked.
        start: () =>
          (asked += 1) === 1
            ? {
                type: "refused",
                code: "model_unavailable",
                message: "effort high is not allowed for this model",
              }
            : { type: "started", taskId: "task-x", childThreadId: null },
      });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(asked, 1);
      assert.strictEqual(started.length, 0);
      assert.strictEqual(result.state, "refused");
      assert.lengthOf(result.refused, 2);
      assert.include(result.refused[0]!, "effort high is not allowed");
      assert.include(result.refused[1]!, "its runner");
    }),
  );

  it.effect("a round above rounds.max", () =>
    Effect.gen(function* () {
      const posts = OLD.map((sha, i) => fixPost("code", sha, `2026-11-2${i}T00:00:00Z`));
      const why = yield* refused({ pull: { posts } });
      assert.include(why, "past the cap of 4");
    }),
  );

  it.effect("a dirty checkout of the pull request's branch", () =>
    Effect.gen(function* () {
      const why = yield* refused({
        checkout: { branch: "feat/x", head: HEAD, dirty: true, ahead: false },
      });
      assert.include(why, "uncommitted");
    }),
  );

  it.effect("unpushed commits on the pull request's branch", () =>
    Effect.gen(function* () {
      const why = yield* refused({
        checkout: { branch: "feat/x", head: NEWER, dirty: false, ahead: true },
      });
      assert.include(why, "not pushed");
    }),
  );

  it.effect("a checkout on another branch is not the head's business", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        checkout: { branch: "main", head: NEWER, dirty: true, ahead: true },
      });
      yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(started.length, 1);
    }),
  );

  it.effect("a head that moved since the caller read it, and one that moves before the start", () =>
    Effect.gen(function* () {
      const said = yield* refused({}, { pr: 7, head: NEWER });
      assert.include(said, "read the pull request again");
      const moved = yield* refused({ headLater: NEWER });
      assert.include(moved, "call lens_start again");
    }),
  );

  it.effect("an unknown pull request, and a base without the config", () =>
    Effect.gen(function* () {
      assert.include(yield* refused({ pull: null }), "no pull request #7");
      assert.include(yield* refused({ files: { ".github/pr-queue.json": "{" } }), "cannot be read");
    }),
  );
});

const FLAKY = "apps/web/src/x.browser.test.tsx";
const FLAKE_LIST = {
  ".github/fork-known-flakes.json": JSON.stringify({
    version: 1,
    rollups: ["ci-result"],
    oneProcess: ["Test Web"],
    flakes: [{ test: FLAKY, issue: 1678 }],
  }),
};
const OPEN_FLAKE: Record<number, IssueState> = { 1678: "open" };
/** A failed GitHub Actions job: one failed step, a Vitest error per named file. */
const redCheck = (name: string, files: ReadonlyArray<string>): RedCheck => ({
  name,
  conclusion: "failure",
  steps: ["success", "failure"],
  annotations: files.map((path) => ({
    level: "failure",
    path,
    title: `${path} > a test`,
    message: "x",
  })),
});
// The gate's own check is red until the lenses read: never a reason.
const RED_ON_FLAKE = [
  redCheck("Test Web 1", [FLAKY]),
  redCheck("ci-result", []),
  redCheck("head_check", []),
];

describe("lens_start afterCi", () => {
  it("waits on the config's required checks, the gate's own check left out", () => {
    const config = parseQueueConfig(JSON.stringify(CONFIG));
    if (typeof config === "string") throw new Error(config);
    assert.deepStrictEqual(ciChecksOf(config), ["ci-result"]);
  });

  it.effect("registers a wait for the head's CI and starts nothing yet", () =>
    Effect.gen(function* () {
      const { w, started, waits } = world();
      const result = yield* runLensStart(w, { pr: 7, afterCi: true });
      assert.strictEqual(result.state, "waiting");
      assert.strictEqual(result.waitId, "w_aaaaaaaaaa");
      assert.strictEqual(started.length, 0);
      assert.deepStrictEqual(waits, [{ number: 7, head: HEAD, checks: ["ci-result"] }]);
    }),
  );

  it.effect(
    "a config whose only required check is the gate's own: no CI to wait for, starts now",
    () =>
      Effect.gen(function* () {
        const { w, started, waits } = world({
          config: { ...CONFIG, required_checks: ["head_check"] },
        });
        const result = yield* runLensStart(w, { pr: 7, afterCi: true });
        assert.deepStrictEqual(waits, []);
        assert.strictEqual(result.state, "started");
        assert.strictEqual(started.length, 1);
        assert.isTrue(result.notes.some((note) => note.includes("no CI to wait for")));
      }),
  );

  it.effect("CI already green at the head: starts now", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        waitForCi: () => ({ type: "met", outcome: "passed", detail: "ok" }),
      });
      const result = yield* runLensStart(w, { pr: 7, afterCi: true });
      assert.strictEqual(result.state, "started");
      assert.strictEqual(started.length, 1);
    }),
  );

  it.effect(
    "CI already red: starts only when every red is a known flake, else the caller is told why",
    () =>
      Effect.gen(function* () {
        const red = { type: "met", outcome: "failed", detail: "ci-result failed." } as const;
        const cases: ReadonlyArray<[Scene, number]> = [
          [{}, 0],
          [{ files: FLAKE_LIST }, 0],
          [{ files: FLAKE_LIST, redChecks: RED_ON_FLAKE }, 0],
          [
            {
              files: FLAKE_LIST,
              redChecks: [...RED_ON_FLAKE, redCheck("Lint", [])],
              issues: OPEN_FLAKE,
            },
            0,
          ],
          [
            {
              files: FLAKE_LIST,
              redChecks: RED_ON_FLAKE,
              issues: OPEN_FLAKE,
              changes: [["M", FLAKY]],
            },
            0,
          ],
          [{ files: FLAKE_LIST, redChecks: RED_ON_FLAKE, issues: OPEN_FLAKE }, 1],
        ];
        for (const [scene, starts] of cases) {
          const { w, started } = world({ ...scene, waitForCi: () => red });
          const result = yield* runLensStart(w, { pr: 7, afterCi: true });
          assert.strictEqual(started.length, starts, JSON.stringify(scene));
          if (starts === 0) {
            assert.strictEqual(result.state, "nothing");
            assert.include(result.next, "ci-result failed.");
          } else {
            assert.strictEqual(result.state, "started");
            assert.isTrue(result.notes.some((note) => note.includes(`red only on known flakes`)));
          }
        }
      }),
  );

  it.effect("the wait's red wake starts the lenses only past known flakes, and says so", () =>
    Effect.gen(function* () {
      const flaky = world({ files: FLAKE_LIST, redChecks: RED_ON_FLAKE, issues: OPEN_FLAKE });
      const result = yield* runLensStart(flaky.w, { pr: 7, head: HEAD, ciRed: true });
      assert.strictEqual(flaky.started.length, 1);
      assert.deepStrictEqual(flaky.waits, []);
      const report = afterRedCiReport(7, HEAD, result) ?? "";
      assert.include(report, `red only on known flakes`);
      assert.include(report, `${FLAKY} > a test (#1678)`);
      assert.include(report, "started code");

      // That message is not delivered (a restart, a timeout, a failed send): WaitService runs the action again. The
      // wake says no second message means fix and push, so the repeat must tell of the lens it finds.
      const repeat = yield* runLensStart(flaky.w, { pr: 7, head: HEAD, ciRed: true });
      assert.strictEqual(flaky.started.length, 1, "no lens starts twice");
      const told = afterRedCiReport(7, HEAD, repeat) ?? "";
      assert.include(told, "has code running already");
      assert.include(told, "red only on known flakes");
      // Also when GitHub does not answer the repeat's reads.
      const blind = yield* runLensStart(
        {
          ...flaky.w,
          readRedChecks: () => Effect.fail(new LensReadError({ message: "HTTP 502" })),
        },
        { pr: 7, head: HEAD, ciRed: true },
      );
      assert.include(afterRedCiReport(7, HEAD, blind) ?? "", "has code running already");

      const real = world({
        files: FLAKE_LIST,
        redChecks: [redCheck("Lint", [])],
        issues: OPEN_FLAKE,
      });
      const none = yield* runLensStart(real.w, { pr: 7, head: HEAD, ciRed: true });
      assert.strictEqual(real.started.length, 0);
      assert.strictEqual(none.state, "nothing");
      assert.include(none.next, "Lint failed without naming a failed test");
      assert.isNull(afterRedCiReport(7, HEAD, none));
    }),
  );

  it.effect("a red wake that judged nothing says why: a refused start, list or GitHub read", () =>
    Effect.gen(function* () {
      const flaky: Scene = { files: FLAKE_LIST, redChecks: RED_ON_FLAKE, issues: OPEN_FLAKE };
      const dirty = { branch: "feat/x", head: HEAD, dirty: true, ahead: false };
      const badList = { ".github/fork-known-flakes.json": "{" };
      const cases: ReadonlyArray<[Scene, Partial<LensStartWorld>, string]> = [
        [{ ...flaky, checkout: dirty }, {}, "uncommitted changes"],
        [{ ...flaky, pull: { head: NEWER } }, {}, "Not started:"],
        [
          { ...flaky, files: badList },
          {},
          "fork-known-flakes.json at main is refused: it is not JSON",
        ],
        [
          flaky,
          { readRedChecks: () => Effect.fail(new LensReadError({ message: "HTTP 502" })) },
          "could not be told: HTTP 502",
        ],
        [
          flaky,
          { readIssue: () => Effect.fail(new LensReadError({ message: "HTTP 503" })) },
          "could not be told: HTTP 503",
        ],
      ];
      for (const [scene, over, says] of cases) {
        const { w, started } = world(scene);
        const result = yield* runLensStart({ ...w, ...over }, { pr: 7, head: HEAD, ciRed: true });
        assert.strictEqual(started.length, 0, says);
        const report = afterRedCiReport(7, HEAD, result) ?? "";
        assert.include(report, "started nothing");
        assert.include(report, says);
      }
      // The call that finds CI already red names the refused list too.
      const { w } = world({
        files: badList,
        waitForCi: () => ({ type: "met", outcome: "failed", detail: "ci-result failed." }),
      });
      assert.include(
        (yield* runLensStart(w, { pr: 7, afterCi: true })).next,
        "is refused: it is not JSON",
      );
      // An empty list is no trouble: the red is real.
      const empty = world({
        files: { ".github/fork-known-flakes.json": JSON.stringify({ version: 1, flakes: [] }) },
        redChecks: RED_ON_FLAKE,
      });
      const real = yield* runLensStart(empty.w, { pr: 7, head: HEAD, ciRed: true });
      assert.strictEqual(empty.started.length, 0);
      assert.isNull(afterRedCiReport(7, HEAD, real));
    }),
  );

  it.effect("a call that would be refused is refused at once, before any wait", () =>
    Effect.gen(function* () {
      const posts = OLD.map((sha, i) => fixPost("code", sha, `2026-11-2${i}T00:00:00Z`));
      const { w, waits } = world({ pull: { posts } });
      const result = yield* runLensStart(w, { pr: 7, afterCi: true });
      assert.strictEqual(result.state, "refused");
      assert.deepStrictEqual(waits, []);
    }),
  );

  it.effect("nothing left to read: no wait either", () =>
    Effect.gen(function* () {
      const { w, waits } = world({
        pull: { posts: [lensPost("code", HEAD, "2026-11-22T00:00:00Z")] },
      });
      const result = yield* runLensStart(w, { pr: 7, afterCi: true });
      assert.strictEqual(result.state, "nothing");
      assert.deepStrictEqual(waits, []);
    }),
  );
});

describe("lens_start: which posts count", () => {
  it.effect("a bot's and a stranger's lens-looking comments count for nothing", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        pull: {
          posts: [
            lensPost("code", HEAD, "2026-11-22T00:00:00Z", { login: "robot" }),
            lensPost("code", HEAD, "2026-11-22T00:00:01Z", { association: "NONE" }),
          ],
        },
      });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(started.length, 1);
      assert.deepStrictEqual(result.alreadyRead, []);
    }),
  );

  it.effect("an edited report reads nothing: the lens starts again", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        pull: { posts: [lensPost("code", HEAD, "2026-11-22T00:00:00Z", { edited: true })] },
      });
      yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(started.length, 1);
    }),
  );
});

describe("lensPosts reads overrides as the gate does (review r2)", () => {
  const config = () => {
    const parsed = parseQueueConfig(
      JSON.stringify({ ...CONFIG, lens_author_associations: ["OWNER", "MEMBER"] }),
    );
    if (typeof parsed === "string") throw new Error(parsed);
    return parsed;
  };
  const over = (extra: Partial<RawPost>): RawPost => ({
    ...lensPost("code", HEAD, "2026-11-28T10:00:00Z"),
    body: `override for head ${HEAD}: vouched`,
    ...extra,
  });

  it("an override whose hidden flag was not read (hidden: null) is no override", () => {
    const [post] = lensPosts([over({ hidden: null })], config());
    assert.strictEqual(post?.override, undefined);
    assert.strictEqual(post?.unread, true);
  });

  it("an override by an author with no lens association is overrideOnly; one by a lens author is not", () => {
    const outside = parseQueueConfig(
      JSON.stringify({
        ...CONFIG,
        override: { prefix: "override for head", author_association: "MEMBER" },
      }),
    );
    if (typeof outside === "string") throw new Error(outside);
    const [only] = lensPosts([over({ association: "MEMBER" })], outside);
    assert.strictEqual(only?.override, HEAD);
    assert.strictEqual(only?.overrideOnly, true);
    const [lens] = lensPosts([over({})], config());
    assert.strictEqual(lens?.override, HEAD);
    assert.strictEqual(lens?.overrideOnly, undefined);
  });

  it("a `lens:` prefix override by a lens author is also a lens post, as the gate scans it", () => {
    const prefixed = parseQueueConfig(
      JSON.stringify({
        ...CONFIG,
        override: { prefix: "lens: override", author_association: "OWNER" },
      }),
    );
    if (typeof prefixed === "string") throw new Error(prefixed);
    const posts = lensPosts([over({ body: `lens: override ${HEAD}: vouched` })], prefixed);
    assert.strictEqual(posts[0]?.overrideOnly, undefined);
    assert.include([...gateReads(posts, "lens: override").keys()].join(" "), "override");
  });
});

describe("lens_start: rounds.approach_at null is no approach lens", () => {
  const withRounds = (rounds: unknown) => ({ ...CONFIG, review: { ...CONFIG.review, rounds } });
  const read = (rounds: unknown) => parseQueueConfig(JSON.stringify(withRounds(rounds)));
  const NOT_READ = "its `review` block is not one the gate reads";

  it("reads an explicit null, with or without approach_lens; an old 3 / 4 file reads the same", () => {
    for (const rounds of [
      { approach_at: null, max: 2 },
      { approach_at: null, max: 2, approach_lens: "approach" },
      { approach_at: 3, max: 4, approach_lens: "approach" },
    ]) {
      const config = read(rounds);
      if (typeof config === "string") throw new Error(config);
      assert.deepStrictEqual(config.review?.rounds, rounds);
    }
  });

  it("refuses an absent approach_at, a value that is no round and a number without its lens", () => {
    for (const rounds of [
      { max: 2 },
      { max: 2, approach_lens: "approach" },
      { approach_at: "never", max: 2 },
      { approach_at: 3, max: 4 },
      { approach_at: null, max: 2, approach_lens: 7 },
    ]) {
      assert.include(read(rounds), NOT_READ, JSON.stringify(rounds));
    }
  });

  it.effect("round 2 starts no approach lens under 2 / null; under 2 / 2 it does", () =>
    Effect.gen(function* () {
      const posts = [fixPost("code", OLD[0]!, "2026-11-20T00:00:00Z")];
      const lenses = (rounds: unknown) =>
        Effect.gen(function* () {
          const { w, started } = world({ config: withRounds(rounds), pull: { posts } });
          yield* runLensStart(w, { pr: 7 });
          return started.map((c) => c.lens).toSorted();
        });
      assert.deepStrictEqual(yield* lenses({ approach_at: null, max: 2 }), ["code"]);
      assert.deepStrictEqual(yield* lenses({ approach_at: 2, max: 2, approach_lens: "approach" }), [
        "approach",
        "code",
      ]);
    }),
  );
});

describe("lens_start: the shared round_configs and queue_configs vectors", () => {
  const V = JSON.parse(
    NodeFS.readFileSync(
      new URL("../../../../../fork-ci/actions/pr-queue/review.vectors.json", import.meta.url),
      "utf8",
    ),
  );

  it("parseQueueConfig takes a review.rounds value exactly when review_config.py does", () => {
    assert.isAtLeast(V.round_configs.length, 39);
    for (const v of V.round_configs) {
      const review = { ...V.configs.basic, rounds: v.rounds };
      const config = parseQueueConfig(JSON.stringify({ ...CONFIG, review }));
      if (v.reads) {
        if (typeof config === "string") throw new Error(`${v.name}: ${config}`);
        assert.deepStrictEqual(config.review?.rounds, v.rounds, v.name);
      } else {
        assert.isString(config, v.name);
        assert.include(config as string, "rounds", v.name);
      }
    }
  });

  it("parseQueueConfig refuses exactly the queue_configs config.py refuses; head_check is optional", () => {
    assert.isAtLeast(V.queue_configs.length, 11);
    for (const v of V.queue_configs) {
      const config = parseQueueConfig(JSON.stringify(v.config));
      assert.strictEqual(typeof config === "string", v.refused, `${v.name}: ${String(config)}`);
      if (typeof config !== "string") {
        assert.strictEqual(config.headCheck, v.config.head_check ?? null, v.name);
      }
    }
  });
});

describe("lens_start: a second reviewer whose provider cannot run it waits (#888)", () => {
  const OTHER = { driver: ProviderDriverKind.make("codex"), model: "gpt-5.5", effort: "high" };
  const RULES = effectiveReviewRules({
    preset: "recommended",
    secondReviewers: { critical: OTHER },
  });
  const SIGNED_OUT: StartAnswer = {
    type: "refused",
    code: "provider_unavailable",
    message: "Provider codex cannot run a child task: Provider is not authenticated.",
  };
  const HELD: StartAnswer = {
    type: "refused",
    code: "usage_pacing_hold",
    message: "Usage pacing held this task: codex is ahead of its usage pace.",
  };

  it.effect(
    "signed out: the other lenses start, it is asked once on its own runner only, and the owner is told once",
    () =>
      Effect.gen(function* () {
        const asked: LensStartChild[] = [];
        const told = new Set<string>();
        const { w, started } = world({
          rules: RULES,
          changes: [["M", ".github/ci.yml"]],
          told,
          start: (child) => {
            asked.push(child);
            return child.lens === "second-review"
              ? SIGNED_OUT
              : { type: "started", taskId: `task-${child.lens}`, childThreadId: null };
          },
        });
        const first = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(first.state, "started");
        assert.deepStrictEqual(started.map((c) => c.lens).toSorted(), ["code", "state"]);
        // Never swapped: one ask for the second reviewer, on its own runner, and no other start for it.
        const second = asked.filter((c) => c.lens === "second-review");
        assert.lengthOf(second, 1);
        assert.deepStrictEqual(second[0]!.runner, OTHER);
        assert.deepStrictEqual(first.refused, []);
        assert.lengthOf(first.waiting, 1);
        assert.strictEqual(first.waiting[0]!.why, "provider_unavailable");
        assert.deepStrictEqual(first.waiting[0]!.runner, OTHER);
        assert.include(first.waiting[0]!.message, "not authenticated");
        assert.isDefined(first.owner);
        assert.include(first.owner!, "#7 at aaaaaaa");
        assert.include(first.owner!, "codex gpt-5.5");
        assert.include(first.owner!, "does not swap it for another model");
        assert.include(first.next, "Tell the owner now");
        assert.include(first.next, "holds the head");

        // Again on the same head: it waits again, and the caller is asked not to tell the owner twice.
        const again = yield* runLensStart(w, { pr: 7 });
        assert.lengthOf(again.waiting, 1);
        assert.strictEqual(again.owner, first.owner);
        assert.include(again.next, "An earlier lens_start answer gave this wait's owner line");
        assert.include(again.next, "do not tell them again");
      }),
  );

  it.effect("out of usage, alone on the head: nothing starts, nothing is refused, it waits", () =>
    Effect.gen(function* () {
      const { w, started } = world({
        rules: RULES,
        changes: [["M", ".github/ci.yml"]],
        pull: {
          posts: [
            lensPost("code", HEAD, "2026-11-20T00:00:00Z"),
            lensPost("state", HEAD, "2026-11-20T00:00:01Z"),
          ],
        },
        start: (child) =>
          child.lens === "second-review"
            ? HELD
            : { type: "started", taskId: "task-x", childThreadId: null },
      });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(result.state, "nothing");
      assert.lengthOf(started, 0);
      assert.deepStrictEqual(result.refused, []);
      assert.lengthOf(result.waiting, 1);
      assert.strictEqual(result.waiting[0]!.why, "out_of_usage");
      // No ownerLineGivenBefore in the world: the call tells.
      assert.include(result.owner!, "out of usage");
      assert.match(result.next, /^Nothing started\. Waiting, not started: lens second-review/);
      const report = afterCiReport(7, HEAD, result);
      assert.include(report!, "started nothing: lens second-review waits on its runner");
      assert.include(report!, `Tell the owner: ${result.owner!}`);
    }),
  );

  it.effect("an after-CI re-run (lost send, timeout, restart) still tells the owner", () =>
    Effect.gen(function* () {
      const { w } = world({
        rules: RULES,
        changes: [["M", ".github/ci.yml"]],
        told: new Set<string>(),
        pull: {
          posts: [
            lensPost("code", HEAD, "2026-11-20T00:00:00Z"),
            lensPost("state", HEAD, "2026-11-20T00:00:01Z"),
          ],
        },
        start: (child) =>
          child.lens === "second-review"
            ? HELD
            : { type: "started", taskId: "t", childThreadId: null },
      });
      // The wait's action runs, and its text is not delivered; WaitService runs it again.
      const lost = afterCiReport(7, HEAD, yield* runLensStart(w, { pr: 7, head: HEAD }));
      assert.include(lost!, "Tell the owner: Review of #7");
      const delivered = afterCiReport(7, HEAD, yield* runLensStart(w, { pr: 7, head: HEAD }));
      assert.include(delivered!, "Tell the owner: Review of #7");
      assert.include(delivered!, "does not swap it for another model");
    }),
  );

  it.effect("a repeat after a lost answer is never told the owner heard it", () =>
    Effect.gen(function* () {
      const { w } = world({
        rules: RULES,
        changes: [["M", ".github/ci.yml"]],
        told: new Set<string>(),
        start: (child) =>
          child.lens === "second-review"
            ? SIGNED_OUT
            : { type: "started", taskId: `task-${child.lens}`, childThreadId: null },
      });
      yield* runLensStart(w, { pr: 7 }); // its answer is lost (an MCP timeout, a dropped session)
      const repeat = yield* runLensStart(w, { pr: 7 });
      assert.notInclude(repeat.next, "was told");
      assert.include(repeat.next, "if that answer did not reach you, tell the owner now");
      assert.include(repeat.next, repeat.owner!);
      assert.include(repeat.owner!, "#7 at aaaaaaa");
    }),
  );

  it.effect("the owner-line memory keeps the newest, a touched key moved to the newest", () =>
    Effect.gen(function* () {
      const givenBefore = ownerLineMemory(2);
      assert.isFalse(yield* givenBefore("a"));
      assert.isFalse(yield* givenBefore("b"));
      assert.isTrue(yield* givenBefore("a")); // a is the newest now, b the oldest
      assert.isFalse(yield* givenBefore("c")); // b goes, not a
      assert.isTrue(yield* givenBefore("a"));
      assert.isFalse(yield* givenBefore("b"));
    }),
  );

  it.effect("only the second reviewer waits; any other refusal stays a refusal", () =>
    Effect.gen(function* () {
      const { w } = world({
        rules: RULES,
        changes: [["M", ".github/ci.yml"]],
        start: (child) =>
          child.lens === "code"
            ? SIGNED_OUT
            : child.lens === "second-review"
              ? { type: "refused", code: "model_unavailable", message: "gpt-5.5 is not allowed" }
              : { type: "started", taskId: "task-state", childThreadId: null },
      });
      const result = yield* runLensStart(w, { pr: 7 });
      assert.strictEqual(result.state, "started");
      assert.deepStrictEqual(result.waiting, []);
      assert.isUndefined(result.owner);
      assert.lengthOf(result.refused, 2);
      assert.include(result.refused.join(" "), "lens code is not started");
      assert.include(result.refused.join(" "), "gpt-5.5 is not allowed");
      // A call where every lens started tells the after-CI wake nothing.
      assert.isNull(afterCiReport(7, HEAD, { ...result, refused: [], waiting: [] }));
    }),
  );
});

describe("lens_start: ordered tier runners and fallback from .github/review-kit.json", () => {
  const OPUS_HIGH = { driver: "claudeAgent", model: "claude-opus-5-5", effort: "high" };
  const NEON_HIGH = {
    driver: "antigravity",
    model: "gemini-4-neon",
    effort: "high",
    effort_option: "thought_level",
    fallback: OPUS_HIGH,
  };
  const KIT_WITH_NEON = JSON.stringify({
    version: 1,
    runner: { driver: "claudeAgent", model: "claude-opus-5-5", effort: "medium" },
    weight_runners: { critical: [OPUS_HIGH, NEON_HIGH] },
  });

  it("delegateInputOf sends the runner's effortOption id when set", () => {
    const input = delegateInputOf({
      requestId: `lens/owner/repo#7/${HEAD}/state`,
      attempt: 1,
      replaces: [],
      lens: "state",
      key: "state",
      runner: {
        driver: ProviderDriverKind.make("antigravity"),
        model: "gemini-4-neon",
        effort: "high",
        effortOption: "thought_level",
      },
      title: "lens state #7",
      prompt: "p",
      prs: [{ number: 7, head: HEAD, round: 1 }],
    });
    assert.deepStrictEqual(input.target, {
      driverKind: ProviderDriverKind.make("antigravity"),
      model: "gemini-4-neon",
      options: [{ id: "thought_level", value: "high" }],
    });
  });

  it.effect(
    "assigns critical lenses across the ordered list and preserves slot on partial re-runs",
    () =>
      Effect.gen(function* () {
        const { w, started } = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
        });
        const first = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(first.state, "started");
        const byLens = new Map(started.map((c) => [c.lens, c]));
        assert.deepStrictEqual(byLens.get("code")?.runner, {
          driver: ProviderDriverKind.make("claudeAgent"),
          model: "claude-opus-5-5",
          effort: "high",
        });
        assert.deepStrictEqual(byLens.get("state")?.runner, {
          driver: ProviderDriverKind.make("antigravity"),
          model: "gemini-4-neon",
          effort: "high",
          effortOption: "thought_level",
        });
        assert.deepStrictEqual(byLens.get("state")?.fallback, {
          driver: ProviderDriverKind.make("claudeAgent"),
          model: "claude-opus-5-5",
          effort: "high",
        });

        // When `code` (slot 0) already read the head, `state` still gets slot 1 (Neon), not slot 0.
        const partial = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          pull: { posts: [lensPost("code", HEAD, "2026-12-13T00:00:00Z")] },
        });
        const second = yield* runLensStart(partial.w, { pr: 7 });
        assert.strictEqual(second.state, "started");
        assert.deepStrictEqual(second.alreadyRead, ["code"]);
        assert.lengthOf(partial.started, 1);
        assert.strictEqual(partial.started[0]!.lens, "state");
        assert.strictEqual(partial.started[0]!.runner.model, "gemini-4-neon");
        assert.strictEqual(partial.started[0]!.runner.effortOption, "thought_level");
      }),
  );

  it.effect.each([
    [
      "out of usage",
      { type: "refused", code: "usage_pacing_hold", message: "antigravity weekly 100%" },
    ],
    [
      "broken login",
      {
        type: "refused",
        code: "provider_unavailable",
        message: "antigravity is not authenticated",
      },
    ],
  ] as ReadonlyArray<readonly [string, StartAnswer]>)(
    "immediately uses fallback when primary runner fails with %s, never waiting",
    ([, refusal]) =>
      Effect.gen(function* () {
        const asked: LensStartChild[] = [];
        const { w, started, children } = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          start: (child) => {
            asked.push(child);
            if (child.runner.driver === "antigravity") return refusal;
            return {
              type: "started",
              taskId: `task-${child.lens}-${child.runner.model}`,
              childThreadId: null,
            };
          },
        });
        const result = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(result.state, "started");
        assert.deepStrictEqual(result.waiting, []);
        assert.deepStrictEqual(result.refused, []);
        assert.lengthOf(started, 2);
        const stateStarted = started.find((c) => c.lens === "state")!;
        assert.strictEqual(stateStarted.runner.driver, "claudeAgent");
        assert.strictEqual(stateStarted.runner.model, "claude-opus-5-5");
        assert.strictEqual(stateStarted.runner.effort, "high");
        assert.strictEqual(stateStarted.requestId, `lens/owner/repo#7/${HEAD}/state`);
        // Explicit note (never a quiet fallback).
        assert.isTrue(
          result.notes.some(
            (n) => n.includes("lens state") && n.includes("started on fallback runner"),
          ),
          result.notes.join("\n"),
        );
        // Same requestId stored in children -> re-run while running returns running child, never duplicates.
        assert.lengthOf(children, 2);
        const rerun = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(rerun.state, "nothing");
        assert.lengthOf(rerun.running, 2);
        assert.lengthOf(started, 2);
      }),
  );

  it.effect(
    "primary runner dies out of usage half-way: attempt 2 falls back without duplicating comments",
    () =>
      Effect.gen(function* () {
        const stored: StoredChild[] = [
          {
            requestId: `lens/owner/repo#7/${HEAD}/state`,
            key: "state",
            prs: [{ number: 7, head: HEAD }],
            taskId: "task-neon-died",
            childThreadId: "child-neon",
            parentThreadId: "p",
            startedAt: "2026-12-13T00:00:00Z",
          },
        ];
        const { w, started } = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          pull: { posts: [lensPost("code", HEAD, "2026-12-13T00:01:00Z")] },
          children: stored,
          running: () => false,
          start: (child) =>
            child.runner.driver === "antigravity"
              ? { type: "refused", code: "usage_pacing_hold", message: "quota reached" }
              : { type: "started", taskId: "task-opus-fb", childThreadId: null },
        });
        const retry = yield* runLensStart(w, { pr: 7 });
        assert.strictEqual(retry.state, "started");
        assert.lengthOf(started, 1);
        assert.strictEqual(started[0]!.attempt, 2);
        assert.strictEqual(started[0]!.requestId, `lens/owner/repo#7/${HEAD}/state/again-2`);
        assert.strictEqual(started[0]!.runner.model, "claude-opus-5-5");
        assert.isTrue(retry.notes.some((n) => n.includes("started on fallback runner")));

        // Once the fallback child posts its comment, a re-run sees both alreadyRead and starts nothing.
        const afterPost = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          pull: {
            posts: [
              lensPost("code", HEAD, "2026-12-13T00:01:00Z"),
              lensPost("state", HEAD, "2026-12-13T00:05:00Z"),
            ],
          },
        });
        const done = yield* runLensStart(afterPost.w, { pr: 7 });
        assert.strictEqual(done.state, "nothing");
        assert.deepStrictEqual(done.alreadyRead.toSorted(), ["code", "state"]);
        assert.lengthOf(afterPost.started, 0);
      }),
  );

  it.effect(
    "does not fall back on model_unavailable (policy refusal), and refuses when fallback also fails",
    () =>
      Effect.gen(function* () {
        const policyRefused = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          start: (child) =>
            child.runner.driver === "antigravity"
              ? { type: "refused", code: "model_unavailable", message: "model policy refused" }
              : { type: "started", taskId: "task-code", childThreadId: null },
        });
        const r1 = yield* runLensStart(policyRefused.w, { pr: 7 });
        assert.lengthOf(policyRefused.started, 1);
        assert.lengthOf(r1.refused, 1);
        assert.include(r1.refused[0]!, "model policy refused");

        const bothFailed = world({
          changes: [["M", ".github/ci.yml"]],
          files: { ".github/review-kit.json": KIT_WITH_NEON },
          start: (child) =>
            child.lens === "state"
              ? child.runner.driver === "antigravity"
                ? { type: "refused", code: "usage_pacing_hold", message: "neon empty" }
                : { type: "refused", code: "usage_pacing_hold", message: "opus also full" }
              : { type: "started", taskId: "task-code", childThreadId: null },
        });
        const r2 = yield* runLensStart(bothFailed.w, { pr: 7 });
        assert.lengthOf(r2.refused, 1);
        assert.include(r2.refused[0]!, "neon empty");
        assert.include(r2.refused[0]!, "opus also full");
      }),
  );

  it.effect(
    "refuses malformed .github/review-kit.json and keeps old single-runner configs working",
    () =>
      Effect.gen(function* () {
        const broken = world({
          changes: [["M", ".github/ci.yml"]],
          files: {
            ".github/review-kit.json": JSON.stringify({
              version: 1,
              weight_runners: { critical: [] },
            }),
          },
        });
        const rBad = yield* runLensStart(broken.w, { pr: 7 });
        assert.strictEqual(rBad.state, "refused");
        assert.include(rBad.refused[0]!, ".github/review-kit.json");
        assert.lengthOf(broken.started, 0);

        const legacy = world({
          changes: [["M", ".github/ci.yml"]],
          files: {
            ".github/review-kit.json": JSON.stringify({
              version: 1,
              runner: { model: "claude-opus-5-5", effort: "medium" },
              weight_runners: { critical: { model: "claude-opus-5-5", effort: "high" } },
            }),
          },
        });
        const rOld = yield* runLensStart(legacy.w, { pr: 7 });
        assert.strictEqual(rOld.state, "started");
        assert.lengthOf(legacy.started, 2);
        assert.isTrue(
          legacy.started.every(
            (c) =>
              c.runner.driver === "claudeAgent" &&
              c.runner.model === "claude-opus-5-5" &&
              c.runner.effort === "high" &&
              c.fallback === undefined,
          ),
        );
      }),
  );
  it.effect(
    "an old kit's top-level runner (Opus medium) never lowers T3's runner; a lower per-weight kit runner is said",
    () =>
      Effect.gen(function* () {
        // SkyRPG's kit as it was before ordered lists: `runner` at medium for hand-started lenses.
        const oldKit = {
          version: 1,
          queue_config: ".github/pr-queue.json",
          runner: { model: "claude-opus-5-5", effort: "medium" },
          weight_runners: { critical: { model: "claude-opus-5-5", effort: "high" } },
          lens_runners: {},
          audit_runner: { model: "claude-fable-5-2", effort: "high" },
          forbidden_efforts: ["low", "max"],
          lens_rounds: 2,
          minors: "same-round",
        };
        // A normal change (src/x.ts) under the recommended preset (runner Opus high, no weight runners).
        const normal = world({ files: { ".github/review-kit.json": JSON.stringify(oldKit) } });
        const rNormal = yield* runLensStart(normal.w, { pr: 7 });
        assert.strictEqual(rNormal.state, "started");
        assert.lengthOf(normal.started, 1);
        assert.deepStrictEqual(normal.started[0]!.runner, {
          driver: ProviderDriverKind.make("claudeAgent"),
          model: "claude-opus-5-5",
          effort: "high",
        });
        assert.isFalse(
          rNormal.notes.some((n) => n.includes("below T3's")),
          rNormal.notes.join("\n"),
        );

        // A kit that writes a lower runner for the weight on purpose wins, and lens_start says so.
        const lowered = world({
          files: {
            ".github/review-kit.json": JSON.stringify({
              ...oldKit,
              weight_runners: { normal: { model: "claude-opus-5-5", effort: "medium" } },
            }),
          },
        });
        const rLowered = yield* runLensStart(lowered.w, { pr: 7 });
        assert.strictEqual(rLowered.state, "started");
        assert.strictEqual(lowered.started[0]!.runner.effort, "medium");
        assert.isTrue(
          rLowered.notes.some(
            (n) =>
              n.includes("#7: lens code runs on claude-opus-5-5 medium") &&
              n.includes("below T3's claude-opus-5-5 high"),
          ),
          rLowered.notes.join("\n"),
        );
      }),
  );
});
