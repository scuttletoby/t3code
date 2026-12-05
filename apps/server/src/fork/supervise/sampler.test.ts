/**
 * Fork (supervisor step 4): the progress sampler. A kind is silent only past its largest measured
 * real gap plus a margin; a tick the machine slept through neither counts nor breaks; the same tick
 * twice counts once; a restart (a new book) starts with no threshold, so a notice comes later.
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
});
