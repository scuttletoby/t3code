import { it as effectIt } from "@effect/vitest";
import * as Effect from "effect/Effect";
import { describe, expect, it } from "vite-plus/test";

import agentLearning from "./capacity/agent-learning.json" with { type: "json" };

import { CAPACITY_RULE, capacityLevel, type CapacityFacts } from "./capacityRule.ts";
import {
  AGENT_PEAK_RUNS,
  AGENT_PEAK_WINDOW_MS,
  AGENT_RUNS_TO_LOWER,
  type AgentPeaks,
  agentCostMb,
  agentUnitName,
  makeAgentUnitKinds,
  ENFORCE_START,
  enforceCeilings,
  enforceCosts,
  enforceDecision,
  type EnforceInput,
  type EnforceReading,
  type EnforceState,
  enforceStep,
  FALLBACK_CALM_MS,
  FALLBACK_CALM_READINGS,
  FALLBACK_READING_GAP_MS,
  FALLBACK_START,
  type FallbackReading,
  type FallbackState,
  fallbackStep,
  kindOfRole,
  learnedAgentMb,
  decodeAgentPeaks,
  encodeAgentPeaks,
  LIGHT_KIND,
  readAgentUnit,
  MAX_AGENT_CEILING,
  maxRaises,
  OBSERVE_START_PRESSURE,
  observeSlotAnswers,
  recordAgentPeak,
  runningKind,
  shortAgentRunCounts,
  slotRuleObservation,
  SWAP_TREND_MIN_MS,
  UNREADABLE_FIXED_MS,
  UNTOLD_MAX_RAISES,
  WRITER_KIND,
} from "./slotObserve.ts";

const other = CAPACITY_RULE.unknownKinds.other;
const cost = CAPACITY_RULE.kinds[other]!.startMb;

/** A calm 16 GB machine with two agents running (past the floor of two). */
const calm = {
  pieceCaps: false,
  totalMb: 16_384,
  availableMb: 12_288,
  cpuCores: 8,
  swap: { totalMb: 4096, freeMb: 4096 },
  psi: { someAvg10Pct: 0, fullAvg10Pct: 0 },
  pieces: [
    { kind: other, demandMb: null },
    { kind: other, demandMb: null },
  ],
} satisfies CapacityFacts;

const calmFor = { level: "ok", calmSinceMs: null } as const;

describe("observeSlotAnswers", () => {
  it("counts each allow of the same call as a new piece for the next", () => {
    const { decisions } = observeSlotAnswers(CAPACITY_RULE, {
      facts: calm,
      today: ["allow", "refuse", "allow"],
      previous: calmFor,
      nowMs: 0,
    });
    // Unread, each owes its usual use and, while at most 3 run, two whole growths are kept.
    const usual = CAPACITY_RULE.kinds[other]!.usualMb!;
    const owed = (count: number) => count * usual + 2 * (cost - usual);
    expect(decisions.map((decision) => decision.owedMb)).toEqual([owed(2), owed(3), owed(3)]);
  });

  it("starts elevated and needs calm before the rule says ok", () => {
    const first = observeSlotAnswers(CAPACITY_RULE, {
      facts: calm,
      today: ["allow"],
      previous: OBSERVE_START_PRESSURE,
      nowMs: 1_000,
    });
    expect(first.decisions[0]).toMatchObject({ admit: false, reason: "elevated" });
    // The first read starts the calm wait (it learns the swap trend for the next read).
    const second = observeSlotAnswers(CAPACITY_RULE, {
      facts: calm,
      today: ["allow"],
      previous: first.pressure,
      nowMs: 2_000,
    });
    expect(second.pressure.calmSinceMs).toBe(1_000);
    const later = observeSlotAnswers(CAPACITY_RULE, {
      facts: calm,
      today: ["allow"],
      previous: second.pressure,
      nowMs: 2_000 + CAPACITY_RULE.pressure.elevatedClearSeconds * 1000,
    });
    expect(later.decisions[0]).toMatchObject({ admit: true, reason: "fits", level: "ok" });
  });

  it("nothing read is unreadable, never fits, and the level stays at least elevated", () => {
    const { decisions, pressure } = observeSlotAnswers(CAPACITY_RULE, {
      facts: null,
      today: ["allow", "allow"],
      previous: calmFor,
      nowMs: 0,
    });
    expect(decisions.map((decision) => [decision.admit, decision.reason])).toEqual([
      [false, "unreadable"],
      [false, "unreadable"],
    ]);
    expect(pressure.level).toBe("elevated");
  });

  it("rounds the numbers for the record and never shows a negative count", () => {
    const [decision] = observeSlotAnswers(CAPACITY_RULE, {
      facts: { ...calm, availableMb: 100.4 },
      today: ["refuse"],
      previous: calmFor,
      nowMs: 0,
    }).decisions;
    const observation = slotRuleObservation({
      at: "2026-11-17T00:00:00.000Z",
      today: "refuse",
      decision: decision!,
      pieces: 2,
      readings: "ok",
    });
    expect(Number.isInteger(observation.freeMb)).toBe(true);
    expect(observation.freeMb).toBeLessThan(0);
    expect(observation).toMatchObject({ rule: "refuse", today: "refuse", pieces: 2 });
  });
});

describe("enforce: kinds from roles", () => {
  it("research, review and design are light; any other role, or none, is a writer", () => {
    for (const role of ["research", "review", "design"]) expect(kindOfRole(role)).toBe(LIGHT_KIND);
    for (const role of ["implementation", "test", "general", "", "REVIEW", undefined]) {
      expect(kindOfRole(role)).toBe(WRITER_KIND);
    }
  });
});

const LIGHT_MB = CAPACITY_RULE.kinds[LIGHT_KIND]!.startMb;
const WRITER_MB = CAPACITY_RULE.kinds[WRITER_KIND]!.startMb;
/** One reading every 30 s from `fromMs` up to and with `toMs`; the last step and its state. */
function stepEvery<S, E>(
  state: S,
  fromMs: number,
  toMs: number,
  step: (state: S, nowMs: number) => { readonly state: S; readonly event: E },
): { readonly state: S; readonly events: ReadonlyArray<E> } {
  const events: Array<E> = [];
  for (let nowMs = fromMs; nowMs <= toMs; nowMs += 30_000) {
    const next = step(state, nowMs);
    state = next.state;
    events.push(next.event);
  }
  return { state, events };
}

