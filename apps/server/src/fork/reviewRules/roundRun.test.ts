import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { assert, describe, it } from "@effect/vitest";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";

import type { WaitDeliveryResult } from "../../waits/WaitDelivery.ts";
import type { WaitMessage } from "../../waits/WaitService.ts";
import { LensReadError } from "./lensStartRun.ts";
import {
  makeRoundRunner,
  ROUND_SEND_TRIES,
  type RoundArmAnswer,
  type RoundArmRequest,
  type RoundPullWorld,
  type RoundRunnerWorld,
} from "./roundRun.ts";
import type { RoundSendRecord, RoundSendStore } from "./roundSends.ts";
import { reasonHash, type RoundStep } from "./roundStep.ts";

const HEAD = "c".repeat(40);
const NEW_HEAD = "d".repeat(40);
const PARENT = ThreadId.make("thread-orchestrator");
const WRITER = ThreadId.make("thread-writer");
const LENS = ThreadId.make("thread-lens");
const PROJECT = "project-a";

const fixOf = (pr: number, head = HEAD, finding = "x"): RoundStep => ({
  kind: "fix",
  pr,
  head,
  round: 1,
  cap: 2,
  key: `review-round-fix:${pr}:${head}`,
  message: `Review round 1 of 2 on #${pr} (head ${head.slice(0, 12)}): every lens read this head and found one blocker or major.\n- lens code, major: ${finding}`,
  findings: [["code", "major", finding]],
});
const FIX = fixOf(7);
const FIX_ID = `review-round-fix:7:${HEAD}`;
/** FIX's record: one per head and finding set. */
const FIX_KEY = `${FIX_ID}:${reasonHash(JSON.stringify(FIX.kind === "fix" ? FIX.findings : []))}`;

/** A store in memory, as the file keeps it (roundSends.ts): replaced by key, the newest last. */
const memoryStore = (start: ReadonlyArray<RoundSendRecord> = []) => {
  const records: Array<RoundSendRecord> = [...start];
  const store: RoundSendStore = {
    list: Effect.sync(() => [...records]),
    put: (record) =>
      Effect.sync(() => {
        const at = records.findIndex((r) => r.key === record.key);
        if (at >= 0) records.splice(at, 1);
        records.push(record);
      }),
  };
  return { records, store };
};

interface Scene {
  /** Each thread's answers in turn, then `delivered`. */
  answers: Map<string, Array<WaitDeliveryResult>>;
  /** The pull request heads GitHub gives now, by number. */
  heads: Map<number, string>;
  messages: Array<WaitMessage>;
  pauses: number;
  /** The head reads from GitHub. */
  headReads: number;
  /** When set, every pause signals `paused` and waits for `release`. */
  gate: { paused: Deferred.Deferred<void>; release: Deferred.Deferred<void> } | null;
}

const sceneOf = (start: ReadonlyArray<RoundSendRecord> = []) => {
  const { records, store } = memoryStore(start);
  const scene: Scene = {
    answers: new Map(),
    heads: new Map([
      [7, HEAD],
      [8, HEAD],
    ]),
    messages: [],
    pauses: 0,
    headReads: 0,
    gate: null,
  };
  const world: RoundRunnerWorld = {
    store,
    deliver: (message) =>
      Effect.sync(() => {
        scene.messages.push(message);
        return scene.answers.get(message.threadId)?.shift() ?? { type: "delivered" };
      }),
    pause: Effect.gen(function* () {
      scene.pauses++;
      const gate = scene.gate;
      if (gate === null) return;
      yield* Deferred.succeed(gate.paused, undefined);
      yield* Deferred.await(gate.release);
    }),
    headOf: (record) =>
      Effect.sync(() => {
        scene.headReads++;
        return scene.heads.get(record.pr) ?? null;
      }),
    // Every retry reads the head here; the read-count test sets the server's one read a minute.
    headEvery: 1,
  };
  return { scene, records, world };
};

const pullOf = (
  step: RoundStep | null,
  writers: ReadonlyArray<ThreadId> | null = [WRITER],
): RoundPullWorld => ({ step: Effect.succeed(step), writers: Effect.succeed(writers) });

const reportOf = (pr: number, pull: RoundPullWorld) => ({
  projectId: PROJECT,
  pr,
  reporter: LENS,
  parent: PARENT,
  pull,
});

