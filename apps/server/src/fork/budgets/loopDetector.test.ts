/**
 * Fork: the loop detector's state cases: re-runs, heads not judged yet, a green head or a go-on
 * starting the count again, unknown failures, a head pushed again at its last push, and one key
 * per head so a verdict read again tells the parent once.
 */
import { assert, describe, it } from "@effect/vitest";

import { detectLoop, type LoopVerdict, type PushedHead } from "./loopDetector.ts";

const red = (head: string, ...failures: string[]): PushedHead => ({
  head,
  result: "red",
  failures,
});
const green = (head: string): PushedHead => ({ head, result: "green" });
const pending = (head: string): PushedHead => ({ head, result: "pending" });
const rerun = (pushed: PushedHead): PushedHead => ({ ...pushed, rerun: true });

function stopped(verdict: LoopVerdict) {
  assert.strictEqual(verdict.kind, "stop");
  if (verdict.kind !== "stop") throw new Error("not a stop");
  return verdict;
}

const A = "aaaaaaa1111";
const B = "bbbbbbb2222";
const C = "ccccccc3333";
const D = "ddddddd4444";
const E = "eeeeeee5555";

describe("detectLoop", () => {
  it("goes on with no judged head", () => {
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: [] }), { kind: "continue" });
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: [pending(A)] }), { kind: "continue" });
  });

  it("stops when one failure is red on three pushes in a row", () => {
    const heads = [red(A, "test:a.test.ts"), red(B, "test:a.test.ts", "check:lint")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
    const verdict = stopped(
      detectLoop({ task: "t1", heads: [...heads, red(C, "check:lint", "test:a.test.ts")] }),
    );
    assert.strictEqual(verdict.reason, "sameFailure");
    assert.strictEqual(verdict.head, C);
    assert.deepStrictEqual(verdict.heads, [A, B, C]);
    assert.deepStrictEqual(verdict.failures, ["test:a.test.ts"]);
    assert.strictEqual(
      verdict.why,
      "test:a.test.ts is red on 3 pushes in a row (aaaaaaa, bbbbbbb, ccccccc).",
    );
    assert.strictEqual(
      verdict.toContinue,
      `Fix the cause by hand or change the approach, then let the task go on past ${C}.`,
    );
    assert.strictEqual(verdict.key, `loop-stop:t1:${C}`);
  });

  it("names every failure that is red on all of them", () => {
    const verdict = stopped(
      detectLoop({
        task: "t1",
        heads: [red(A, "x", "y"), red(B, "y", "x"), red(C, "y", "x", "z")],
      }),
    );
    assert.deepStrictEqual(verdict.failures, ["x", "y"]);
    assert.strictEqual(
      verdict.why,
      "x, y are red on 3 pushes in a row (aaaaaaa, bbbbbbb, ccccccc).",
    );
  });

  it("does not stop when a head in between cleared the failure", () => {
    const heads = [red(A, "x"), red(B, "y"), red(C, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
  });

  it("counts a re-run of one head as one push, with its newest result", () => {
    const heads = [red(A, "x"), red(B, "x"), red(B, "x"), red(B, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
    // A re-run that went green clears the head; compared without case.
    const rerunGreen = [red(A, "x"), red(B, "x"), green(B.toUpperCase()), red(C, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: rerunGreen }), { kind: "continue" });
    // A re-run still running keeps the result it had.
    const rerunPending = [red(A, "x"), red(B, "x"), pending(B), red(C, "x")];
    assert.strictEqual(stopped(detectLoop({ task: "t1", heads: rerunPending })).head, C);
  });

  it("leaves out a head not judged yet, and keeps a stop while the next push runs", () => {
    const heads = [red(A, "x"), pending(B), red(C, "x"), red(D, "x")];
    assert.deepStrictEqual(stopped(detectLoop({ task: "t1", heads })).heads, [A, C, D]);
    const later = stopped(detectLoop({ task: "t1", heads: [...heads, pending(E)] }));
    assert.strictEqual(later.key, `loop-stop:t1:${D}`);
  });

  it("starts again after a green head", () => {
    const heads = [red(A, "x"), red(B, "x"), green(C), red(D, "x"), red(E, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
  });

  it("starts again after the head the parent let past, and ignores a head never pushed", () => {
    const heads = [red(A, "x"), red(B, "x"), red(C, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads, continuedAfter: C.toUpperCase() }), {
      kind: "continue",
    });
    assert.deepStrictEqual(
      detectLoop({ task: "t1", heads: [...heads, red(D, "x")], continuedAfter: C }),
      { kind: "continue" },
    );
    assert.strictEqual(
      stopped(detectLoop({ task: "t1", heads, continuedAfter: "fffffff" })).reason,
      "sameFailure",
    );
  });

  it("never makes a same-failure stop from heads whose failures are not known", () => {
    const heads = [red(A, "x"), red(B), red(C, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
    // ...and such a head does not break the run either.
    const verdict = stopped(detectLoop({ task: "t1", heads: [...heads, red(D, "x")] }));
    assert.strictEqual(verdict.reason, "sameFailure");
    assert.deepStrictEqual(verdict.heads, [A, C, D]);
  });

  it("stops when three pushes after the fewest failures bring no fewer", () => {
    // Fixing one failure breaks the other, round and round.
    const heads = [red(A, "x", "y", "z"), red(B, "x"), red(C, "y"), red(D, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), { kind: "continue" });
    const verdict = stopped(detectLoop({ task: "t1", heads: [...heads, red(E, "y", "z")] }));
    assert.strictEqual(verdict.reason, "noProgress");
    assert.deepStrictEqual(verdict.heads, [B, C, D, E]);
    assert.deepStrictEqual(verdict.failures, ["y", "z"]);
    assert.strictEqual(
      verdict.why,
      "3 pushes since bbbbbbb (1 failure) brought no fewer failures (newest eeeeeee: 2 failures).",
    );
    assert.strictEqual(verdict.key, `loop-stop:t1:${E}`);
  });

  it("goes on while each push brings fewer failures", () => {
    const heads = [
      red(A, "1", "2", "3", "4"),
      red(B, "1", "2", "3"),
      red(C, "1", "2"),
      red(D, "1"),
    ];
    // "1" is red on four heads in a row: the same-failure stop, not a progress one.
    assert.strictEqual(stopped(detectLoop({ task: "t1", heads })).reason, "sameFailure");
    const moving = [
      red(A, "1", "2", "3", "4"),
      red(B, "5", "6", "7"),
      red(C, "8", "9"),
      red(D, "0"),
    ];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: moving }), { kind: "continue" });
  });

  it("counts red heads whose failures are not known as no closer", () => {
    const verdict = stopped(detectLoop({ task: "t1", heads: [red(A), red(B), red(C), red(D)] }));
    assert.strictEqual(verdict.reason, "noProgress");
    assert.deepStrictEqual(verdict.failures, []);
    assert.strictEqual(
      verdict.why,
      "3 pushes since aaaaaaa (failures not known) brought no fewer failures (newest ddddddd: failures not known).",
    );
    // A known head after unknown ones is the best so far.
    const known = [red(A), red(B), red(C, "x"), red(D)];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: known }), { kind: "continue" });
  });

  it("takes the caller's limits, and reads a bad limit as the default", () => {
    const heads = [red(A, "x"), red(B, "x")];
    assert.strictEqual(
      stopped(detectLoop({ task: "t1", heads, limits: { sameFailure: 2 } })).reason,
      "sameFailure",
    );
    for (const sameFailure of [1, 0, -3, 2.5, Number.NaN]) {
      assert.deepStrictEqual(detectLoop({ task: "t1", heads, limits: { sameFailure } }), {
        kind: "continue",
      });
    }
    const looping = [red(A, "x"), red(B, "y"), red(C, "x"), red(D, "y")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: looping, limits: { noProgress: 4 } }), {
      kind: "continue",
    });
    assert.strictEqual(stopped(detectLoop({ task: "t1", heads: looping })).reason, "noProgress");
  });

  it("puts a head pushed again at its last push", () => {
    // A force-push back to the green A: the newest push is green, so the stop at D lifts.
    const heads = [green(A), red(B, "x"), red(C, "x"), red(D, "x")];
    assert.strictEqual(stopped(detectLoop({ task: "t1", heads })).head, D);
    assert.deepStrictEqual(detectLoop({ task: "t1", heads: [...heads, green(A)] }), {
      kind: "continue",
    });
    // Back to the red B: B is the newest head, where the task stops.
    const back = stopped(detectLoop({ task: "t1", heads: [...heads, red(B, "x")] }));
    assert.strictEqual(back.head, B);
    assert.deepStrictEqual(back.heads, [C, D, B]);
  });

  it("keeps a re-run of an older head in its place", () => {
    const heads = [red(A, "x"), red(B, "x"), red(C, "x"), rerun(red(A, "x"))];
    const verdict = stopped(detectLoop({ task: "t1", heads }));
    assert.strictEqual(verdict.head, C);
    assert.deepStrictEqual(verdict.heads, [A, B, C]);
  });

  it("lets the task go on past the head its stop names", () => {
    const heads = [red(A, "x"), red(B, "x"), red(C, "x")];
    const verdict = stopped(detectLoop({ task: "t1", heads }));
    const named = verdict.toContinue.match(/past (\S+)\.$/)?.[1] ?? "";
    assert.strictEqual(named, C);
    assert.deepStrictEqual(detectLoop({ task: "t1", heads, continuedAfter: named }), {
      kind: "continue",
    });
  });

  it("tells the parent once per head, also when a re-run changes the reason", () => {
    const heads = [red(A, "x"), red(B, "x", "y"), red(C, "x"), red(D, "x")];
    const first = stopped(detectLoop({ task: "t1", heads }));
    assert.strictEqual(first.reason, "sameFailure");
    // B's re-run clears x: no same failure on three in a row, but no progress since A.
    const again = stopped(detectLoop({ task: "t1", heads: [...heads, rerun(red(B, "y"))] }));
    assert.strictEqual(again.reason, "noProgress");
    assert.strictEqual(again.head, D);
    assert.strictEqual(again.key, first.key);
  });

  it("gives the same verdict when read again", () => {
    const heads = [red(A, "x"), red(B, "x"), red(C, "x")];
    assert.deepStrictEqual(detectLoop({ task: "t1", heads }), detectLoop({ task: "t1", heads }));
  });
});