describe("enforce: the fallback to the fixed ceilings", () => {
  const swap = { totalMb: 4096, freeMb: 4096 };
  const slice = "/user.slice/agents.slice";
  const read = (nowMs: number, patch: Partial<FallbackReading> = {}): FallbackReading => ({
    oomKills: 3,
    agentKills: { [slice]: 0 },
    swap,
    nowMs,
    ...patch,
  });
  const step = (state: FallbackState, reading: FallbackReading) =>
    fallbackStep(CAPACITY_RULE, state, reading);
  const calmFrom = (state: FallbackState, fromMs: number, patch: Partial<FallbackReading> = {}) =>
    stepEvery(state, fromMs, fromMs + FALLBACK_CALM_MS, (current, nowMs) =>
      step(current, read(nowMs, patch)),
    );

  it("a restart starts in it; ten minutes of calm readings end it, not before", () => {
    const first = step(FALLBACK_START, read(0));
    // The first reading is the baseline: kills from before the restart never trip it.
    expect(first).toMatchObject({
      state: { on: true, calmSinceMs: 0, oomKills: 3, raises: 0 },
      event: null,
    });
    const early = stepEvery(first.state, 30_000, FALLBACK_CALM_MS - 1, (state, nowMs) =>
      step(state, read(nowMs)),
    );
    expect(early.state.on).toBe(true);
    const calm = step(early.state, read(FALLBACK_CALM_MS));
    expect(calm).toMatchObject({ state: { on: false, raises: 0 }, event: "recover" });
    // Runs again: calm stays off, with no second event.
    expect(calmFrom(calm.state, FALLBACK_CALM_MS + 30_000).events.every((e) => e === null)).toBe(
      true,
    );
  });

  it("a clock that jumps forward never ends it in one reading", () => {
    const first = step(FALLBACK_START, read(0)).state;
    // Suspend and resume: the next reading is an hour later.
    const jumped = step(first, read(60 * 60 * 1000));
    expect(jumped.state.on).toBe(true);
    // Readings close together count as one: the wait needs readings spread over time.
    let state = jumped.state;
    for (let index = 1; index < 3 * FALLBACK_CALM_READINGS; index += 1) {
      state = step(state, read(60 * 60 * 1000 + index * 1_000)).state;
    }
    expect(state.on).toBe(true);
    const spread = stepEvery(
      state,
      60 * 60 * 1000 + FALLBACK_READING_GAP_MS,
      60 * 60 * 1000 + FALLBACK_CALM_READINGS * FALLBACK_READING_GAP_MS,
      (current, nowMs) => step(current, read(nowMs)),
    );
    expect(spread.events).toContain("recover");
  });

  const lifted: FallbackState = { ...FALLBACK_START, on: false, calmSinceMs: 0, oomKills: 3 };
  const withSlice: FallbackState = { ...lifted, agentKills: { [slice]: 0 } };

  it("a kill in the agents' slice trips it and raises the agent costs, one per kill", () => {
    const killed = step(withSlice, read(5_000, { oomKills: 4, agentKills: { [slice]: 1 } }));
    expect(killed).toMatchObject({ state: { on: true, raises: 1, oomKills: 4 }, event: "trip" });
    expect(enforceCosts(CAPACITY_RULE, killed.state.raises)[WRITER_KIND]?.mb).toBe(960);
    const again = step(killed.state, read(6_000, { oomKills: 5, agentKills: { [slice]: 2 } }));
    expect(again).toMatchObject({ state: { raises: 2 }, event: "trip" });
    // The same counts again are no new kill: the calm wait starts.
    const calm = step(again.state, read(7_000, { oomKills: 5, agentKills: { [slice]: 2 } }));
    expect(calm).toMatchObject({ state: { on: true, raises: 2, calmSinceMs: 7_000 }, event: null });
  });

  it("a kill outside the agents' slices (a build box at its own cap) raises no cost", () => {
    const box = step(withSlice, read(5_000, { oomKills: 4 }));
    // The fixed ceilings come back (the machine may be short), the agent costs stay.
    expect(box).toMatchObject({ state: { on: true, raises: 0 }, event: "trip" });
    // A slice seen for the first time is its own baseline, not a kill.
    const fresh = step(withSlice, read(5_000, { agentKills: { [slice]: 0, "/other.slice": 7 } }));
    expect(fresh).toMatchObject({ state: { on: false, raises: 0 }, event: null });
  });

  it("kills that cannot be told apart raise the costs, at most UNTOLD_MAX_RAISES times", () => {
    let state = lifted;
    for (let kill = 4; kill < 10; kill += 1) {
      state = step(state, read(kill * 1_000, { oomKills: kill, agentKills: null })).state;
    }
    expect(state).toMatchObject({ on: true, raises: UNTOLD_MAX_RAISES });
  });

  it("raised costs fall again after calm, one per calm spell, never only on a restart", () => {
    let state = withSlice;
    for (let kill = 1; kill <= 20; kill += 1) {
      state = step(state, read(kill, { oomKills: 3 + kill, agentKills: { [slice]: kill } })).state;
    }
    // Raises stop where the rule's clamp (4 x the start cost) takes over.
    expect(state.raises).toBe(maxRaises(CAPACITY_RULE));
    expect(enforceCosts(CAPACITY_RULE, state.raises)[LIGHT_KIND]?.mb).toBeGreaterThanOrEqual(
      4 * LIGHT_MB,
    );
    const kills = { oomKills: 23, agentKills: { [slice]: 20 } };
    const first = calmFrom(state, 1_000, kills);
    expect(first.events).toContain("recover");
    // The spell that ends the fallback keeps every raise; each later one lowers one.
    expect(first.state).toMatchObject({ on: false, raises: maxRaises(CAPACITY_RULE) });
    let calm = first.state;
    for (let spell = 1; spell <= maxRaises(CAPACITY_RULE); spell += 1) {
      calm = calmFrom(calm, 1_000 + spell * (FALLBACK_CALM_MS + 30_000), kills).state;
    }
    expect(calm.raises).toBe(0);
    expect(enforceCosts(CAPACITY_RULE, calm.raises)).toEqual({
      [LIGHT_KIND]: { mb: LIGHT_MB },
      [WRITER_KIND]: { mb: WRITER_MB },
    });
  });

  it("swap nearly full trips it only while it fills; full but steady cold swap lifts", () => {
    const nearlyFull = (freeMb: number) => ({ swap: { totalMb: 4096, freeMb } });
    const before = step(lifted, read(1_000, nearlyFull(400))).state;
    // Below 10 % free and fallen by more than the rule's `swapFillingMb` (64 MB): a trip.
    const filling = step(before, read(2_000, nearlyFull(200)));
    expect(filling).toMatchObject({ state: { on: true, raises: 0 }, event: "trip" });
    // Old cold pages: swap 5 % free that does not move. The fallback lifts after the calm wait
    const steady = calmFrom(filling.state, 3_000, nearlyFull(200));
    expect(steady.events).toContain("recover");
    // No swap at all is not full.
    expect(step(lifted, read(1_000, { swap: null })).state.on).toBe(false);
    // With the machine's PSI read, swap that refills after a process ended trips nothing;
    // PSI unreadable keeps the swap trend.
    const psi = { someAvg10Pct: 0.5, fullAvg10Pct: 0 };
    const withPsi = step(lifted, read(1_000, { ...nearlyFull(400), psi })).state;
    expect(step(withPsi, read(2_000, { ...nearlyFull(200), psi })).state.on).toBe(false);
    const unread = step(lifted, read(1_000, { ...nearlyFull(400), psi: "unreadable" })).state;
    expect(step(unread, read(2_000, { ...nearlyFull(200), psi: "unreadable" })).event).toBe("trip");
  });

  it("a kill at a container's own cap beside the agents' path trips nothing", () => {
    const box = "/system.slice/docker-a.scope";
    const besideOoms = (oom: number, kills: number) => ({ [box]: { oom, kills } });
    const before = step(withSlice, read(1_000, { besideOoms: besideOoms(0, 0) })).state;
    // The container hit its own cap: one OOM event there, one kill there, one in the kernel's count.
    const capKill = step(before, read(2_000, { oomKills: 4, besideOoms: besideOoms(3, 1) }));
    expect(capKill).toMatchObject({ state: { on: false, oomKills: 4 }, event: null });
    // A machine-wide kill beside a cap event that killed nothing is still a kill.
    const machine = step(capKill.state, read(3_000, { oomKills: 5, besideOoms: besideOoms(4, 1) }));
    expect(machine).toMatchObject({ state: { on: true }, event: "trip" });
    // Unread beside counts tell nothing apart: the kill counts, and the next read is a new baseline.
    const unread = step(before, read(2_000, { oomKills: 4, besideOoms: null }));
    expect(unread).toMatchObject({ state: { on: true, besideOoms: {} }, event: "trip" });
  });

  it("kills about 11 minutes apart keep their raise", () => {
    // One kill, then calm until the fallback lifts, then the next kill: the lift keeps the raise.
    let state = step(withSlice, read(0, { oomKills: 4, agentKills: { [slice]: 1 } })).state;
    expect(state.raises).toBe(1);
    for (let kill = 2; kill <= 4; kill += 1) {
      const startMs = (kill - 1) * 11 * 60_000;
      const kills = { oomKills: 2 + kill, agentKills: { [slice]: kill - 1 } };
      const lifted = calmFrom(state, startMs - 11 * 60_000 + 30_000, kills);
      expect(lifted.events).toContain("recover");
      expect(lifted.state.raises).toBe(kill - 1);
      state = step(
        lifted.state,
        read(startMs, { oomKills: 3 + kill, agentKills: { [slice]: kill } }),
      ).state;
    }
    expect(state.raises).toBe(Math.min(4, maxRaises(CAPACITY_RULE)));
  });

  it("a burst of readings a second apart never hides swap that fills slowly", () => {
    const nearlyFull = (freeMb: number) => ({ swap: { totalMb: 4096, freeMb } });
    let state = step(lifted, read(10_000, nearlyFull(400))).state;
    // 30 MB a second: each reading is under `swapFillingMb` (64) from the one before it, but it is
    // compared with a reading at least SWAP_TREND_MIN_MS old, so the third trips it.
    const events = [];
    for (let second = 1; second <= 3; second += 1) {
      const next = step(state, read(10_000 + second * 1_000, nearlyFull(400 - 30 * second)));
      state = next.state;
      events.push(next.event);
    }
    expect(events).toEqual([null, null, "trip"]);
    expect(SWAP_TREND_MIN_MS).toBeGreaterThan(3_000); // the burst stayed inside one trend window
    // A clock that went back takes the new reading as the one to compare with.
    const back = step(state, read(5_000, nearlyFull(300))).state;
    expect(back).toMatchObject({ swapFreeMb: 300, swapAtMs: 5_000 });
  });

  it("an unreadable reading never counts as calm; a clock that went back starts the wait again", () => {
    const tripped = step(lifted, read(0, { oomKills: 4 })).state;
    const calm = step(tripped, read(1_000, { oomKills: 4 })).state;
    const blind = step(calm, read(2_000, { oomKills: "unreadable" }));
    expect(blind.state).toMatchObject({ on: true, calmSinceMs: null, oomKills: 4 });
    expect(step(calm, read(2_000, { swap: "unreadable" })).state.calmSinceMs).toBeNull();
    const back = step(calm, read(500, { oomKills: 4 }));
    expect(back.state.calmSinceMs).toBe(500);
  });

  it("Linux without an OOM counter line never lifts it (no kill could be seen)", () => {
    const run = calmFrom(FALLBACK_START, 0, { oomKills: "unreadable" });
    expect(run.state.on).toBe(true);
    expect(run.events.every((event) => event === null)).toBe(true);
  });

  it("a counter that went down (a reboot) is the new baseline, not a kill", () => {
    const down = step(lifted, read(1_000, { oomKills: 0 }));
    expect(down).toMatchObject({ state: { on: false, oomKills: 0 }, event: null });
    expect(step(down.state, read(2_000, { oomKills: 1 })).event).toBe("trip");
    // A machine without the counter (`null`) keeps none.
    expect(step(FALLBACK_START, read(1_000, { oomKills: null })).state.oomKills).toBeNull();
  });
});