describe("review rounds after a lens report (part 2)", () => {
  it.effect("fix: the one writer gets the step's message, its ids from the step key", () =>
    Effect.gen(function* () {
      const { scene, records, world } = sceneOf();
      const runner = makeRoundRunner(world);
      const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      assert.deepStrictEqual(scene.messages, [
        {
          threadId: WRITER,
          messageId: `${FIX_ID}:${WRITER}`,
          commandId: `${FIX_ID}:${WRITER}:send`,
          text: FIX.kind === "fix" ? FIX.message : "",
        },
      ]);
      assert.deepStrictEqual(outcome.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
      assert.deepStrictEqual(
        records.map((r) => [r.role, r.to, r.state]),
        [["writer", WRITER, "sent"]],
      );
    }),
  );

  it.effect("the same step twice sends once: the second finds its record sent", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      const again = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      assert.strictEqual(scene.messages.length, 1);
      assert.deepStrictEqual(again.sent, []);
    }),
  );

  it.effect("fix with no writer, several, or none readable: the parent gets it to relay", () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<[ReadonlyArray<ThreadId> | null, string]> = [
        [[], "no open thread you started links this pull request"],
        [
          [WRITER, ThreadId.make("thread-other")],
          "2 open threads you started link this pull request",
        ],
        [null, "cannot be read now"],
      ];
      for (const [writers, why] of cases) {
        const { scene, world } = sceneOf();
        const runner = makeRoundRunner(world);
        const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX, writers)));
        assert.strictEqual(scene.messages.length, 1);
        assert.strictEqual(scene.messages[0]?.threadId, PARENT);
        assert.include(scene.messages[0]?.text, why);
        assert.include(scene.messages[0]?.text, "- lens code, major: x");
        assert.strictEqual(scene.messages[0]?.messageId, `${FIX_ID}:${PARENT}`);
        assert.deepStrictEqual(outcome.sent, [{ to: PARENT, role: "parent", result: "delivered" }]);
      }
    }),
  );

  it.effect("several writers, one of them the writer an earlier step reached: that one", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      const next = fixOf(7, NEW_HEAD);
      scene.heads.set(7, NEW_HEAD);
      yield* runner.afterReport(reportOf(7, pullOf(next, [ThreadId.make("thread-other"), WRITER])));
      assert.deepStrictEqual(
        scene.messages.map((message) => message.threadId),
        [WRITER, WRITER],
      );
    }),
  );

  it.effect(
    "relayed to the parent first: a later report that finds the writer sends nothing more",
    () =>
      Effect.gen(function* () {
        const { scene, world } = sceneOf();
        const runner = makeRoundRunner(world);
        yield* runner.afterReport(reportOf(7, pullOf(FIX, null)));
        const later = yield* runner.afterReport(reportOf(7, pullOf(FIX, [WRITER])));
        assert.deepStrictEqual(
          scene.messages.map((message) => message.threadId),
          [PARENT],
        );
        assert.deepStrictEqual(later.sent, []);
      }),
  );

  it.effect("fix whose writer is gone, stopped or refuses: then the parent relays it", () =>
    Effect.gen(function* () {
      const answers: ReadonlyArray<[WaitDeliveryResult, string]> = [
        [{ type: "gone", parentThreadId: null }, "the writer's thread is gone"],
        [{ type: "stopped", parentThreadId: null }, "the writer's thread was stopped"],
        [{ type: "rejected", detail: "no" }, "the send to the writer was refused (no)"],
      ];
      for (const [answer, why] of answers) {
        const { scene, records, world } = sceneOf();
        scene.answers.set(WRITER, [answer]);
        const runner = makeRoundRunner(world);
        const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
        assert.deepStrictEqual(
          scene.messages.map((message) => message.threadId),
          [WRITER, PARENT],
        );
        assert.include(scene.messages[1]?.text, why);
        assert.deepStrictEqual(
          outcome.sent.map((send) => [send.role, send.result]),
          [
            ["writer", answer.type],
            ["parent", "delivered"],
          ],
        );
        assert.deepStrictEqual(
          records.map((r) => [r.role, r.state]),
          [["parent", "sent"]],
        );
      }
    }),
  );

  it.effect("a receiver waiting for a slot is tried again after a pause, the same ids", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      scene.answers.set(WRITER, [
        { type: "waitsForSlot", detail: "full" },
        { type: "retry", detail: "busy" },
      ]);
      const runner = makeRoundRunner(world);
      const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      assert.strictEqual(scene.pauses, 2);
      assert.strictEqual(scene.messages.length, 3);
      assert.strictEqual(new Set(scene.messages.map((message) => message.commandId)).size, 1);
      assert.deepStrictEqual(outcome.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
    }),
  );

  it.effect(
    "a send waiting for a slot reads the head once a minute, and tries the slot every pause",
    () =>
      Effect.gen(function* () {
        const { scene, world } = sceneOf();
        scene.answers.set(
          WRITER,
          Array.from({ length: 30 }, (): WaitDeliveryResult => ({
            type: "waitsForSlot",
            detail: "full",
          })),
        );
        // The server's pace: 5 s pauses, one head read a minute.
        const runner = makeRoundRunner({ ...world, headEvery: 12 });
        const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
        assert.deepStrictEqual(outcome.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
        assert.strictEqual(scene.messages.length, 31);
        assert.strictEqual(scene.pauses, 30);
        // The step read the head before try 1; tries 13 and 25 read it again, the other 28 do not.
        assert.strictEqual(scene.headReads, 2);
      }),
  );

  it.effect("a writer whose slot never frees: after its tries, the parent relays it", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      scene.answers.set(
        WRITER,
        Array.from({ length: ROUND_SEND_TRIES }, (): WaitDeliveryResult => ({
          type: "waitsForSlot",
          detail: "full",
        })),
      );
      const runner = makeRoundRunner(world);
      const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      assert.strictEqual(scene.messages.length, ROUND_SEND_TRIES + 1);
      assert.deepStrictEqual(outcome.sent, [
        { to: WRITER, role: "writer", result: "waitsForSlot" },
        { to: PARENT, role: "parent", result: "delivered" },
      ]);
      assert.include(scene.messages.at(-1)?.text, "got no free slot");
    }),
  );

  it.effect(
    "a writer that gives up after a push: the relay reads the head first and is dropped",
    () =>
      Effect.gen(function* () {
        const { scene, records, world } = sceneOf();
        scene.answers.set(WRITER, [{ type: "gone", parentThreadId: null }]);
        const runner = makeRoundRunner({
          ...world,
          deliver: (message) =>
            world
              .deliver(message)
              .pipe(Effect.tap(() => Effect.sync(() => scene.heads.set(7, NEW_HEAD)))),
        });
        const outcome = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
        assert.deepStrictEqual(outcome.sent, [
          { to: WRITER, role: "writer", result: "gone" },
          { to: PARENT, role: "parent", result: "moved" },
        ]);
        assert.strictEqual(scene.messages.length, 1);
        assert.deepStrictEqual(
          records.map((r) => [r.role, r.state]),
          [["parent", "dropped"]],
        );
      }),
  );

  it.effect(
    "a parent that never gets a slot: the record fails, and a later report tries again",
    () =>
      Effect.gen(function* () {
        const { scene, records, world } = sceneOf();
        const full = () =>
          Array.from({ length: ROUND_SEND_TRIES }, (): WaitDeliveryResult => ({
            type: "waitsForSlot",
            detail: "full",
          }));
        scene.answers.set(PARENT, full());
        const runner = makeRoundRunner(world);
        const step: RoundStep = { kind: "arm", pr: 7, head: HEAD, round: 2, ci: "green" };
        yield* runner.afterReport(reportOf(7, pullOf(step)));
        assert.deepStrictEqual(
          records.map((r) => r.state),
          ["failed"],
        );
        const again = yield* runner.afterReport(reportOf(7, pullOf(step)));
        assert.deepStrictEqual(again.sent, [{ to: PARENT, role: "parent", result: "delivered" }]);
        assert.deepStrictEqual(
          records.map((r) => r.state),
          ["sent"],
        );
      }),
  );

  it.effect("owner: the parent is woken with the reason, keyed by the step", () =>
    Effect.gen(function* () {
      const key = `review-round-owner:7:${HEAD}:last:0123abcd`;
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      yield* runner.afterReport(
        reportOf(
          7,
          pullOf({
            kind: "owner",
            pr: 7,
            head: HEAD,
            key,
            reason: "review round 2 of 2 is not safe, and no round is left: lens code, major: x",
          }),
        ),
      );
      assert.deepStrictEqual(
        scene.messages.map((message) => [message.threadId, message.messageId]),
        [[PARENT, `${key}:${PARENT}`]],
      );
      assert.include(scene.messages[0]?.text, "Review rounds on #7 (head cccccccccccc) need you");
      assert.include(scene.messages[0]?.text, "no round is left");
    }),
  );

  it.effect(
    "arm: T3 runs lens_arm for the parent, who hears only when it did not arm; without it, the parent calls it",
    () =>
      Effect.gen(function* () {
        const ARM_ID = `review-round-arm:7:${HEAD}:${PARENT}`;
        const cases: ReadonlyArray<{
          ci: "green" | "unknown";
          answer: RoundArmAnswer | "none" | "dies";
          told: ReadonlyArray<string> | null;
          state: RoundSendRecord["state"];
        }> = [
          {
            ci: "green",
            answer: "none",
            told: ["CI is green", `Call lens_arm for #7 with head ${HEAD}`],
            state: "sent",
          },
          {
            ci: "unknown",
            answer: "none",
            told: ["T3 does not know CI", "Call lens_arm"],
            state: "sent",
          },
          {
            ci: "green",
            answer: { armed: true, why: "armed: auto-merge is on" },
            told: null,
            state: "armed",
          },
          {
            ci: "green",
            answer: {
              armed: false,
              why: "lens_arm answered refused (lens_wait): a lens has not read it.",
            },
            told: [
              `T3 did not arm #7 at head ${HEAD} for you: lens_arm answered refused (lens_wait)`,
              "Decide the next step.",
            ],
            state: "sent",
          },
          {
            ci: "unknown",
            answer: "dies",
            told: ["for you: lens_arm stopped:", "Decide"],
            state: "sent",
          },
        ];
        for (const { ci, answer, told, state } of cases) {
          const { scene, records, world } = sceneOf();
          const asked: Array<RoundArmRequest> = [];
          const runner = makeRoundRunner(
            answer === "none"
              ? world
              : {
                  ...world,
                  arm: (request) =>
                    Effect.sync(() => asked.push(request)).pipe(
                      Effect.andThen(
                        answer === "dies" ? Effect.die("boom") : Effect.succeed(answer),
                      ),
                    ),
                },
          );
          const step: RoundStep = { kind: "arm", pr: 7, head: HEAD, round: 2, ci };
          yield* runner.afterReport(reportOf(7, pullOf(step)));
          // A second report of the same head runs and sends nothing more.
          const again = yield* runner.afterReport(reportOf(7, pullOf(step)));
          assert.deepStrictEqual(again.sent, []);
          assert.deepStrictEqual(
            asked,
            answer === "none" ? [] : [{ projectId: PROJECT, pr: 7, head: HEAD, parent: PARENT }],
          );
          assert.deepStrictEqual(
            scene.messages.map((message) => [message.threadId, message.messageId]),
            told === null ? [] : [[PARENT, ARM_ID]],
          );
          for (const words of told ?? []) assert.include(scene.messages[0]?.text, words);
          if (answer !== "none") assert.notInclude(scene.messages[0]?.text ?? "", "Call lens_arm");
          assert.deepStrictEqual(
            records.map((r) => r.state),
            [state],
          );
        }
      }),
  );

  it.effect("a red head with clean lenses: the orchestrator is told, once per head", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      const red: RoundStep = { kind: "ci", pr: 7, head: HEAD, round: 2, ci: "red" };
      yield* runner.afterReport(reportOf(7, pullOf(red)));
      yield* runner.afterReport(reportOf(7, pullOf(red)));
      assert.deepStrictEqual(
        scene.messages.map((message) => [message.threadId, message.messageId]),
        [[PARENT, `review-round-ci-red:7:${HEAD}:${PARENT}`]],
      );
      assert.include(scene.messages[0]?.text, "CI is red");
    }),
  );

  it.effect("wait, pending or unread ci, refused and nothing to judge send nothing", () =>
    Effect.gen(function* () {
      const steps: ReadonlyArray<RoundStep | null> = [
        { kind: "wait", pr: 7, head: HEAD, round: 1, lenses: ["code"] },
        { kind: "ci", pr: 7, head: HEAD, round: 1, ci: "pending" },
        { kind: "ci", pr: 7, head: HEAD, round: 1, ci: null },
        { kind: "refused", pr: 7, code: "draft", reason: "a draft" },
        null,
      ];
      for (const step of steps) {
        const { scene, records, world } = sceneOf();
        const runner = makeRoundRunner(world);
        const outcome = yield* runner.afterReport(reportOf(7, pullOf(step)));
        assert.deepStrictEqual(scene.messages, []);
        assert.deepStrictEqual(records, []);
        assert.deepStrictEqual(outcome, { step, sent: [] });
      }
    }),
  );

  it.effect("a step that cannot be read fails and records nothing", () =>
    Effect.gen(function* () {
      const { scene, records, world } = sceneOf();
      const runner = makeRoundRunner(world);
      const failed = yield* runner
        .afterReport(
          reportOf(7, {
            step: Effect.fail(new LensReadError({ message: "gh timed out" })),
            writers: Effect.succeed([WRITER]),
          }),
        )
        .pipe(Effect.flip);
      assert.strictEqual(failed.message, "gh timed out");
      assert.deepStrictEqual(scene.messages, []);
      assert.deepStrictEqual(records, []);
    }),
  );
});

