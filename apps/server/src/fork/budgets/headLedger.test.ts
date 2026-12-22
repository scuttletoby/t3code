/**
 * Fork (issue 860 S2): the head ledger's file. The armed sweep's pushes are imported once; a torn
 * or unknown file starts empty; a head judged the same again writes nothing.
 */
import { assert, describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { HeadLedgerFileError, LEDGER_VERSION, make } from "./headLedger.ts";

const PR = { host: "github.com", repository: "acme/app", number: 1 };
const red = (head: string) => ({
  head: head.repeat(40),
  result: "red" as const,
  failures: ["test"],
});

const files = (ledger: string | null, armedSweep: string | null = null) => {
  const writes: string[] = [];
  return {
    writes,
    files: {
      read: Effect.succeed(ledger),
      readArmedSweep: Effect.succeed(armedSweep),
      write: (text: string) => Effect.sync(() => void writes.push(text)),
    },
  };
};

describe("HeadLedger", () => {
  it.effect("imports the armed sweep's pushes once, when there is no ledger yet", () =>
    Effect.gen(function* () {
      const armed = JSON.stringify({
        version: 1,
        tracked: {
          PR_1: { repository: "acme/app", number: 1, pushes: [red("a"), { head: 7 }, red("b")] },
        },
      });
      const first = files(null, armed);
      const ledger = yield* make(first.files);
      expect(yield* ledger.pushes(PR)).toEqual([red("a"), red("b")]);
      expect(first.writes).toHaveLength(1);
      // The next start reads the ledger it wrote; the sweep's file (now without pushes) is not read.
      const next = files(first.writes[0]!, JSON.stringify({ version: 1, tracked: {} }));
      expect(yield* (yield* make(next.files)).pushes(PR)).toEqual([red("a"), red("b")]);
      expect(next.writes).toHaveLength(0);
    }),
  );

  it.effect("a torn or unknown file starts empty; the same result again writes nothing", () =>
    Effect.gen(function* () {
      for (const text of ['{"version": 1, "pul', JSON.stringify({ version: LEDGER_VERSION + 1 })]) {
        const start = files(text, JSON.stringify({ version: 1, tracked: {} }));
        const ledger = yield* make(start.files);
        expect(yield* ledger.pushes(PR)).toEqual([]);
        yield* ledger.record(PR, red("a"));
        yield* ledger.record(PR, red("a"));
        expect(start.writes).toHaveLength(1);
        expect(yield* (yield* make(files(start.writes[0]!).files)).pushes(PR)).toEqual([red("a")]);
      }
    }),
  );

  it.effect(
    "keeps the head a task may go on after over a restart; a file without one has none",
    () =>
      Effect.gen(function* () {
        const start = files(JSON.stringify({ version: LEDGER_VERSION, pulls: {} }));
        const ledger = yield* make(start.files);
        assert.isUndefined(yield* ledger.continuedAfter(PR));
        yield* ledger.record(PR, red("a"));
        yield* ledger.recordContinue(PR, "a".repeat(40));
        yield* ledger.recordContinue(PR, "a".repeat(40));
        expect(start.writes).toHaveLength(2);
        const next = yield* make(files(start.writes.at(-1)!).files);
        expect(yield* next.continuedAfter(PR)).toBe("a".repeat(40));
        expect(yield* next.pushes(PR)).toEqual([red("a")]);
      }),
  );

  it.effect("a file that cannot be read is never overwritten; the heads stay in memory", () =>
    Effect.gen(function* () {
      const start = files(null);
      const ledger = yield* make({
        ...start.files,
        read: Effect.fail(
          new HeadLedgerFileError({ reason: "unreadable", file: "ledger", detail: "EACCES" }),
        ),
      });
      yield* ledger.record(PR, red("a"));
      expect(yield* ledger.pushes(PR)).toEqual([red("a")]);
      expect(start.writes).toHaveLength(0);
    }),
  );
});