describe("enforce: costs come from the rule file", () => {
  it("a writer costs the rule's writer start cost, a light agent the light one", () => {
    expect(enforceCosts(CAPACITY_RULE, 0)).toEqual({
      [LIGHT_KIND]: { mb: LIGHT_MB },
      [WRITER_KIND]: { mb: WRITER_MB },
    });
    // Another rule file, other costs: nothing in code.
    const rule = {
      ...CAPACITY_RULE,
      kinds: {
        ...CAPACITY_RULE.kinds,
        [LIGHT_KIND]: { ...CAPACITY_RULE.kinds[LIGHT_KIND]!, startMb: 500 },
        [WRITER_KIND]: { ...CAPACITY_RULE.kinds[WRITER_KIND]!, startMb: 1000 },
      },
    };
    expect(enforceCosts(rule, 0)).toEqual({
      [LIGHT_KIND]: { mb: 500 },
      [WRITER_KIND]: { mb: 1000 },
    });
  });

  it("the host kit's learned cost replaces the server's own, held to the rule's bounds and raised the same", () => {
    // The server's own: a light cost learned from its runs (1152); the kit gives none for light.
    const peaks = recordAgentPeak(recordAgentPeak({}, LIGHT_KIND, 5000, AT), LIGHT_KIND, 1000, AT);
    expect(enforceCosts(CAPACITY_RULE, 0, peaks, AT, { [WRITER_KIND]: 1664 })).toEqual({
      [LIGHT_KIND]: { mb: 1152 },
      [WRITER_KIND]: { mb: 1664 },
    });
    // The rule's bounds hold (50 %..400 % of the start cost); one raise is 25 % on top.
    expect(
      enforceCosts(CAPACITY_RULE, 1, {}, AT, { [LIGHT_KIND]: 1, [WRITER_KIND]: 99_999 }),
    ).toEqual({
      [LIGHT_KIND]: { mb: Math.ceil(Math.ceil(LIGHT_MB / 2) * 1.25) },
      [WRITER_KIND]: { mb: Math.ceil(WRITER_MB * 4 * 1.25) },
    });
    // Not a whole cost above 0: the server's own.
    for (const bad of [0, -5, 1.5, Number.NaN]) {
      expect(agentCostMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT, { [LIGHT_KIND]: bad })).toBe(1152);
    }
  });
});

/** The clock of the learning tests (epoch ms): the runs below end then, and costs are read then. */
const AT = 0;

/** `count` finished runs of `kind`, each at `mb`, ended at `AT`. */
const runsOf = (kind: string, mb: number, count: number) => {
  let peaks: AgentPeaks = {};
  for (let run = 0; run < count; run++) peaks = recordAgentPeak(peaks, kind, mb, AT);
  return peaks;
};

/** A case's runs of agent-learning.json: a number ended at its `nowMs`, `{mb, agoMs}` that long before. */
const caseRuns = (kind: string, runs: ReadonlyArray<unknown>) => {
  let peaks: AgentPeaks = {};
  for (const run of runs) {
    const { mb, agoMs } =
      typeof run === "object" && run !== null
        ? (run as { readonly mb: number; readonly agoMs: number | null })
        : { mb: run as number, agoMs: 0 };
    peaks = recordAgentPeak(
      peaks,
      kind,
      mb,
      agoMs === null ? undefined : agentLearning.nowMs - agoMs,
    );
  }
  return peaks;
};