describe("review rounds: one pull request's retries hold nothing else", () => {
  /** PR 7's writer waits for a slot; its loop is held in its first pause. */
  const heldLoop = Effect.gen(function* () {
    const { scene, records, world } = sceneOf();
    scene.answers.set(WRITER, [{ type: "waitsForSlot", detail: "full" }]);
    scene.gate = { paused: yield* Deferred.make<void>(), release: yield* Deferred.make<void>() };
    const runner = makeRoundRunner(world);
    const loop = yield* runner.afterReport(reportOf(7, pullOf(FIX))).pipe(Effect.forkChild);
    yield* Deferred.await(scene.gate.paused);
    return { scene, records, runner, loop, gate: scene.gate };
  });

  it.effect(
    "PR 7 in its retry loop does not delay PR 8; a head change mid-retry sends nothing",
    () =>
      Effect.gen(function* () {
        const { scene, runner, loop, gate, records } = yield* heldLoop;
        // PR 8's step runs to its end while PR 7's loop is held.
        const other = yield* runner.afterReport(reportOf(8, pullOf(fixOf(8))));
        assert.deepStrictEqual(other.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
        // PR 7 moves on before its retry: the retry reads the head and sends nothing for the old one.
        scene.heads.set(7, NEW_HEAD);
        yield* Deferred.succeed(gate.release, undefined);
        const held = yield* Fiber.join(loop);
        assert.deepStrictEqual(held.sent, [{ to: WRITER, role: "writer", result: "moved" }]);
        assert.deepStrictEqual(
          scene.messages.map((message) => message.messageId),
          [`${FIX_ID}:${WRITER}`, `review-round-fix:8:${HEAD}:${WRITER}`],
        );
        assert.deepStrictEqual(
          records.map((r) => [r.pr, r.state]),
          [
            [8, "sent"],
            [7, "dropped"],
          ],
        );
      }),
  );

  it.effect(
    "a step queued behind PR 7's retry loop runs now: the same step sends nothing, a new head's does",
    () =>
      Effect.gen(function* () {
        const { scene, runner, loop, gate } = yield* heldLoop;
        // The same step again: the running loop has it.
        const same = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
        assert.deepStrictEqual(same.sent, []);
        // A push and a new round: its fix goes out now, not after the old loop's 30 minutes.
        scene.heads.set(7, NEW_HEAD);
        const next = yield* runner.afterReport(reportOf(7, pullOf(fixOf(7, NEW_HEAD, "y"))));
        assert.deepStrictEqual(next.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
        yield* Deferred.succeed(gate.release, undefined);
        const held = yield* Fiber.join(loop);
        assert.deepStrictEqual(held.sent, [{ to: WRITER, role: "writer", result: "moved" }]);
        assert.deepStrictEqual(
          scene.messages.map((message) => message.messageId),
          [`${FIX_ID}:${WRITER}`, `review-round-fix:7:${NEW_HEAD}:${WRITER}`],
        );
      }),
  );

  it.effect("two reports racing on one head send the fix once", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      // Each read yields, so the two reports interleave.
      const pull: RoundPullWorld = {
        step: Effect.yieldNow.pipe(Effect.as(FIX)),
        writers: Effect.yieldNow.pipe(Effect.as([WRITER])),
      };
      const [a, b] = yield* Effect.all(
        [runner.afterReport(reportOf(7, pull)), runner.afterReport(reportOf(7, pull))],
        { concurrency: "unbounded" },
      );
      assert.strictEqual(scene.messages.length, 1);
      assert.deepStrictEqual(
        [...a.sent, ...b.sent],
        [{ to: WRITER, role: "writer", result: "delivered" }],
      );
    }),
  );
});

