/**
 * Fork (supervisor step 4): the progress sampler. A kind is silent only past its largest measured
 * real gap plus a margin; a tick the machine slept through neither counts nor breaks; the same tick
 * twice counts once; a restart (a new book) takes over the measured gaps, so a notice comes later.
 */
import { assert, describe, it } from "@effect/vitest";

import { awakeTick, makeProgressBook, silentAfter } from "./sampler.ts";

const reading = (events: number) => ({ providerEvents: events, cpuMs: events, outputBytes: 0 });
const tickOf = (
  book: ReturnType<typeof makeProgressBook>,
  tick: number,
  events: number,
  awake = true,
) => book.record(tick, awake, new Map([["r1", { kind: "writer", reading: reading(events) }]]));

describe("progress sampler", () => {
  it("tells a slept tick by the monotonic clock falling behind the wall clock", () => {
    assert.isTrue(awakeTick(60_000, 59_990, 60_000));
    assert.isFalse(awakeTick(3_600_000, 60_000, 60_000));
  });

  it("measures real gaps per kind and gives a threshold only after enough of them", () => {
    const book = makeProgressBook({ keep: 50, minGaps: 2 });
    // Flat for 3 awake ticks, then progress: one real gap of 3. A slept tick in between counts for nothing.
    [1, 2, 3].forEach((tick) => tickOf(book, tick, 1));
    tickOf(book, 4, 1, false);
    tickOf(book, 5, 1);
    tickOf(book, 6, 2);
    assert.deepStrictEqual(book.silence(), [{ kind: "writer", gaps: 1, largestGap: 3 }]);
    assert.deepStrictEqual(book.silenceTicks(), {});
    tickOf(book, 7, 2);
    tickOf(book, 8, 3);
    assert.deepStrictEqual(book.silenceTicks(), { writer: silentAfter(3) });
    assert.strictEqual(silentAfter(3), 5);
    // The same tick again changes nothing.
    const samples = book.samples().length;
    tickOf(book, 8, 9);
    assert.strictEqual(book.samples().length, samples);
  });

  it("forgets a run that was not read on a tick, and a new book has no threshold", () => {
    const book = makeProgressBook({ keep: 50, minGaps: 1 });
    tickOf(book, 1, 1);
    book.record(2, true, new Map());
    assert.deepStrictEqual(book.samples(), []);
    assert.deepStrictEqual(makeProgressBook().silenceTicks(), {});
  });

  it("never lowers a threshold by a restart, and gives none after a few short gaps", () => {
    const options = { keep: 10, minGaps: 5 };
    /** Runs a book through these flat streaks, each ended by progress; returns its next tick. */
    const play = (book: ReturnType<typeof makeProgressBook>, gaps: ReadonlyArray<number>) => {
      let tick = 0;
      gaps.forEach((gap, index) => {
        for (let flat = 0; flat <= gap; flat += 1) tickOf(book, (tick += 1), index);
      });
      tickOf(book, (tick += 1), gaps.length);
      return tick;
    };
    const before = makeProgressBook(options);
    play(before, [1, 1, 44, 1, 1]);
    assert.deepStrictEqual(before.silenceTicks(), { writer: 66 });

    const after = makeProgressBook(options);
    after.seed(before.silence());
    after.seed(before.silence());
    assert.deepStrictEqual(after.silence(), before.silence());
    const last = play(after, [1, 1, 1, 1, 1]);
    assert.deepStrictEqual(after.silenceTicks(), { writer: 66 });
    // A threshold past `keep` can still be reached: the flat streak's samples are kept.
    for (let flat = 1; flat <= 100; flat += 1) tickOf(after, last + flat, 5);
    assert.strictEqual(after.samples().length, 67);

    // A first start has nothing to take over: a few short gaps do not make a threshold.
    const first = makeProgressBook();
    play(first, [1, 1, 1, 1, 1]);
    assert.deepStrictEqual(first.silenceTicks(), {});
  });
});