describe("enforce: costs learned from finished runs (dynamic slots D5)", () => {
  it("reads every scope unit of agent-learning.json as the host kit does", () => {
    for (const testCase of agentLearning.units) {
      expect([testCase.unit, readAgentUnit(testCase.unit)]).toEqual([
        testCase.unit,
        testCase.expect,
      ]);
    }
    for (const testCase of agentLearning.names) {
      const name = agentUnitName(testCase.name, testCase.kind ?? undefined);
      expect([testCase, name]).toEqual([testCase, testCase.expect]);
      expect(readAgentUnit(`t3code-${name}-0a1b2c3d.scope`)).toEqual({
        name: testCase.name,
        kind: name === testCase.name ? null : testCase.kind,
      });
    }
  });

  effectIt.effect("names a kind only in a thread's own scope, until the gate forgets it", () =>
    Effect.gen(function* () {
      const kinds = makeAgentUnitKinds();
      yield* kinds.markKind("w", WRITER_KIND);
      expect(kinds.unitName("claude", "w", undefined)).toBe("claude-writer");
      expect(kinds.unitName("claude", "w", false)).toBe("claude-writer");
      // A shared scope serves threads of any kind; no thread, no kind; a terminal is never an agent.
      expect(kinds.unitName("claude", "w", true)).toBe("claude");
      expect(kinds.unitName("claude", undefined, undefined)).toBe("claude");
      expect(kinds.unitName("terminal", "w", undefined)).toBe("terminal");
      expect(kinds.unitName("claude", "other", undefined)).toBe("claude");
      yield* kinds.markKind("w", undefined);
      expect(kinds.unitName("claude", "w", undefined)).toBe("claude");
      // Each service keeps its own.
      expect(makeAgentUnitKinds().unitName("claude", "w", undefined)).toBe("claude");
    }),
  );

  it("agrees with the host kit on every case of agent-learning.json", () => {
    expect(agentLearning.format).toBe("agent-learning/2");
    for (const testCase of agentLearning.cases) {
      const peaks = caseRuns(testCase.kind, testCase.runs);
      expect([
        testCase.name,
        learnedAgentMb(CAPACITY_RULE, peaks, testCase.kind, agentLearning.nowMs),
      ]).toEqual([testCase.name, testCase.expectMb]);
    }
  });

  it("no run or one: the start cost; then the second highest x 1.15, rounded up to 128 MB", () => {
    expect(learnedAgentMb(CAPACITY_RULE, {}, LIGHT_KIND, AT)).toBe(LIGHT_MB);
    const one = recordAgentPeak({}, LIGHT_KIND, 5000, AT);
    expect(learnedAgentMb(CAPACITY_RULE, one, LIGHT_KIND, AT)).toBe(LIGHT_MB);
    // 1000 x 1.15 = 1150, up to 9 x 128 = 1152.
    const peaks = recordAgentPeak(one, LIGHT_KIND, 1000, AT);
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT)).toBe(1152);
    // The highest runs count, not the last one; other kinds learn nothing from it.
    const more = recordAgentPeak(peaks, LIGHT_KIND, 200, AT);
    expect(learnedAgentMb(CAPACITY_RULE, more, LIGHT_KIND, AT)).toBe(1152);
    expect(learnedAgentMb(CAPACITY_RULE, more, WRITER_KIND, AT)).toBe(WRITER_MB);
    // No clock: no run counts, the start cost.
    expect(learnedAgentMb(CAPACITY_RULE, more, LIGHT_KIND, undefined)).toBe(LIGHT_MB);
  });

  it("enough small runs lower a cost below the start cost, to the learned one", () => {
    // 200 MB x 1.15 = 230, up to 256: below the light start cost of 384 after 10 runs.
    expect(AGENT_RUNS_TO_LOWER).toBe(10);
    const light = runsOf(LIGHT_KIND, 200, AGENT_RUNS_TO_LOWER);
    expect(learnedAgentMb(CAPACITY_RULE, light, LIGHT_KIND, AT)).toBe(256);
    // The raises still multiply the lowered cost.
    expect(enforceCosts(CAPACITY_RULE, 1, light, AT)[LIGHT_KIND]?.mb).toBe(320);
  });

  it("a lowered cost never goes under the rule's floor (minPercent of the start cost)", () => {
    // 1 MB runs (a hostile or broken file's) learn 128 MB: the floor is 50 % of 384, 192.
    const tiny = runsOf(LIGHT_KIND, 1, AGENT_PEAK_RUNS);
    expect(learnedAgentMb(CAPACITY_RULE, tiny, LIGHT_KIND, AT)).toBe(
      Math.ceil((LIGHT_MB * CAPACITY_RULE.learnedBounds.minPercent) / 100),
    );
    expect(learnedAgentMb(CAPACITY_RULE, tiny, LIGHT_KIND, AT)).toBe(192);
  });

  it("an old spike stops pricing a kind once the clock passes 24 hours after it", () => {
    // Two 2000 MB runs among ten small ones: the cost holds the spike for a day, then forgets it.
    let peaks = runsOf(LIGHT_KIND, 2000, 2);
    for (let run = 0; run < AGENT_RUNS_TO_LOWER; run++) {
      peaks = recordAgentPeak(peaks, LIGHT_KIND, 200, AT + AGENT_PEAK_WINDOW_MS / 2);
    }
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT + 1)).toBe(4 * LIGHT_MB);
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT + AGENT_PEAK_WINDOW_MS)).toBe(256);
    // A day after the small runs too: none left, the start cost.
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT + 2 * AGENT_PEAK_WINDOW_MS)).toBe(
      LIGHT_MB,
    );
  });

  it("a short run counts only above its kind's cost, and never when that lowers the cost", () => {
    for (const { name, kind, runs, peakMb, expect: counts } of agentLearning.short) {
      const peaks = caseRuns(kind, runs);
      expect([
        name,
        shortAgentRunCounts(CAPACITY_RULE, peaks, kind, peakMb, agentLearning.nowMs),
      ]).toEqual([name, counts]);
    }
  });

  it("peaks that are no reading (NaN, negative, zero, infinite) are no runs and never lower", () => {
    let peaks = runsOf(LIGHT_KIND, 200, AGENT_RUNS_TO_LOWER - 1);
    for (const bad of [Number.NaN, -1, 0, -0, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      for (let run = 0; run < AGENT_RUNS_TO_LOWER; run++)
        peaks = recordAgentPeak(peaks, LIGHT_KIND, bad, AT);
    }
    // A run with no time (an old file's bare number) is no run either.
    for (const badAt of [undefined, null, Number.NaN, Number.POSITIVE_INFINITY, "0"]) {
      peaks = recordAgentPeak(peaks, LIGHT_KIND, 200, badAt);
    }
    expect(peaks[LIGHT_KIND]).toHaveLength(AGENT_RUNS_TO_LOWER - 1);
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT)).toBe(LIGHT_MB);
    // A file of them reads as no runs: the start cost.
    // Written as text: 1e400 parses to Infinity (JSON cannot hold NaN).
    const zeros = Array(AGENT_RUNS_TO_LOWER).fill(`{ "mb": 0, "atMs": ${AT} }`).join(", ");
    const text = `{ "version": 2, "peaks": { "${LIGHT_KIND}": [${zeros}, { "mb": -5, "atMs": 0 }, { "mb": 1e400, "atMs": 0 }, { "mb": "1", "atMs": 0 }, { "mb": 500, "atMs": 1e400 }, { "mb": 500 }, 500] } }`;
    const read = decodeAgentPeaks(CAPACITY_RULE, text).peaks;
    expect(read).toEqual({});
    expect(learnedAgentMb(CAPACITY_RULE, read, LIGHT_KIND, AT)).toBe(LIGHT_MB);
  });

  it("a peak that is not a whole reading, or a run with no time, changes nothing", () => {
    const peaks = recordAgentPeak({}, LIGHT_KIND, 1000, AT);
    for (const bad of [Number.NaN, -1, 0, Number.POSITIVE_INFINITY]) {
      expect(recordAgentPeak(peaks, LIGHT_KIND, bad, AT)).toBe(peaks);
    }
    expect(recordAgentPeak(peaks, LIGHT_KIND, 1000, undefined)).toBe(peaks);
  });

  it("a learned cost is clamped at the rule's upper bound, as the gate counts it", () => {
    // The gate logs this number when a kind's cost changes: two runs past the bound change nothing.
    const peaks = runsOf(LIGHT_KIND, 2000, 2);
    expect(learnedAgentMb(CAPACITY_RULE, peaks, LIGHT_KIND, AT)).toBe(4 * LIGHT_MB);
    expect(
      learnedAgentMb(CAPACITY_RULE, recordAgentPeak(peaks, LIGHT_KIND, 2100, AT), LIGHT_KIND, AT),
    ).toBe(4 * LIGHT_MB);
  });

  it("raises multiply the learned cost, and the rule still clamps it at its upper bound", () => {
    const peaks = runsOf(LIGHT_KIND, 1000, 2);
    expect(enforceCosts(CAPACITY_RULE, 0, peaks, AT)[LIGHT_KIND]?.mb).toBe(1152);
    expect(enforceCosts(CAPACITY_RULE, 1, peaks, AT)[LIGHT_KIND]?.mb).toBe(1440);
    expect(enforceCosts(CAPACITY_RULE, 1, peaks, AT)[WRITER_KIND]?.mb).toBe(960);
  });
});