describe("review rounds: sends left half-way by a restart", () => {
  const pending = (over: Partial<RoundSendRecord> = {}): RoundSendRecord => ({
    key: FIX_KEY,
    idKey: FIX_ID,
    projectId: PROJECT,
    pr: 7,
    head: HEAD,
    reporter: LENS,
    parent: PARENT,
    role: "writer",
    to: WRITER,
    text: "the fix",
    fix: { round: 1, cap: 2, message: "the fix" },
    state: "pending",
    ...over,
  });

  it.effect(
    "at one head read a minute, a resumed send and a relay still read the head before their first try",
    () =>
      Effect.gen(function* () {
        const { scene, world } = sceneOf([pending()]);
        scene.answers.set(WRITER, [{ type: "gone", parentThreadId: null }]);
        const runner = makeRoundRunner({ ...world, headEvery: 12 });
        yield* runner.resume;
        assert.deepStrictEqual(
          scene.messages.map((message) => message.threadId),
          [WRITER, PARENT],
        );
        assert.strictEqual(scene.headReads, 2);
      }),
  );

  it.effect(
    "a pending send is sent on start, with no further report; one sent or dropped is not",
    () =>
      Effect.gen(function* () {
        const { scene, records, world } = sceneOf([
          pending(),
          pending({ key: "sent-one", idKey: "sent-one", state: "sent" }),
          pending({ key: "dropped-one", idKey: "dropped-one", state: "dropped" }),
        ]);
        const runner = makeRoundRunner(world);
        yield* runner.resume;
        assert.deepStrictEqual(
          scene.messages.map((message) => message.messageId),
          [`${FIX_ID}:${WRITER}`],
        );
        assert.deepStrictEqual(
          records.map((r) => [r.key, r.state]),
          [
            ["sent-one", "sent"],
            ["dropped-one", "dropped"],
            [FIX_KEY, "sent"],
          ],
        );
      }),
  );

  it.effect("a pending send whose head moved during the restart is dropped, nothing sent", () =>
    Effect.gen(function* () {
      const { scene, records, world } = sceneOf([pending()]);
      scene.heads.set(7, NEW_HEAD);
      const runner = makeRoundRunner(world);
      yield* runner.resume;
      assert.deepStrictEqual(scene.messages, []);
      assert.deepStrictEqual(
        records.map((r) => r.state),
        ["dropped"],
      );
    }),
  );

  it.effect(
    "a relay left pending keeps its receiver: the parent gets it, the writer never too",
    () =>
      Effect.gen(function* () {
        const { scene, world } = sceneOf([pending({ role: "parent", to: PARENT, text: "relay" })]);
        const runner = makeRoundRunner(world);
        yield* runner.resume;
        // A report after the restart finds the writer, and the same head and finding set: nothing more.
        const later = yield* runner.afterReport(reportOf(7, pullOf(FIX)));
        assert.deepStrictEqual(later.sent, []);
        assert.deepStrictEqual(
          scene.messages.map((message) => message.threadId),
          [PARENT],
        );
      }),
  );

  it.effect("empty state: nothing to resume, and the first report sends", () =>
    Effect.gen(function* () {
      const { scene, world } = sceneOf();
      const runner = makeRoundRunner(world);
      yield* runner.resume;
      assert.deepStrictEqual(scene.messages, []);
      yield* runner.afterReport(reportOf(7, pullOf(FIX)));
      assert.strictEqual(scene.messages.length, 1);
    }),
  );
});
