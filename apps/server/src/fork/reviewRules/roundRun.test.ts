import { ThreadId } from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import type { WaitDeliveryResult } from "../../waits/WaitDelivery.ts";
import type { WaitMessage } from "../../waits/WaitService.ts";
import { ROUND_SEND_TRIES, runRoundAfterReport, type RoundRunWorld } from "./roundRun.ts";
import type { RoundStep } from "./roundStep.ts";

const HEAD = "c".repeat(40);
const PARENT = ThreadId.make("thread-orchestrator");
const WRITER = ThreadId.make("thread-writer");

const FIX: RoundStep = {
  kind: "fix",
  pr: 7,
  head: HEAD,
  round: 1,
  cap: 2,
  key: `review-round-fix:7:${HEAD}`,
  message:
    "Review round 1 of 2 on #7 (head cccccccccccc): every lens read this head and found one blocker or major.\n- lens code, major: x",
  findings: [["code", "major", "x"]],
};

/** A world whose delivery answers from `answers` in turn (then `delivered`), recording every message. */
const worldOf = (
  step: RoundStep | null,
  writers: ReadonlyArray<ThreadId> | null = [WRITER],
  answers: Array<WaitDeliveryResult> = [],
) => {
  const messages: Array<WaitMessage> = [];
  const pauses = { count: 0 };
  const world: RoundRunWorld = {
    step: Effect.succeed(step),
    parent: PARENT,
    writers: Effect.succeed(writers),
    deliver: (message) =>
      Effect.sync(() => {
        messages.push(message);
        return answers.shift() ?? { type: "delivered" };
      }),
    pause: Effect.sync(() => {
      pauses.count++;
    }),
  };
  return { world, messages, pauses };
};

describe("review rounds after a lens report (part 2)", () => {
  it.effect("fix: the one writer gets the step's message, its ids from the step key", () =>
    Effect.gen(function* () {
      const { world, messages } = worldOf(FIX);
      const outcome = yield* runRoundAfterReport(world);
      assert.deepStrictEqual(messages, [
        {
          threadId: WRITER,
          messageId: `review-round-fix:7:${HEAD}:${WRITER}`,
          commandId: `review-round-fix:7:${HEAD}:${WRITER}:send`,
          text: FIX.kind === "fix" ? FIX.message : "",
        },
      ]);
      assert.deepStrictEqual(outcome.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
    }),
  );

  it.effect("the same step twice sends the same ids, so the delivery finds the first", () =>
    Effect.gen(function* () {
      const first = worldOf(FIX);
      const second = worldOf(FIX);
      yield* runRoundAfterReport(first.world);
      yield* runRoundAfterReport(second.world);
      assert.deepStrictEqual(first.messages, second.messages);
    }),
  );

  it.effect("fix with no writer, several, or none readable: the parent gets it to relay", () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<[ReadonlyArray<ThreadId> | null, string]> = [
        [[], "no open thread other than yours links this pull request"],
        [[WRITER, ThreadId.make("thread-other")], "2 open threads link this pull request"],
        [null, "cannot be read now"],
      ];
      for (const [writers, why] of cases) {
        const { world, messages } = worldOf(FIX, writers);
        const outcome = yield* runRoundAfterReport(world);
        assert.strictEqual(messages.length, 1);
        assert.strictEqual(messages[0]?.threadId, PARENT);
        assert.include(messages[0]?.text, why);
        assert.include(messages[0]?.text, "- lens code, major: x");
        assert.strictEqual(messages[0]?.messageId, `review-round-fix:7:${HEAD}:${PARENT}`);
        assert.deepStrictEqual(outcome.sent, [{ to: PARENT, role: "parent", result: "delivered" }]);
      }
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
        const { world, messages } = worldOf(FIX, [WRITER], [answer]);
        const outcome = yield* runRoundAfterReport(world);
        assert.deepStrictEqual(
          messages.map((message) => message.threadId),
          [WRITER, PARENT],
        );
        assert.include(messages[1]?.text, why);
        assert.deepStrictEqual(
          outcome.sent.map((send) => [send.role, send.result]),
          [
            ["writer", answer.type],
            ["parent", "delivered"],
          ],
        );
      }
    }),
  );

  it.effect("a receiver waiting for a slot is tried again after a pause, the same ids", () =>
    Effect.gen(function* () {
      const { world, messages, pauses } = worldOf(
        FIX,
        [WRITER],
        [
          { type: "waitsForSlot", detail: "full" },
          { type: "retry", detail: "busy" },
        ],
      );
      const outcome = yield* runRoundAfterReport(world);
      assert.strictEqual(pauses.count, 2);
      assert.strictEqual(messages.length, 3);
      assert.strictEqual(new Set(messages.map((message) => message.commandId)).size, 1);
      assert.deepStrictEqual(outcome.sent, [{ to: WRITER, role: "writer", result: "delivered" }]);
    }),
  );

  it.effect("a slot that never frees stops after its tries; the parent is not told", () =>
    Effect.gen(function* () {
      const full = Array.from({ length: ROUND_SEND_TRIES }, (): WaitDeliveryResult => ({
        type: "waitsForSlot",
        detail: "full",
      }));
      const { world, messages } = worldOf(FIX, [WRITER], full);
      const outcome = yield* runRoundAfterReport(world);
      assert.strictEqual(messages.length, ROUND_SEND_TRIES);
      assert.deepStrictEqual(outcome.sent, [
        { to: WRITER, role: "writer", result: "waitsForSlot" },
      ]);
    }),
  );

  it.effect("owner: the parent is woken with the reason, keyed by the step", () =>
    Effect.gen(function* () {
      const key = `review-round-owner:7:${HEAD}:last:0123abcd`;
      const { world, messages } = worldOf({
        kind: "owner",
        pr: 7,
        head: HEAD,
        key,
        reason: "review round 2 of 2 is not safe, and no round is left: lens code, major: x",
      });
      yield* runRoundAfterReport(world);
      assert.deepStrictEqual(
        messages.map((message) => [message.threadId, message.messageId]),
        [[PARENT, `${key}:${PARENT}`]],
      );
      assert.include(messages[0]?.text, "Review rounds on #7 (head cccccccccccc) need you");
      assert.include(messages[0]?.text, "no round is left");
    }),
  );

  it.effect("arm: the parent is told to call lens_arm for this head, once per head", () =>
    Effect.gen(function* () {
      const { world, messages } = worldOf({ kind: "arm", pr: 7, head: HEAD, round: 2 });
      yield* runRoundAfterReport(world);
      assert.deepStrictEqual(
        messages.map((message) => [message.threadId, message.messageId]),
        [[PARENT, `review-round-arm:7:${HEAD}:${PARENT}`]],
      );
      assert.include(messages[0]?.text, `Call lens_arm for #7 with head ${HEAD}`);
    }),
  );

  it.effect("wait, ci, refused and nothing to judge send nothing", () =>
    Effect.gen(function* () {
      const steps: ReadonlyArray<RoundStep | null> = [
        { kind: "wait", pr: 7, head: HEAD, round: 1, lenses: ["code"] },
        { kind: "ci", pr: 7, head: HEAD, round: 1, ci: "pending" },
        { kind: "refused", pr: 7, code: "draft", reason: "a draft" },
        null,
      ];
      for (const step of steps) {
        const { world, messages } = worldOf(step);
        const outcome = yield* runRoundAfterReport(world);
        assert.deepStrictEqual(messages, []);
        assert.deepStrictEqual(outcome, { step, sent: [] });
      }
    }),
  );
});