describe("enforce: the agent peaks file (dynamic slots D5, kept across restarts)", () => {
  it("reads back what it writes", () => {
    const peaks = recordAgentPeak(
      recordAgentPeak({}, LIGHT_KIND, 1000, AT),
      WRITER_KIND,
      900.2,
      5.5,
    );
    expect(decodeAgentPeaks(CAPACITY_RULE, encodeAgentPeaks(peaks))).toEqual({
      peaks,
      newer: false,
    });
    expect(decodeAgentPeaks(CAPACITY_RULE, encodeAgentPeaks({}))).toEqual({
      peaks: {},
      newer: false,
    });
  });

  it("a file that does not parse, or has another version or shape, holds no runs", () => {
    const peaks = { [LIGHT_KIND]: [{ mb: 1000, atMs: AT }] };
    for (const text of [
      // Version 1 (bare MB, no time): its runs count as old, the start cost.
      JSON.stringify({ version: 1, peaks: { [LIGHT_KIND]: [1000, 1000] } }),
      JSON.stringify({ version: 1, peaks }),
      "",
      "{ not json",
      "null",
      "[]",
      '"text"',
      JSON.stringify({ peaks }),
      JSON.stringify({ version: 0, peaks }),
      JSON.stringify({ version: 1.5, peaks }),
      JSON.stringify({ version: "1", peaks }),
      JSON.stringify({ version: "2", peaks }),
      JSON.stringify({ version: 2, peaks: [1000] }),
      JSON.stringify({ version: 2, peaks: null }),
    ]) {
      expect(decodeAgentPeaks(CAPACITY_RULE, text), text).toEqual({ peaks: {}, newer: false });
    }
  });

  it("a newer server's file holds no runs for this one and is marked newer, not to overwrite", () => {
    const peaks = { [LIGHT_KIND]: [{ mb: 1000, atMs: AT }] };
    for (const text of [
      JSON.stringify({ version: 3, peaks }),
      JSON.stringify({ version: 7, peaks: "a shape this server does not know" }),
    ]) {
      expect(decodeAgentPeaks(CAPACITY_RULE, text), text).toEqual({ peaks: {}, newer: true });
    }
  });

  it("keeps only the rule's agent kinds, whole timed runs and the last 200 runs", () => {
    const jobKind = Object.entries(CAPACITY_RULE.kinds).find(([, k]) => k.group === "job")?.[0];
    expect(jobKind).toBeDefined();
    const run = (mb: unknown, atMs: unknown = AT) => ({ mb, atMs });
    const many = Array.from({ length: AGENT_PEAK_RUNS + 5 }, (_, at) => run(100, at));
    const text = JSON.stringify({
      version: 2,
      peaks: {
        [LIGHT_KIND]: [
          run(2000),
          run(-1),
          run("900"),
          null,
          2000,
          run(Number.MAX_VALUE * 10),
          run(300, "0"),
          run(450.5, 7.9),
        ],
        [WRITER_KIND]: many,
        [jobKind!]: [run(5000)],
        "no-such-kind": [run(5000)],
      },
    });
    expect(decodeAgentPeaks(CAPACITY_RULE, text).peaks).toEqual({
      [LIGHT_KIND]: [run(2000), run(451, 7)],
      [WRITER_KIND]: many.slice(-AGENT_PEAK_RUNS),
    });
    // A kind kept as something other than a list of runs holds none.
    expect(
      decodeAgentPeaks(CAPACITY_RULE, JSON.stringify({ version: 2, peaks: { [LIGHT_KIND]: 1000 } }))
        .peaks,
    ).toEqual({});
  });
});

