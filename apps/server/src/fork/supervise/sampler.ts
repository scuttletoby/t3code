/**
 * Fork (supervisor step 4, issue 1627): the progress sampler. A kind becomes silent only past its
 * largest measured real gap plus a margin, so no timeout is typed in. The measured gaps only grow and
 * outlive a restart (the dry run file holds them, see `seed`); the samples do not, so after a restart
 * a silence notice comes later, never earlier.
 */
import type { ForkSupervisorSilence } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import type { ProgressSample } from "./judge.ts";

export interface ProgressReading {
  readonly providerEvents: number;
  readonly cpuMs: number;
  readonly outputBytes: number;
  readonly head?: string;
}

export interface BookOptions {
  /** Samples kept per run; more where its kind's threshold needs a longer flat streak. */
  readonly keep: number;
  /** Real gaps a kind needs before it can be silent. */
  readonly minGaps: number;
}

/**
 * After n gaps the next one is the longest yet about once in n + 1 times, so a kind with few gaps
 * has a threshold its next normal gap can pass.
 */
const DEFAULT_BOOK_OPTIONS: BookOptions = { keep: 240, minGaps: 50 };

/** The flat ticks that make a run silent: the largest real gap plus half of it, at least 2. */
export const silentAfter = (largestGap: number) =>
  largestGap + Math.max(2, Math.ceil(largestGap / 2));

/**
 * A tick the machine slept through: the wall clock moved further than the monotonic clock, which
 * stops while the machine is suspended. Such a tick neither counts toward silence nor breaks it.
 */
export const awakeTick = (wallElapsedMs: number, monoElapsedMs: number, intervalMs: number) =>
  wallElapsedMs - monoElapsedMs < intervalMs / 2;

interface RunBook {
  kind: string;
  samples: ProgressSample[];
  flat: number;
  last?: ProgressReading;
}

const same = (a: ProgressReading, b: ProgressReading) =>
  a.providerEvents === b.providerEvents &&
  a.cpuMs === b.cpuMs &&
  a.outputBytes === b.outputBytes &&
  a.head === b.head;

export function makeProgressBook(options: BookOptions = DEFAULT_BOOK_OPTIONS) {
  const runs = new Map<string, RunBook>();
  const gaps = new Map<string, { count: number; largest: number }>();
  let lastTick = -1;

  /** Takes over gaps measured before a restart. The same ones twice change nothing. */
  const seed = (measured: ReadonlyArray<ForkSupervisorSilence>) => {
    for (const { kind, gaps: count, largestGap } of measured) {
      const seen = gaps.get(kind) ?? { count: 0, largest: 0 };
      gaps.set(kind, {
        count: Math.max(seen.count, count),
        largest: Math.max(seen.largest, largestGap),
      });
    }
  };

  /**
   * One tick's readings, by run id. A run not read this tick is forgotten (it ended, or its counters
   * could not be read: no reading, no sample, so it is never silent on guesses). The same tick twice
   * changes nothing.
   */
  const record = (
    tick: number,
    awake: boolean,
    readings: ReadonlyMap<string, { readonly kind: string; readonly reading: ProgressReading }>,
  ) => {
    if (tick <= lastTick) return;
    lastTick = tick;
    for (const id of runs.keys()) if (!readings.has(id)) runs.delete(id);
    for (const [id, { kind, reading }] of readings) {
      const book = runs.get(id) ?? { kind, samples: [], flat: 0 };
      runs.set(id, book);
      book.samples.push({ run: id, tick, awake, ...reading });
      const reach = silentAfter(gaps.get(book.kind)?.largest ?? 0) + 1;
      if (book.samples.length > Math.max(options.keep, reach)) book.samples.shift();
      if (!awake) continue;
      if (book.last !== undefined && same(book.last, reading)) book.flat += 1;
      else {
        if (book.flat > 0) {
          const seen = gaps.get(book.kind) ?? { count: 0, largest: 0 };
          gaps.set(book.kind, {
            count: seen.count + 1,
            largest: Math.max(seen.largest, book.flat),
          });
        }
        book.flat = 0;
      }
      book.last = reading;
    }
  };

  const samples = (): ReadonlyArray<ProgressSample> =>
    [...runs.values()].flatMap((book) => book.samples);

  const silence = (): ReadonlyArray<ForkSupervisorSilence> =>
    [...gaps.entries()]
      .toSorted(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
      .map(([kind, seen]) => ({
        kind,
        gaps: seen.count,
        largestGap: seen.largest,
        ...(seen.count >= options.minGaps && { silentAfter: silentAfter(seen.largest) }),
      }));

  const silenceTicks = (): Record<string, number> =>
    Object.fromEntries(
      silence().flatMap((entry) =>
        entry.silentAfter === undefined ? [] : [[entry.kind, entry.silentAfter]],
      ),
    );

  return { seed, record, samples, silence, silenceTicks };
}

/**
 * CPU time and bytes written by a thread's agent scope (Linux cgroup v2): `cpu.stat` usage, and
 * `wchar` of each process in it (pipes and sockets too, so a build's output counts). Null where it
 * cannot be read: then the run has no sample this tick.
 */
export const readScopeCounters = Effect.fn("SupervisorSampler.readScopeCounters")(function* (
  cgroupRoot: string,
  scopePath: string,
) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const read = (file: string) => fs.readFileString(file).pipe(Effect.orElseSucceed(() => null));
  const dir = path.join(cgroupRoot, scopePath);
  const stat = yield* read(path.join(dir, "cpu.stat"));
  const usage = stat === null ? null : /^usage_usec (\d+)$/m.exec(stat);
  if (usage === null) return null;
  const procs = yield* read(path.join(dir, "cgroup.procs"));
  if (procs === null) return null;
  let outputBytes = 0;
  for (const pid of procs.split("\n").filter((line) => /^\d+$/.test(line))) {
    // A process that ended between the two reads wrote nothing more: left out.
    const wchar = /^wchar: (\d+)$/m.exec((yield* read(`/proc/${pid}/io`)) ?? "");
    if (wchar !== null) outputBytes += Number(wchar[1]);
  }
  return { cpuMs: Math.floor(Number(usage[1]) / 1000), outputBytes };
});