describe("enforce: ceilings and floors", () => {
  it("lifts to min(3 x cores, 64); the fallback keeps the fixed 10, never above derived", () => {
    expect(enforceCeilings(CAPACITY_RULE, 4, false, "full")).toEqual({
      agent: 12,
      job: CAPACITY_RULE.ceilings.job,
    });
    expect(enforceCeilings(CAPACITY_RULE, 32, false, "full").agent).toBe(MAX_AGENT_CEILING);
    expect(enforceCeilings(CAPACITY_RULE, 12, true, "full").agent).toBe(10);
    expect(enforceCeilings(CAPACITY_RULE, 2, true, "full").agent).toBe(6);
    for (const cores of [null, undefined, 0, -1, "8", Number.NaN]) {
      expect(enforceCeilings(CAPACITY_RULE, cores, false, "full").agent).toBe(10);
    }
  });

  it("the basic tier (no agent scopes or no OOM counter) keeps the fixed 10, lifted or not", () => {
    expect(enforceCeilings(CAPACITY_RULE, 32, false, "basic").agent).toBe(10);
    expect(enforceCeilings(CAPACITY_RULE, 2, false, "basic").agent).toBe(6);
  });

  const machine = (patch: Partial<CapacityFacts> = {}): CapacityFacts => ({
    pieceCaps: true,
    totalMb: 16_384,
    availableMb: 12_288,
    cpuCores: 8,
    swap: { totalMb: 4096, freeMb: 4096 },
    psi: { someAvg10Pct: 0, fullAvg10Pct: 0 },
    ...patch,
  });
  const lifted: EnforceState = {
    ...ENFORCE_START,
    pressure: calmFor,
    fallback: { ...FALLBACK_START, on: false },
    settled: true,
  };
  const decide = (input: Partial<EnforceInput>) =>
    enforceDecision(CAPACITY_RULE, {
      facts: machine(),
      tier: "full",
      running: [],
      starting: [],
      ask: LIGHT_KIND,
      state: lifted,
      previous: calmFor,
      settledBefore: true,
      nowMs: 0,
      ...input,
    });
  const inFallback: EnforceState = { ...lifted, fallback: FALLBACK_START };
  const lights = (count: number, demandMb: number | null = 300) =>
    Array.from({ length: count }, () => ({ kind: LIGHT_KIND, demandMb }));

  it("two starts in one second: each start owes its full cost to the next decision", () => {
    // 16 GB with caps: margin 1639 MB. 900 MB free for new work: one more agent fits, not two.
    const facts = machine({ availableMb: 1639 + 900, totalMb: 16_384 });
    const one = decide({ facts, running: lights(2, LIGHT_MB), starting: [LIGHT_KIND] });
    expect(one).toMatchObject({ admit: true, reason: "fits", owedMb: LIGHT_MB });
    const two = decide({ facts, running: lights(2, LIGHT_MB), starting: [LIGHT_KIND, LIGHT_KIND] });
    expect(two).toMatchObject({ admit: false, reason: "budget", owedMb: 2 * LIGHT_MB });
    // A running agent that has not grown to its cost yet owes the rest.
    expect(decide({ facts, running: lights(2, 100) }).owedMb).toBe(2 * (LIGHT_MB - 100));
    // A starting writer owes the rule's writer cost, not a light one.
    expect(decide({ facts, starting: [WRITER_KIND] }).owedMb).toBe(WRITER_MB);
    expect(decide({ facts, ask: WRITER_KIND }).costMb).toBe(WRITER_MB);
  });

  it("a kind learned from its runs owes the learned cost, clamped at the rule's bound", () => {
    // 900 MB free; two light agents run at 1152 MB each (no owed rest once 1152 is learned).
    const facts = machine({ availableMb: 1639 + 900, totalMb: 16_384 });
    const running = lights(2, 1152);
    expect(decide({ facts, running })).toMatchObject({ admit: true, reason: "fits" });
    const peaks = runsOf(LIGHT_KIND, 1000, 2);
    expect(decide({ facts, running, peaks })).toMatchObject({
      admit: false,
      reason: "budget",
      costMb: 1152,
    });
    // Runs far past the bound: the cost stops at maxPercent of the start cost.
    const huge = runsOf(LIGHT_KIND, 100_000, 2);
    expect(decide({ facts, running, peaks: huge }).costMb).toBe(
      (LIGHT_MB * CAPACITY_RULE.learnedBounds.maxPercent) / 100,
    );
  });

  it("an unmeasured agent owes its full writer cost until settled, then is not counted twice", () => {
    // Just started: owes its full writer cost so bursts never hide behind inUseMb.
    for (const kind of [LIGHT_KIND, WRITER_KIND]) {
      const starting = [{ kind, demandMb: null, starting: true }];
      expect(decide({ running: starting }).owedMb).toBe(WRITER_MB);
    }
    // Settled (no agent scopes, or a shared scope running past AGENT_SETTLE_MS): its startup memory
    // is out of available already, so it is taken to use a light start and owes the rest of a writer's.
    expect(decide({ running: [{ kind: LIGHT_KIND, demandMb: null }] }).owedMb).toBe(
      WRITER_MB - LIGHT_MB,
    );
    expect(decide({ running: [{ kind: WRITER_KIND, demandMb: null }] }).owedMb).toBe(
      WRITER_MB - LIGHT_MB,
    );
  });

  it("a settled unread agent owes as a read one at a light start; unsettled ones owe in full", () => {
    // Six settled writers at a light start owe their usual use (none left) and two whole growths
    // kept (2 x 384): a light agent fits in the 1200 MB above the margin, read or settled.
    const facts = machine({ availableMb: 1639 + 1200 });
    const read = Array.from({ length: 6 }, () => ({ kind: WRITER_KIND, demandMb: LIGHT_MB }));
    const settled = read.map(({ kind }) => ({ kind, demandMb: null }));
    const growths = 2 * (WRITER_MB - LIGHT_MB);
    expect(decide({ facts, running: settled })).toMatchObject({ admit: true, owedMb: growths });
    expect(decide({ facts, running: read })).toMatchObject({ admit: true, owedMb: growths });
  });

  it("an unmeasured running agent stays outside the agentGrowth pool and owes its full cost", () => {
    // 32 GB host, 24 GB free, pieceCaps: margin 3277 MB -> 21,299 MB budget.
    // Under agentGrowth (mode real), unmeasured agents (demandMb: null) must NOT be pooled:
    // 12 just-started writers at 1664 MB each must owe 12 x 1664 = 19,968 MB, not the small pool.
    const facts = machine({ totalMb: 32_768, availableMb: 24_576, cpuCores: 16, pieceCaps: true });
    const agentGrowth = [
      { agents: 6, mb: 2100 },
      { agents: 11, mb: 3400 },
    ];
    const kitCosts = { [WRITER_KIND]: 1664 };
    const running = Array.from({ length: 12 }, () => ({
      kind: WRITER_KIND,
      demandMb: null,
      starting: true,
    }));
    const decision = decide({ facts, running, ask: WRITER_KIND, kitCosts, agentGrowth });
    expect(decision.owedMb).toBe(12 * 1664);
    expect(decision.admit).toBe(false);
    expect(decision.reason).toBe("budget");
    // Read at once at a small size: still outside the pool, less what it uses.
    const measured = running.map((agent) => ({ ...agent, demandMb: 150 }));
    const small = { facts, running: measured, ask: WRITER_KIND, kitCosts };
    expect(decide({ ...small, agentGrowth }).owedMb).toBe(12 * (1664 - 150));
    expect(decide(small).owedMb).toBe(12 * (1664 - 150));
    // Even with zero agentGrowth, unmeasured agents still owe their full cost outside the pool.
    const zeroGrowth = decide({
      facts,
      running,
      ask: WRITER_KIND,
      kitCosts,
      agentGrowth: [{ agents: 1, mb: 0 }],
    });
    expect(zeroGrowth.owedMb).toBe(12 * 1664);
    expect(zeroGrowth.admit).toBe(false);
    // Settled shared-scope agents running for hours (10 writers, 18 GB free) join the pool instead
    // of holding 10 x 1664 = 16,640 MB forever.
    const normalDay = machine({
      totalMb: 32_768,
      availableMb: 18_432,
      cpuCores: 16,
      pieceCaps: true,
    });
    const tenSettled = Array.from({ length: 10 }, () => ({
      kind: WRITER_KIND,
      demandMb: null,
    }));
    const settledDecision = decide({
      facts: normalDay,
      running: tenSettled,
      ask: WRITER_KIND,
      kitCosts,
      agentGrowth,
    });
    expect(settledDecision.owedMb).toBe(3400);
    expect(settledDecision.admit).toBe(true);
  });

  it("a kind lie: a light agent that grew past a light cost owes as a writer", () => {
    const liar = { kind: LIGHT_KIND, demandMb: 500 };
    expect(decide({ running: [liar] }).owedMb).toBe(WRITER_MB - 500);
    const honest = { kind: LIGHT_KIND, demandMb: 300 };
    expect(decide({ running: [honest] }).owedMb).toBe(LIGHT_MB - 300);
  });

  it("where growth cannot be seen, a light role owes as a writer", () => {
    const starting = lights(1, null).map((agent) => ({ ...agent, starting: true }));
    expect(decide({ running: starting }).owedMb).toBe(WRITER_MB);
    expect(decide({ running: [{ kind: LIGHT_KIND, demandMb: null }] }).owedMb).toBe(
      WRITER_MB - LIGHT_MB,
    );
    expect(runningKind(CAPACITY_RULE, LIGHT_KIND, null, enforceCosts(CAPACITY_RULE, 0))).toBe(
      WRITER_KIND,
    );
  });

  it("after many raises the grow check still uses the clamped light cost", () => {
    const learned = enforceCosts(CAPACITY_RULE, maxRaises(CAPACITY_RULE));
    const clamp = (LIGHT_MB * CAPACITY_RULE.learnedBounds.maxPercent) / 100;
    expect(learned[LIGHT_KIND]!.mb).toBeGreaterThan(clamp);
    expect(runningKind(CAPACITY_RULE, LIGHT_KIND, clamp, learned)).toBe(LIGHT_KIND);
    expect(runningKind(CAPACITY_RULE, LIGHT_KIND, clamp + 1, learned)).toBe(WRITER_KIND);
  });

  it("lifted past the fixed ten; the fallback stops at ten", () => {
    const running = lights(10);
    expect(decide({ running }).admit).toBe(true);
    expect(decide({ running, state: inFallback })).toMatchObject({
      admit: false,
      reason: "ceiling",
    });
    expect(decide({ running, tier: "basic" })).toMatchObject({ admit: false, reason: "ceiling" });
    // Starts count to the ceiling too.
    expect(decide({ running: lights(8), starting: [LIGHT_KIND, WRITER_KIND] }).admit).toBe(true);
    expect(
      decide({ running: lights(8), starting: [LIGHT_KIND, WRITER_KIND], state: inFallback }).reason,
    ).toBe("ceiling");
  });

  it("the floor never overloads a small machine (4 GB), counting starts too", () => {
    // 4 GB without caps or swap: margin 1536; the floor needs 768 MB left after the start.
    const small = (availableMb: number) =>
      machine({ totalMb: 4096, availableMb, cpuCores: 2, pieceCaps: false, swap: null });
    // Under the margin on the second reading in a row (the first came elevatedConfirmSeconds before): elevated.
    const confirmMs = CAPACITY_RULE.pressure.elevatedConfirmSeconds * 1000;
    const secondRead = { previous: { ...calmFor, elevatedSeenMs: -confirmMs } };
    expect(decide({ facts: small(1_100), ...secondRead })).toMatchObject({
      admit: false,
      reason: "elevated",
    });
    expect(decide({ facts: small(1_200) })).toMatchObject({ admit: true, reason: "floor" });
    // The second start in the same second: the first owes 384 MB, so the floor says no.
    expect(decide({ facts: small(1_200), starting: [LIGHT_KIND] }).admit).toBe(false);
    expect(decide({ facts: small(700) })).toMatchObject({ admit: false, reason: "severe" });
  });

  it("readings that fail are elevated: the floor still starts, the fixed ten after a while", () => {
    const unread = { ...lifted, unreadSinceMs: 0 };
    // Nothing read, no cgroup files, a container cap without its usage, more than 1 TiB of RAM.
    for (const facts of [
      null,
      machine({ availableMb: null }),
      machine({ totalMb: 2_000_000, availableMb: 1_000_000 }),
      machine({ cpuCores: null }),
    ]) {
      expect(decide({ facts, state: unread })).toMatchObject({ admit: true, reason: "floor" });
      expect(decide({ facts, state: unread, running: lights(1) }).admit).toBe(true);
      // Past the floor: elevated (no new piece) for a while, never without end.
      expect(decide({ facts, state: unread, running: lights(2) })).toMatchObject({
        admit: false,
        reason: "unreadable",
        level: "elevated",
      });
      const later = { state: unread, nowMs: UNREADABLE_FIXED_MS };
      expect(decide({ facts, ...later, running: lights(9) })).toMatchObject({ admit: true });
      expect(decide({ facts, ...later, running: lights(8), starting: [WRITER_KIND] }).admit).toBe(
        true,
      );
      expect(decide({ facts, ...later, running: lights(10) })).toMatchObject({
        admit: false,
        reason: "ceiling",
      });
    }
    // Readings that are partly unreadable are elevated for a writer, and the floor admits there too.
    for (const patch of [
      { swap: "unreadable" },
      { swap: { totalMb: 10, freeMb: 20 } },
      { psi: "unreadable" },
    ] as Array<Partial<CapacityFacts>>) {
      expect(decide({ facts: machine(patch), running: lights(2), ask: WRITER_KIND })).toMatchObject(
        {
          admit: false,
          level: "elevated",
        },
      );
      expect(decide({ facts: machine(patch), running: lights(1) }).admit).toBe(true);
    }
  });
});

describe("enforce: one reading steps the level, the fallback and the unread time", () => {
  /** 12 GB, 12 cores, 8 GB free, no stall, old cold swap at 20 % free (lens A's machine). */
  const host = (patch: Partial<CapacityFacts> = {}): CapacityFacts => ({
    pieceCaps: false,
    totalMb: 12_288,
    availableMb: 8_192,
    cpuCores: 12,
    swap: { totalMb: 4096, freeMb: 820 },
    psi: { someAvg10Pct: 0, fullAvg10Pct: 0 },
    pieces: [],
    ...patch,
  });
  const reading = (nowMs: number, facts: CapacityFacts | null = host()): EnforceReading => ({
    facts,
    oomKills: 0,
    agentKills: {},
    nowMs,
  });
  const running = [
    { kind: WRITER_KIND, demandMb: 500 },
    { kind: WRITER_KIND, demandMb: 500 },
  ];

  /** Two readings of `facts` elevatedConfirmSeconds apart, the second at 400 s: an elevated level confirmed. */
  const pressedFrom = (from: EnforceState, facts: CapacityFacts) => {
    const firstMs = 400_000 - CAPACITY_RULE.pressure.elevatedConfirmSeconds * 1000;
    const first = enforceStep(CAPACITY_RULE, from, reading(firstMs, facts)).state;
    expect(first.pressure).toMatchObject({ level: "ok", elevatedSeenMs: firstMs });
    return enforceStep(CAPACITY_RULE, first, reading(400_000, facts)).state;
  };

  /** Readings every 30 s from a restart; the times a light agent was admitted. */
  const fromRestart = (facts: CapacityFacts, untilMs = 5 * 60_000, from = ENFORCE_START) => {
    let state = from;
    const admitted: Array<number> = [];
    for (let nowMs = 0; nowMs <= untilMs; nowMs += 30_000) {
      const step = enforceStep(CAPACITY_RULE, state, reading(nowMs, facts));
      state = step.state;
      const decision = enforceDecision(CAPACITY_RULE, {
        facts,
        tier: "full",
        running,
        starting: [],
        ask: LIGHT_KIND,
        state,
        previous: step.previous,
        settledBefore: step.settledBefore,
        strictBefore: step.strictBefore,
        nowMs,
      });
      if (decision.admit) admitted.push(nowMs);
    }
    return { state, admitted };
  };

  it("one swap drop is one sample; a steady fill confirms though asks fall between", () => {
    // No PSI here: the swap trend counts only on a machine without it.
    const swapAt = (freeMb: number) => host({ swap: { totalMb: 4096, freeMb }, psi: null });
    const settled = fromRestart(swapAt(600)).state;
    const confirmMs = CAPACITY_RULE.pressure.elevatedConfirmSeconds * 1000;
    const first = enforceStep(CAPACITY_RULE, settled, reading(305_000, swapAt(500))).state;
    expect(first.pressure).toMatchObject({ level: "ok", elevatedSeenMs: 305_000 });
    const still = enforceStep(
      CAPACITY_RULE,
      first,
      reading(305_000 + confirmMs, swapAt(500)),
    ).state;
    expect(still.pressure.level).toBe("ok");
    // An ask between them sees too little fill to be elevated: the same sample, the row stays.
    const ask = enforceStep(CAPACITY_RULE, first, reading(315_000, swapAt(470))).state;
    expect(ask.pressure).toMatchObject({ level: "ok", elevatedSeenMs: 305_000 });
    const fills = enforceStep(CAPACITY_RULE, ask, reading(305_000 + confirmMs, swapAt(400))).state;
    expect(fills.pressure.level).toBe("elevated");
  });

  it("a restart on a host with used but idle swap lifts to ok within about a minute", () => {
    const { state, admitted } = fromRestart(host());
    // Read 1 starts the calm (and learns the swap trend); 60 s later, on a known trend, it is ok.
    expect(admitted[0]).toBe(60_000);
    expect(state).toMatchObject({ settled: true, pressure: { level: "ok" } });
  });

  it("a restart on a host just above its margin lifts too; real pressure keeps the 150 % bar", () => {
    const marginMb = capacityLevel(CAPACITY_RULE, { facts: host(), previous: null }).marginMb!;
    const near = host({ availableMb: Math.ceil(marginMb * 1.2) });
    expect(fromRestart(near).state).toMatchObject({ settled: true, pressure: { level: "ok" } });
    // Once settled, a real "elevated" (memory under the margin, two readings in a row) needs 150 % of it again.
    const settled = fromRestart(near).state;
    const pressed = pressedFrom(settled, host({ availableMb: Math.floor(marginMb * 0.9) }));
    expect(pressed.pressure.level).toBe("elevated");
    let state = pressed;
    for (let nowMs = 430_000; nowMs <= 900_000; nowMs += 30_000) {
      state = enforceStep(CAPACITY_RULE, state, reading(nowMs, near)).state;
    }
    expect(state.pressure.level).toBe("elevated");
  });

  it("one failed reading after it settled lifts again without 150 % of the margin free", () => {
    const marginMb = capacityLevel(CAPACITY_RULE, { facts: host(), previous: null }).marginMb!;
    const near = host({ availableMb: Math.ceil(marginMb * 1.2) });
    const settled = fromRestart(near).state;
    expect(settled.settled).toBe(true);
    // One slow or failed reading: "elevated", not pressure seen.
    let state = enforceStep(CAPACITY_RULE, settled, reading(400_000, null)).state;
    expect(state).toMatchObject({ afterUnread: true, pressure: { level: "elevated" } });
    for (let nowMs = 430_000; nowMs <= 520_000; nowMs += 30_000) {
      state = enforceStep(CAPACITY_RULE, state, reading(nowMs, near)).state;
    }
    expect(state).toMatchObject({ afterUnread: false, pressure: { level: "ok" } });
    // A reading complete except one unreadable part (its PSI) is the same.
    state = enforceStep(
      CAPACITY_RULE,
      state,
      reading(550_000, { ...near, psi: "unreadable" }),
    ).state;
    expect(state).toMatchObject({ afterUnread: true, pressure: { level: "elevated" } });
    for (let nowMs = 580_000; nowMs <= 670_000; nowMs += 30_000) {
      state = enforceStep(CAPACITY_RULE, state, reading(nowMs, near)).state;
    }
    expect(state.pressure.level).toBe("ok");
  });

  it("a failed reading during real pressure keeps the 150 % bar", () => {
    const marginMb = capacityLevel(CAPACITY_RULE, { facts: host(), previous: null }).marginMb!;
    const near = host({ availableMb: Math.ceil(marginMb * 1.2) });
    const settled = fromRestart(near).state;
    /** 20 readings at 120 % of the margin, no stall, 30 s apart. */
    const calmNear = (from: EnforceState, startMs: number) => {
      let state = from;
      for (let i = 0; i < 20; i += 1) {
        state = enforceStep(CAPACITY_RULE, state, reading(startMs + i * 30_000, near)).state;
      }
      return state;
    };
    // Memory under the margin, two readings in a row: a real "elevated".
    const pressed = pressedFrom(settled, host({ availableMb: Math.floor(marginMb * 0.9) }));
    expect(pressed).toMatchObject({ afterUnread: false, pressure: { level: "elevated" } });
    // One failed reading, then a second, and one partly unread: still pressure seen.
    let state = enforceStep(CAPACITY_RULE, pressed, reading(430_000, null)).state;
    expect(state).toMatchObject({ afterUnread: false, pressure: { level: "elevated" } });
    state = enforceStep(CAPACITY_RULE, state, reading(460_000, null)).state;
    state = enforceStep(
      CAPACITY_RULE,
      state,
      reading(490_000, { ...near, psi: "unreadable" }),
    ).state;
    expect(state.afterUnread).toBe(false);
    expect(calmNear(state, 520_000).pressure.level).toBe("elevated");

    // The same while "severe": an unread reading keeps it severe and the full bar.
    const severe = enforceStep(
      CAPACITY_RULE,
      settled,
      reading(400_000, host({ availableMb: Math.floor(marginMb * 0.1) })),
    ).state;
    expect(severe.pressure.level).toBe("severe");
    const blindSevere = enforceStep(CAPACITY_RULE, severe, reading(430_000, null)).state;
    expect(blindSevere).toMatchObject({ afterUnread: false, pressure: { level: "severe" } });
    expect(calmNear(blindSevere, 460_000).pressure.level).not.toBe("ok");
  });

  it("from ok, unread readings in a row keep the lenient bar; the fallback does not change it", () => {
    const marginMb = capacityLevel(CAPACITY_RULE, { facts: host(), previous: null }).marginMb!;
    const near = host({ availableMb: Math.ceil(marginMb * 1.2) });
    const settled = fromRestart(near).state;
    expect(settled.pressure.level).toBe("ok");
    // A second unread reading keeps the lenient bar the first one started.
    let state = enforceStep(CAPACITY_RULE, settled, reading(400_000, null)).state;
    state = enforceStep(CAPACITY_RULE, state, reading(430_000, null)).state;
    expect(state).toMatchObject({ afterUnread: true, pressure: { level: "elevated" } });
    for (let nowMs = 460_000; nowMs <= 550_000; nowMs += 30_000) {
      state = enforceStep(CAPACITY_RULE, state, reading(nowMs, near)).state;
    }
    expect(state).toMatchObject({ afterUnread: false, pressure: { level: "ok" } });
    // Right after a kill trips the fallback (the level stays as read): an unread reading is
    // still one bad reading from "ok", so the lenient bar applies.
    const killed = enforceStep(CAPACITY_RULE, state, { ...reading(580_000, near), oomKills: 1 });
    expect(killed.event).toBe("trip");
    expect(killed.state).toMatchObject({ fallback: { on: true }, pressure: { level: "ok" } });
    const blind = enforceStep(CAPACITY_RULE, killed.state, {
      ...reading(610_000, null),
      oomKills: 1,
    }).state;
    expect(blind).toMatchObject({ afterUnread: true, fallback: { on: true } });
  });

  it("a burst of asks keeps the swap reading to compare with, so slow filling shows", () => {
    let state = enforceStep(CAPACITY_RULE, ENFORCE_START, reading(0)).state;
    for (let second = 1; second <= 3; second += 1) {
      state = enforceStep(
        CAPACITY_RULE,
        state,
        reading(second * 1_000, host({ swap: { totalMb: 4096, freeMb: 820 - 30 * second } })),
      ).state;
    }
    // 90 MB in 3 s: past `swapFillingMb` against the reading of second 0, under 20 % free: filling.
    expect(state.pressure).toMatchObject({ level: "elevated", swapFreeMb: 820 });
    expect(state.swapAtMs).toBe(0);
  });

  it("swap that fills keeps it elevated; a failed reading starts the unread time, a whole one ends it", () => {
    const first = enforceStep(CAPACITY_RULE, ENFORCE_START, reading(0)).state;
    const filling = enforceStep(
      CAPACITY_RULE,
      first,
      // No PSI here: the swap trend counts only on a machine without it.
      reading(30_000, host({ swap: { totalMb: 4096, freeMb: 820 - 200 }, psi: null })),
    ).state;
    expect(filling.pressure).toMatchObject({ level: "elevated", calmSinceMs: null });
    const blind = enforceStep(CAPACITY_RULE, filling, reading(60_000, null)).state;
    expect(blind.unreadSinceMs).toBe(60_000);
    const still = enforceStep(CAPACITY_RULE, blind, reading(90_000, host({ totalMb: 2_000_000 })));
    expect(still.state.unreadSinceMs).toBe(60_000);
    expect(
      enforceStep(CAPACITY_RULE, still.state, reading(120_000)).state.unreadSinceMs,
    ).toBeNull();
  });
});
