/**
 * Fork: the capacity rule beside the agent slot gate (`agentSlots.mode: "observe"`), and deciding
 * in its place (`enforce`, the default). Pure: the gate (`apps/server/src/slots/SlotGate.ts`,
 * `SlotObserver.ts`) passes the facts it read; nothing here reads a clock or the machine.
 */
import type { SlotRuleObservation } from "@t3tools/contracts/waitFor";
import * as Effect from "effect/Effect";

import {
  capacityDecision,
  type CapacityDecision,
  capacityLevel,
  type CapacityFacts,
  type CapacityLearned,
  type CapacityPerGroup,
  type CapacityPiece,
  type CapacityRule,
  type AgentGrowthPoint,
  type PressureState,
} from "./capacityRule.ts";
import { isFiniteNumber } from "./capacityFormat.ts";
import type { CgroupOoms } from "./capacityReadings.ts";
import agentUnits from "./capacity/agent-units.json" with { type: "json" };

export type SlotAnswer = "allow" | "refuse";
export type SlotReadings = SlotRuleObservation["readings"];

/**
 * After a restart the level starts "elevated" and waits for calm readings (design section 6): the
 * rule never says "ok" before it has seen the machine calm for a while.
 */
export const OBSERVE_START_PRESSURE: PressureState = { level: "elevated", calmSinceMs: null };

/** Nothing could be read: the rule answers "unreadable", never "fits". */
const NO_FACTS: CapacityFacts = { pieceCaps: false, pieces: null };

/**
 * The rule's answer for each of today's answers, in order. Every one today allowed counts as a new
 * piece for the next (owing its full cost), so two answers in one call never share the same room.
 * `previous` is the pressure state kept in memory; the last one comes back for the next call.
 */
export function observeSlotAnswers(
  rule: CapacityRule,
  input: {
    readonly facts: CapacityFacts | null;
    readonly today: ReadonlyArray<SlotAnswer>;
    readonly previous: PressureState;
    readonly nowMs: number;
    /** The capacity kind of every ask in this call (`kindOfRole`); absent or unknown: a writer. */
    readonly kind?: string | undefined;
  },
): { readonly decisions: ReadonlyArray<CapacityDecision>; readonly pressure: PressureState } {
  const kind = input.kind ?? rule.unknownKinds.other;
  const facts = input.facts ?? NO_FACTS;
  // A copy that grows by each allow; `null` (unread) stays unread.
  const pieces: Array<CapacityPiece> | null = Array.isArray(facts.pieces)
    ? [...facts.pieces]
    : null;
  let pressure = input.previous;
  const decisions: Array<CapacityDecision> = [];
  for (const today of input.today) {
    const decision = readOnlyGate(
      facts,
      capacityDecision(rule, {
        facts: { ...facts, pieces: pieces === null ? null : [...pieces] },
        ask: { kind },
        previous: pressure,
        nowMs: input.nowMs,
      }),
    );
    decisions.push(decision);
    pressure = decision.pressure;
    if (today === "allow" && pieces !== null) pieces.push({ kind, demandMb: null });
  }
  return { decisions, pressure };
}

const wholeMb = (mb: number | null) => (mb === null ? null : Math.round(mb));
const countMb = (mb: number | null) => (mb === null ? null : Math.max(0, Math.round(mb)));

/** One observation for `wait_list` and the log. */
export function slotRuleObservation(input: {
  readonly at: string;
  readonly today: SlotAnswer;
  readonly decision: CapacityDecision;
  readonly pieces: number | null;
  readonly readings: SlotReadings;
}): SlotRuleObservation {
  const { decision } = input;
  return {
    at: input.at,
    today: input.today,
    rule: decision.admit ? "allow" : "refuse",
    reason: decision.reason,
    level: decision.level,
    freeMb: wholeMb(decision.freeMb),
    marginMb: countMb(decision.marginMb),
    owedMb: countMb(decision.owedMb),
    costMb: Math.max(0, Math.round(decision.costMb)),
    pieces: input.pieces,
    readings: input.readings,
    ...(decision.level === "ok" || decision.signals.length === 0
      ? {}
      : { signals: [...decision.signals] }),
  };
}

export const LIGHT_KIND = "agent-light";
export const WRITER_KIND = "agent-writer";

/**
 * Capacity kind from upstream's `delegate_task` role: research, review and design are light, any
 * other role or none is a writer. The role may lie: a light agent that grows past the light cost,
 * or whose memory cannot be read, counts as a writer (`runningKind`).
 */
export const kindOfRole = (role: string | undefined): string =>
  role === "research" || role === "review" || role === "design" ? LIGHT_KIND : WRITER_KIND;

/** The read-only gate's floor for available memory and for free swap (the fork's machine rule). */
const READ_ONLY_FLOOR_MB = 1024;

/**
 * The read-only gate: a read-only start (`LIGHT_KIND`) the rule refused only for the level
 * ("elevated") starts while available memory and free swap are both at `READ_ONLY_FLOOR_MB` and its
 * cost fits the rule's budget (available less margin, owed and reserved). Writers, unknown kinds,
 * "severe", unreadable readings, a ceiling and no swap keep the rule's answer.
 */
function readOnlyGate(facts: CapacityFacts, decision: CapacityDecision): CapacityDecision {
  if (decision.admit || decision.kind !== LIGHT_KIND || decision.reason !== "elevated") {
    return decision;
  }
  const { freeMb, marginMb, owedMb, reservedMb } = decision;
  if (freeMb === null || marginMb === null || owedMb === null || reservedMb === null) {
    return decision;
  }
  const swap = facts.swap;
  const swapFreeMb =
    typeof swap === "object" &&
    swap !== null &&
    Number.isFinite(swap.freeMb) &&
    Number.isFinite(swap.totalMb) &&
    swap.freeMb <= swap.totalMb
      ? Math.floor(swap.freeMb)
      : 0;
  const availableMb = freeMb + marginMb + owedMb + reservedMb;
  if (swapFreeMb < READ_ONLY_FLOOR_MB || availableMb < READ_ONLY_FLOOR_MB) return decision;
  // At "elevated" the rule stopped before the budget, the only check left for a light agent; its
  // floor was already tried.
  return decision.costMb <= freeMb
    ? { ...decision, admit: true, reason: "read-only" }
    : { ...decision, reason: "budget" };
}

/** T3's scope unit names: `t3code-<name>-<8 hex>.scope` (`process/agentScope.ts`). */
const SCOPE_UNIT = /^t3code-(.+)-[0-9a-f]{8}\.scope$/;

/**
 * The `<name>` part of the scope unit for `name` of capacity `kind`: an agent of
 * `capacity/agent-units.json` gets its kind's tag (`claude-writer`), so the host kit learns each
 * kind from the units alone. Anything else (a terminal, no kind) keeps its plain name: no run.
 */
export function agentUnitName(name: string, kind: string | undefined): string {
  if (kind === undefined || !agentUnits.agents.includes(name)) return name;
  const tag = Object.entries(agentUnits.kinds).find(([, unitKind]) => unitKind === kind)?.[0];
  return tag === undefined ? name : `${name}-${tag}`;
}

/**
 * What a scope unit's name says: `name` is what launched it (`claude`, `terminal`), `kind` the
 * capacity kind of a tagged agent unit (`agentUnitName`), else null (never a learned run). Not a
 * T3 scope unit: null. The host kit's twin is `heavy_facts.agent_unit` (agent-learning.json).
 */
export function readAgentUnit(
  unit: string,
): { readonly name: string; readonly kind: string | null } | null {
  const name = SCOPE_UNIT.exec(unit)?.[1];
  if (name === undefined) return null;
  for (const agent of agentUnits.agents) {
    for (const [tag, kind] of Object.entries(agentUnits.kinds)) {
      if (name === `${agent}-${tag}`) return { name: agent, kind };
    }
  }
  return { name, kind: null };
}

/**
 * The kinds the slot gate gave threads' agents (`AgentScopeShape.markKind`), for the unit names of
 * their scopes (`agentUnitName`). process/agentScope.ts keeps one per service: only an agent's own
 * scope (a thread's, not shared) carries its kind, as a shared one serves threads of any kind.
 */
export function makeAgentUnitKinds() {
  const kindByThread = new Map<string, string>();
  return {
    markKind: (threadId: string, kind: string | undefined): Effect.Effect<void> =>
      Effect.sync(() => {
        if (kind === undefined) kindByThread.delete(threadId);
        else kindByThread.set(threadId, kind);
      }),
    unitName: (name: string, threadId: string | undefined, shared: boolean | undefined): string =>
      agentUnitName(
        name,
        threadId === undefined || shared === true ? undefined : kindByThread.get(threadId),
      ),
  };
}

/**
 * Swap with less free than this (percent of swap) that is also filling trips the fallback, only
 * where the machine's memory PSI is not read (as the rule's swap trend): with PSI, swap that
 * refills after a swapped-out process ended is no pressure, and real pressure shows in the PSI.
 */
const SWAP_FULL_FREE_PERCENT = 10;
/**
 * Whole, calm readings for this long end the fallback; each later calm spell lowers one cost raise
 * (the spell that ends the fallback lowers none).
 */
export const FALLBACK_CALM_MS = 10 * 60 * 1000;
/**
 * And at least this many of them, each `FALLBACK_READING_GAP_MS` after the last one counted, so a
 * clock that jumps forward (suspend and resume, an NTP step) never ends the wait in one reading.
 */
export const FALLBACK_CALM_READINGS = 10;
export const FALLBACK_READING_GAP_MS = 25 * 1000;
/**
 * The swap trend compares a reading with a kept one, replaced by a newer reading only once it is at
 * least this old: a burst of start requests (a reading each) must not hide slow filling by comparing
 * readings a second apart. A reading just after a replacement compares with that newer one.
 */
export const SWAP_TREND_MIN_MS = 25 * 1000;
/** Each kill in the agents' own slices raises the agent costs by this much (design: 25 % per kill). */
const RAISE_PERCENT = 125;
/**
 * Kills that cannot be told apart (no agent slice to read) raise the costs at most this many times:
 * a build box hitting its own cap there raises them by about half at most, and that falls again.
 */
export const UNTOLD_MAX_RAISES = 2;
/** The highest derived agent ceiling (design section 4: min(3 x cores, 64)). */
export const MAX_AGENT_CEILING = 64;
/**
 * Agents counted without a trusted reading (the fallback, the basic tier, cores unread, readings
 * that fail for a while, settings that cannot be read): the old fixed ten, which an 8 GB machine
 * carries. With readings the rule's `ceilings.agent` is a safety stop only, too high to
 * count against blind.
 */
export const UNREAD_AGENT_CEILING = 10;
/**
 * Readings that fail for this long (no whole reading since): the gate decides by count alone, up to
 * `UNREAD_AGENT_CEILING`, until a whole reading comes back. Never a wait without end.
 */
export const UNREADABLE_FIXED_MS = 2 * 60 * 1000;

/** Raises past this change nothing: the rule clamps a cost at `learnedBounds.maxPercent` anyway. */
export const maxRaises = (rule: CapacityRule): number =>
  Math.ceil(Math.log(rule.learnedBounds.maxPercent / 100) / Math.log(RAISE_PERCENT / 100));

/**
 * The automatic fallback to the fixed ceilings (owner decision: lift at once, fall back after an
 * OOM kill or swap that fills up). Memory only: a restart starts in it (`FALLBACK_START`). A kill
 * at the own cap of a cgroup beside the agents' path (a container at its `memory.max`) is no
 * machine pressure and does not trip it.
 */
export interface FallbackState {
  readonly on: boolean;
  /** Since when every reading was whole and calm; `null` while not (or not read yet). */
  readonly calmSinceMs: number | null;
  /** Calm readings counted since then (at least `FALLBACK_READING_GAP_MS` apart). */
  readonly calmReadings: number;
  /** When the last calm reading was counted. */
  readonly calmCountedMs: number | null;
  /** The kernel's OOM kill counter last read (`/proc/vmstat`); `null`: none read yet. */
  readonly oomKills: number | null;
  /** The OOM kills of each agents' slice last read (`memory.events`), by cgroup path. */
  readonly agentKills: Readonly<Record<string, number>>;
  /**
   * The OOM counts beside the agents' path read with `oomKills` (`readBesideOoms`), by cgroup path;
   * `{}`: none read then, so the next kill is not told apart.
   */
  readonly besideOoms: Readonly<Record<string, CgroupOoms>>;
  /** The swap free of the reading the trend compares with (MB; `SWAP_TREND_MIN_MS`). */
  readonly swapFreeMb: number | null;
  /** When that reading was taken; `null`: none. */
  readonly swapAtMs: number | null;
  /** The last reading tripped (one spell logs one trip). */
  readonly tripping: boolean;
  /** Agent cost raises in force: one per kill that matters, one less per calm spell. */
  readonly raises: number;
}

export const FALLBACK_START: FallbackState = {
  on: true,
  calmSinceMs: null,
  calmReadings: 0,
  calmCountedMs: null,
  oomKills: null,
  agentKills: {},
  besideOoms: {},
  swapFreeMb: null,
  swapAtMs: null,
  tripping: false,
  raises: 0,
};

export interface FallbackReading {
  /** The kernel's OOM kill counter (`/proc/vmstat`); `null` on a system without one. */
  readonly oomKills: number | null | "unreadable";
  /**
   * The OOM kills of each agents' slice read now (`memory.events`, which counts the kernel's kills of
   * its processes, for the whole machine or a cgroup's cap; not those of a killer that runs as a
   * program, such as earlyoom or systemd-oomd); `null`: no agent slice could be read, so a kill
   * cannot be told apart from one in a build box.
   */
  readonly agentKills: Readonly<Record<string, number>> | null;
  /**
   * The OOM counts of the cgroups beside the agents' path (`readBesideOoms`); `null` or absent: not
   * read, so every new kill counts.
   */
  readonly besideOoms?: Readonly<Record<string, CgroupOoms>> | null;
  readonly swap: CapacityFacts["swap"];
  /**
   * The machine's memory PSI (`CapacityFacts.psi`): read, the swap trend trips nothing. `null`
   * (none), `"unreadable"` or absent: the swap trend counts (the stricter answer).
   */
  readonly psi?: CapacityFacts["psi"];
  readonly nowMs: number;
}

/**
 * Kills beside the agents' path at a cgroup's own cap since `before`: per cgroup read both times, no
 * more than its new OOM events and its new kills (an `oom` event without a kill tells nothing). A
 * machine-wide kill in a cgroup that also hit its own cap in the same span is taken for a cap kill:
 * the pressure level (PSI, available memory) still sees the machine.
 */
function besideCapKills(
  before: Readonly<Record<string, CgroupOoms>>,
  now: Readonly<Record<string, CgroupOoms>>,
): number {
  let kills = 0;
  for (const [path, counts] of Object.entries(now)) {
    const old = before[path];
    if (old === undefined) continue;
    kills += Math.max(0, Math.min(counts.oom - old.oom, counts.kills - old.kills));
  }
  return kills;
}

export type FallbackEvent = "trip" | "recover" | "lower" | null;

/**
 * One fallback reading: a new OOM kill (less those at a cap beside the agents' path) or swap nearly
 * full and filling (without PSI) trips it. Only an agent-slice kill raises costs (an untold kill at most `UNTOLD_MAX_RAISES`). Each calm spell (time and readings)
 * ends it, each later one lowers one raise; an unreadable reading or a clock going back restarts the
 * wait. Swap fills when it fell past `swapFillingMb` since the kept reading (`SWAP_TREND_MIN_MS`).
 */
export function fallbackStep(
  rule: CapacityRule,
  state: FallbackState,
  reading: FallbackReading,
): { readonly state: FallbackState; readonly event: FallbackEvent } {
  const { oomKills: kills, swap, nowMs } = reading;
  const oomKills = typeof kills === "number" ? kills : state.oomKills;
  // Compared over the same span as the kernel counter: kept while that is unread, dropped (nothing
  // told apart next time) when only these are unread.
  const besideOoms = typeof kills === "number" ? (reading.besideOoms ?? {}) : state.besideOoms;
  const killed =
    typeof kills === "number" &&
    state.oomKills !== null &&
    kills - state.oomKills > besideCapKills(state.besideOoms, reading.besideOoms ?? {});
  const agentKills = reading.agentKills ?? state.agentKills;
  const agentKilled = Object.entries(agentKills).some(([slice, count]) => {
    const before = state.agentKills[slice];
    return before !== undefined && count > before;
  });
  const swapRead = typeof swap === "object" && swap !== null && swap.totalMb > 0 ? swap : null;
  const psiRead = typeof reading.psi === "object" && reading.psi !== null;
  const swapFull =
    !psiRead &&
    swapRead !== null &&
    state.swapFreeMb !== null &&
    swapRead.freeMb * 100 < swapRead.totalMb * SWAP_FULL_FREE_PERCENT &&
    state.swapFreeMb - swapRead.freeMb > rule.pressure.swapFillingMb;
  // The reading compared with stays until it is `SWAP_TREND_MIN_MS` old (a clock that went back: now).
  const keepSwap =
    swapRead !== null &&
    state.swapFreeMb !== null &&
    state.swapAtMs !== null &&
    nowMs >= state.swapAtMs &&
    nowMs - state.swapAtMs < SWAP_TREND_MIN_MS;
  // A fall that trips it is acted on: the next trend starts from this reading (never counted twice).
  const keep = keepSwap && !swapFull;
  const swapFreeMb = keep ? state.swapFreeMb : swapRead === null ? null : swapRead.freeMb;
  const swapAtMs = keep ? state.swapAtMs : swapRead === null ? null : nowMs;
  const base = { oomKills, agentKills, besideOoms, swapFreeMb, swapAtMs };
  if (killed || agentKilled || swapFull) {
    const raised = agentKilled
      ? state.raises + 1
      : killed && reading.agentKills === null && state.raises < UNTOLD_MAX_RAISES
        ? state.raises + 1
        : state.raises;
    const news = killed || agentKilled || !state.tripping;
    return {
      state: {
        ...base,
        on: true,
        calmSinceMs: null,
        calmReadings: 0,
        calmCountedMs: null,
        tripping: true,
        raises: Math.min(raised, maxRaises(rule)),
      },
      event: news ? "trip" : null,
    };
  }
  if (kills === "unreadable" || swap === "unreadable") {
    return {
      state: { ...state, ...base, calmSinceMs: null, calmReadings: 0, calmCountedMs: null },
      event: null,
    };
  }
  const restart = state.calmSinceMs === null || nowMs < state.calmSinceMs;
  const since = restart ? nowMs : state.calmSinceMs!;
  const counts =
    restart ||
    state.calmCountedMs === null ||
    nowMs - state.calmCountedMs >= FALLBACK_READING_GAP_MS;
  const calmReadings = restart ? 1 : state.calmReadings + (counts ? 1 : 0);
  const calmCountedMs = counts ? nowMs : state.calmCountedMs;
  const done =
    nowMs - since >= FALLBACK_CALM_MS &&
    calmReadings >= FALLBACK_CALM_READINGS &&
    (state.on || state.raises > 0);
  if (done) {
    return {
      state: {
        ...base,
        on: false,
        calmSinceMs: nowMs,
        calmReadings: 1,
        calmCountedMs: nowMs,
        tripping: false,
        // The calm spell that ends the fallback keeps the raises: only a later one lowers one, so
        // kills about 11 minutes apart keep their raise (each would else lift it again).
        raises: state.on ? state.raises : Math.max(0, state.raises - 1),
      },
      event: state.on ? "recover" : "lower",
    };
  }
  return {
    state: { ...state, ...base, calmSinceMs: since, calmReadings, calmCountedMs, tripping: false },
    event: null,
  };
}

/** Finished runs kept per kind, newest last (more than a busy day's; heavy keeps as many). */
export const AGENT_PEAK_RUNS = 200;
/**
 * A learned cost looks back on the runs that ended in the last 24 hours only, so one old spike stops
 * pricing agents after a day; with no run in that window a kind costs its start cost.
 */
export const AGENT_PEAK_WINDOW_MS = 24 * 60 * 60 * 1000;
/**
 * Finished runs of a kind in the window before its learned cost may go below the start cost (few runs
 * only raise it). `learnedBounds.minPercent` is the floor.
 */
export const AGENT_RUNS_TO_LOWER = 10;
/**
 * p95: the highest 5 % of the window's runs are left out, at least one (a single run never sets a
 * cost). Not the median: about one writer in ten spikes, and the cost must hold those.
 */
const PEAK_OUTLIER_PERCENT = 5;
/** A learned cost is the highest peak left plus this much (heavy's x 1.15)... */
const PEAK_HEADROOM_PERCENT = 115;
/** ...rounded up to this many MB. */
const PEAK_ROUND_MB = 128;

/** One finished run: its highest memory demand (anon + shmem + swap, MB) and when it ended (epoch ms). */
export interface AgentRun {
  readonly mb: number;
  readonly atMs: number;
}

/**
 * Each kind's last finished runs, newest last, at most `AGENT_PEAK_RUNS` each. The server keeps them
 * in its state folder (`agent-peaks.json`, written with `encodeAgentPeaks`), so a restart goes on from
 * the costs learned before it.
 */
export type AgentPeaks = Readonly<Record<string, ReadonlyArray<AgentRun>>>;

/**
 * `peaks` with one more finished run of `kind` that ended at `atMs`. A peak that is not a reading of a
 * run (not finite, negative or zero: an agent always uses memory) or a run with no time (an old file's
 * bare number) changes nothing and is no run, so it never counts toward `AGENT_RUNS_TO_LOWER`.
 */
export function recordAgentPeak(
  peaks: AgentPeaks,
  kind: string,
  peakMb: unknown,
  atMs: unknown,
): AgentPeaks {
  if (!isFiniteNumber(peakMb) || peakMb <= 0 || !isFiniteNumber(atMs)) return peaks;
  const run: AgentRun = { mb: Math.ceil(peakMb), atMs: Math.floor(atMs) };
  return { ...peaks, [kind]: [...(peaks[kind] ?? []), run].slice(-AGENT_PEAK_RUNS) };
}

/**
 * The peaks of `kind`'s runs that ended less than `AGENT_PEAK_WINDOW_MS` from `nowMs`, either way (a
 * clock that went back a little keeps the runs it now sees ahead; further is no run). No clock: none.
 */
function recentAgentPeaks(
  peaks: AgentPeaks,
  kind: string,
  nowMs: number | undefined,
): ReadonlyArray<number> {
  if (!isFiniteNumber(nowMs)) return [];
  return (peaks[kind] ?? [])
    .filter((run) => Math.abs(nowMs - run.atMs) < AGENT_PEAK_WINDOW_MS)
    .map((run) => run.mb);
}

/**
 * The version of the agent peaks file this server writes and reads. Version 1 kept bare MB with no
 * time: those runs count as old (no runs, the start cost).
 */
const AGENT_PEAKS_FILE_VERSION = 2;

/** The text of the agent peaks file for `peaks` (the server writes it after every learned run). */
export function encodeAgentPeaks(peaks: AgentPeaks): string {
  return `${JSON.stringify({ version: AGENT_PEAKS_FILE_VERSION, peaks }, null, 2)}\n`;
}

/** What an agent peaks file holds; `newer`: a newer server wrote it, so it is left as it is. */
export interface AgentPeaksRead {
  readonly peaks: AgentPeaks;
  readonly newer: boolean;
}

/**
 * The runs a file holds for `rule`'s agent kinds, each through `recordAgentPeak` again (bad runs and
 * runs with no time dropped, the last `AGENT_PEAK_RUNS` kept). Unparsable, another version or shape
 * (version 1's untimed runs too): no runs. A higher version (a newer server's, after a downgrade) is
 * no runs too and `newer`: never overwrite.
 */
export function decodeAgentPeaks(rule: CapacityRule, text: string): AgentPeaksRead {
  const none = (newer: boolean): AgentPeaksRead => ({ peaks: {}, newer });
  const value = parseJson(text);
  if (typeof value !== "object" || value === null) return none(false);
  const file = value as { readonly version?: unknown; readonly peaks?: unknown };
  if (isNewerVersion(file.version)) return none(true);
  if (file.version !== AGENT_PEAKS_FILE_VERSION) return none(false);
  if (typeof file.peaks !== "object" || file.peaks === null || Array.isArray(file.peaks)) {
    return none(false);
  }
  const stored = file.peaks as Readonly<Record<string, unknown>>;
  let peaks: AgentPeaks = {};
  for (const [kind, spec] of Object.entries(rule.kinds)) {
    const runs = Object.hasOwn(stored, kind) ? stored[kind] : undefined;
    if (spec.group !== "agent" || !Array.isArray(runs)) continue;
    for (const run of runs) {
      if (typeof run !== "object" || run === null) continue;
      const { mb, atMs } = run as { readonly mb?: unknown; readonly atMs?: unknown };
      peaks = recordAgentPeak(peaks, kind, mb, atMs);
    }
  }
  return { peaks, newer: false };
}

/**
 * A newer server wrote this agent peaks file (a higher version), so it is left as it is. The server
 * reads it again before each write, so a newer server's file written after this one started is
 * never written over either (up to the moment between that read and the write).
 */
export function isNewerAgentPeaksFile(text: string): boolean {
  const value = parseJson(text);
  return (
    typeof value === "object" &&
    value !== null &&
    isNewerVersion((value as { readonly version?: unknown }).version)
  );
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

function isNewerVersion(version: unknown): boolean {
  return (
    typeof version === "number" && Number.isInteger(version) && version > AGENT_PEAKS_FILE_VERSION
  );
}

/**
 * A kind's cost before raises: the p95 of its runs of the last 24 hours (highest 5 % left out, at least
 * one) x 1.15, up to 128 MB, within `learnedBounds`. Below `AGENT_RUNS_TO_LOWER` runs in the window the
 * start cost is the floor. No run in the window (or no clock): the start cost, never an old highest.
 */
export function learnedAgentMb(
  rule: CapacityRule,
  peaks: AgentPeaks,
  kind: string,
  nowMs: number | undefined,
): number {
  const startMb = rule.kinds[kind]!.startMb;
  const runs = recentAgentPeaks(peaks, kind, nowMs);
  const leftOut = Math.max(1, Math.floor((runs.length * PEAK_OUTLIER_PERCENT) / 100));
  const peak = [...runs].sort((a, b) => b - a)[leftOut];
  if (peak === undefined) return startMb;
  const learned = Math.ceil((peak * PEAK_HEADROOM_PERCENT) / (100 * PEAK_ROUND_MB)) * PEAK_ROUND_MB;
  const { minPercent, maxPercent } = rule.learnedBounds;
  const floorMb =
    runs.length >= AGENT_RUNS_TO_LOWER ? Math.ceil((startMb * minPercent) / 100) : startMb;
  const maxMb = Math.floor((startMb * maxPercent) / 100);
  // `!(learned > floorMb)`: a learned cost that is not a number (NaN) never lowers one.
  return Math.min(maxMb, !(learned > floorMb) ? floorMb : learned);
}

/**
 * Whether a run too short to show what its kind needs (a failed start), ending at `nowMs`, counts:
 * only when it used more than the kind's cost, and never when counting it would lower that cost.
 */
export function shortAgentRunCounts(
  rule: CapacityRule,
  peaks: AgentPeaks,
  kind: string,
  peakMb: number,
  nowMs: number,
): boolean {
  const beforeMb = learnedAgentMb(rule, peaks, kind, nowMs);
  return (
    peakMb > beforeMb &&
    learnedAgentMb(rule, recordAgentPeak(peaks, kind, peakMb, nowMs), kind, nowMs) >= beforeMb
  );
}

/**
 * Fork: the host kit's learned cost per start of each agent kind (`heavy facts --kind K`'s
 * `memory.costMb`), where a kit answered. The kit reads every agent scope at every ask; the server
 * reads an agent's memory only at its own readings and misses its peaks, so the kit's is the better
 * number. Only the agents' price: heavy's jobs, other agents and reservations stay counted in the kit.
 */
export type KitAgentCosts = Readonly<Record<string, number>>;

/**
 * An agent kind's cost per start before raises: the kit's learned cost where it gives a whole one
 * above 0 (held to the rule's `learnedBounds`, as any learned cost), else the server's own
 * (`learnedAgentMb`).
 */
export function agentCostMb(
  rule: CapacityRule,
  peaks: AgentPeaks,
  kind: string,
  nowMs: number | undefined,
  kitCosts?: KitAgentCosts,
): number {
  const kit = kitCosts !== undefined && Object.hasOwn(kitCosts, kind) ? kitCosts[kind] : undefined;
  if (kit === undefined || !Number.isSafeInteger(kit) || kit <= 0) {
    return learnedAgentMb(rule, peaks, kind, nowMs);
  }
  const startMb = rule.kinds[kind]!.startMb;
  const { minPercent, maxPercent } = rule.learnedBounds;
  return Math.min(
    Math.max(kit, Math.ceil((startMb * minPercent) / 100)),
    Math.floor((startMb * maxPercent) / 100),
  );
}

/**
 * The agent costs after `raises` raises at `nowMs`: each kind's cost per start (`agentCostMb`: the
 * kit's where it gives one, else learned from its runs of the last 24 hours, `peaks`; none: the rule
 * file's start cost), raised 25 % per raise (the rule clamps them at its `learnedBounds`). No cost
 * lives in code.
 */
export function enforceCosts(
  rule: CapacityRule,
  raises: number,
  peaks: AgentPeaks = {},
  nowMs?: number,
  kitCosts?: KitAgentCosts,
): CapacityLearned {
  const factor = (RAISE_PERCENT / 100) ** Math.min(Math.max(0, raises), maxRaises(rule));
  const raised = (kind: string) => ({
    mb: Math.ceil(agentCostMb(rule, peaks, kind, nowMs, kitCosts) * factor),
  });
  return { [LIGHT_KIND]: raised(LIGHT_KIND), [WRITER_KIND]: raised(WRITER_KIND) };
}

/**
 * Where the gate can see what it needs to lift the ceilings: `full` is Linux with cgroup v2, agents
 * in their own scopes and the kernel's OOM kill counter. Anywhere else (`basic`: macOS, Windows,
 * Linux without systemd or cgroup v2) the fixed `UNREAD_AGENT_CEILING` always applies (design:
 * "ceilings stay at today's numbers").
 */
export type EnforceTier = "full" | "basic";

/**
 * Derived: agents min(3 x cores, 64) on the full tier out of the fallback. In the fallback, on the
 * basic tier and when the cores cannot be read: `UNREAD_AGENT_CEILING`, never above the derived one.
 * Jobs: the rule's safety stop.
 */
export function enforceCeilings(
  rule: CapacityRule,
  cpuCores: unknown,
  fallback: boolean,
  tier: EnforceTier,
): CapacityPerGroup {
  const derived =
    typeof cpuCores === "number" && cpuCores >= 1
      ? Math.min(Math.floor(3 * cpuCores), MAX_AGENT_CEILING)
      : UNREAD_AGENT_CEILING;
  return {
    agent: fallback || tier === "basic" ? Math.min(UNREAD_AGENT_CEILING, derived) : derived,
    job: rule.ceilings.job,
  };
}

/**
 * The kind a running agent counts as. Its memory unread: a writer whatever its role (growth that
 * cannot be seen is never cheap). A light agent that uses more than a light agent costs (clamped as
 * the rule clamps that cost) is a writer: a kind lie, or it grew.
 */
export function runningKind(
  rule: CapacityRule,
  kind: string,
  demandMb: number | null,
  learned: CapacityLearned,
): string {
  if (demandMb === null) return WRITER_KIND;
  if (kind !== LIGHT_KIND) return kind;
  const start = rule.kinds[LIGHT_KIND]!.startMb;
  const light = Math.min(
    learned[LIGHT_KIND]?.mb ?? start,
    Math.floor((start * rule.learnedBounds.maxPercent) / 100),
  );
  return demandMb > light ? WRITER_KIND : kind;
}

/** The gate's rule state, memory only; a restart starts at `ENFORCE_START`. */
export interface EnforceState {
  /**
   * After a restart the level starts "elevated" and waits for calm readings (design section 6): the
   * rule never says "ok" before it has seen the machine calm for a while.
   */
  readonly pressure: PressureState;
  readonly fallback: FallbackState;
  /** Since when no reading was whole; `null` while they are. */
  readonly unreadSinceMs: number | null;
  /** The level was "ok" once since the start: before, an "elevated" refusal says it just started. */
  readonly settled: boolean;
  /**
   * The level is "elevated" because a reading could not be read (slow, failed, partly unread), not
   * because pressure was seen: calm then needs available memory above the margin only, as after a
   * start, so one bad reading never keeps the gate elevated until 150 % of the margin is free. A
   * whole reading that is elevated or severe by itself clears it.
   */
  readonly afterUnread: boolean;
  /** When the swap free kept in `pressure` was read (`SWAP_TREND_MIN_MS`); `null`: none. */
  readonly swapAtMs: number | null;
}

export const ENFORCE_START: EnforceState = {
  pressure: OBSERVE_START_PRESSURE,
  fallback: FALLBACK_START,
  unreadSinceMs: null,
  settled: false,
  afterUnread: false,
  swapAtMs: null,
};

/**
 * The rule a level steps by. Until the level was "ok" once since the start, calm needs available
 * memory only above the margin (not the 150 % that guards a step down from real pressure): the
 * start's "elevated" is a wait, not pressure seen, so a host that sits just above its margin with
 * no stall lifts too. PSI and the swap trend still have to be calm.
 */
function levelRule(rule: CapacityRule, settled: boolean): CapacityRule {
  if (settled) return rule;
  const { pressure } = rule;
  return {
    ...rule,
    pressure: {
      ...pressure,
      calm: {
        ...pressure.calm,
        availableAtLeastMarginPercent: pressure.elevated.availableBelowMarginPercent,
      },
    },
  };
}

export interface EnforceReading extends Omit<FallbackReading, "swap" | "psi"> {
  /** The machine as read now (pieces not needed here); `null`: nothing could be read. */
  readonly facts: CapacityFacts | null;
}

/**
 * One reading of the machine (a decision's, or the gate's timer): steps the level, the fallback and
 * the unread time. `previous` is the level before it, for the decisions on this same reading (the
 * rule steps the level from it again, to the same answer, so a reading is never its own trend).
 */
export function enforceStep(
  rule: CapacityRule,
  state: EnforceState,
  reading: EnforceReading,
): {
  readonly state: EnforceState;
  readonly previous: PressureState;
  /** Whether the level was "ok" once before this reading (the "starting" refusal). */
  readonly settledBefore: boolean;
  /** Whether calm needs the full 150 % bar for the decisions on this reading (`levelRule`). */
  readonly strictBefore: boolean;
  readonly event: FallbackEvent;
} {
  const strictBefore = state.settled && !state.afterUnread;
  // The machine alone: whether it reads whole, and its level (the pieces are the decision's).
  const machine = reading.facts === null ? NO_FACTS : { ...reading.facts, pieces: [] };
  const stepped = capacityLevel(levelRule(rule, strictBefore), {
    facts: machine,
    previous: state.pressure,
    nowMs: reading.nowMs,
  });
  const whole = stepped.marginMb !== null;
  // The swap trend compares with a kept reading, replaced once it is `SWAP_TREND_MIN_MS` old: a
  // burst of asks keeps the older swap free in the state (a clock that went back takes the new one).
  // A read that starts an elevated row takes its own: the second read must see swap fill again.
  const keepSwap =
    whole &&
    stepped.pressure.elevatedSeenMs !== reading.nowMs &&
    typeof state.pressure.swapFreeMb === "number" &&
    typeof stepped.pressure.swapFreeMb === "number" &&
    state.swapAtMs !== null &&
    reading.nowMs >= state.swapAtMs &&
    reading.nowMs - state.swapAtMs < SWAP_TREND_MIN_MS;
  const level = keepSwap
    ? { ...stepped, pressure: { ...stepped.pressure, swapFreeMb: state.pressure.swapFreeMb } }
    : stepped;
  const swapAtMs = keepSwap
    ? state.swapAtMs
    : typeof stepped.pressure.swapFreeMb === "number"
      ? reading.nowMs
      : null;
  // Pressure seen by itself in what was read (no hold-down; the parts that could not be read left
  // out) ends the lenient bar of `afterUnread`. A reading with a part unread starts it only from
  // "ok": while the level is up from pressure seen, an unread reading keeps the full 150 % bar.
  const unread = (value: unknown) => (value === "unreadable" ? null : value);
  const partUnread =
    machine.psi === "unreadable" ||
    machine.boxPsi === "unreadable" ||
    machine.swap === "unreadable" ||
    machine.osLevel === "unreadable";
  const raw = whole
    ? capacityLevel(rule, {
        facts: {
          ...machine,
          psi: unread(machine.psi),
          boxPsi: unread(machine.boxPsi),
          swap: unread(machine.swap),
          osLevel: unread(machine.osLevel),
        } as CapacityFacts,
        // "ok" before: the level of this reading alone, with the swap trend the state knows.
        previous: { level: "ok", calmSinceMs: null, swapFreeMb: state.pressure.swapFreeMb ?? null },
      }).level
    : null;
  const afterUnread =
    raw !== null && raw !== "ok"
      ? false
      : !whole || partUnread
        ? state.afterUnread || state.pressure.level === "ok"
        : level.level === "ok"
          ? false
          : state.afterUnread;
  const step = fallbackStep(rule, state.fallback, {
    oomKills: reading.oomKills,
    agentKills: reading.agentKills,
    besideOoms: reading.besideOoms ?? null,
    swap: whole ? reading.facts!.swap : "unreadable",
    psi: whole ? reading.facts!.psi : "unreadable",
    nowMs: reading.nowMs,
  });
  return {
    state: {
      pressure: level.pressure,
      fallback: step.state,
      unreadSinceMs: whole ? null : (state.unreadSinceMs ?? reading.nowMs),
      settled: state.settled || level.level === "ok",
      afterUnread,
      swapAtMs,
    },
    previous: state.pressure,
    settledBefore: state.settled,
    strictBefore,
    event: step.event,
  };
}

/**
 * How long a new agent counts as `starting`: it owes its cost less its use, outside the amount all
 * agents share (capacity/README.md). The kit's `AGENT_SETTLE_SECONDS` is the same time.
 */
export const AGENT_SETTLE_MS = 10 * 60 * 1000;

/** Readings failed for `UNREADABLE_FIXED_MS`: decide by count alone (fixed ceilings). */
export const unreadFixed = (state: EnforceState, nowMs: number): boolean =>
  state.unreadSinceMs !== null && nowMs - state.unreadSinceMs >= UNREADABLE_FIXED_MS;

export interface EnforceInput {
  /** The machine as read for this decision (its `pieces` are set here); `null`: unread. */
  readonly facts: CapacityFacts | null;
  readonly tier: EnforceTier;
  /**
   * Agents that show a run: their kind and memory demand now (`null`: unread). `starting`:
   * it runs for less than `AGENT_SETTLE_MS`, read or not.
   */
  readonly running: ReadonlyArray<{
    readonly kind: string;
    readonly demandMb: number | null;
    readonly starting?: boolean;
  }>;
  /**
   * Kinds of the agents allowed but not running yet (starts, held slots, wake-ups, waiters ahead):
   * each owes its full cost from the second it was allowed (the owed term).
   */
  readonly starting: ReadonlyArray<string>;
  readonly ask: string;
  /** The state after this reading (`enforceStep`). */
  readonly state: EnforceState;
  /** The level before this reading (`enforceStep`'s `previous`). */
  readonly previous: PressureState;
  /** `enforceStep`'s `settledBefore`. */
  readonly settledBefore: boolean;
  /** `enforceStep`'s `strictBefore` (absent: `settledBefore`). */
  readonly strictBefore?: boolean;
  readonly nowMs: number;
  /** The peaks of finished runs the costs are learned from (absent: the rule's start costs). */
  readonly peaks?: AgentPeaks;
  /** The host kit's learned agent costs, which replace those of `peaks` (`agentCostMb`). */
  readonly kitCosts?: KitAgentCosts;
  /** What the kit measured all agents to grow together, in its mode `real` (`CapacityRule`). */
  readonly agentGrowth?: ReadonlyArray<AgentGrowthPoint>;
  /** The same, by how many of them were `starting`. */
  readonly startGrowth?: ReadonlyArray<AgentGrowthPoint>;
}

/**
 * The rule's answer for one more agent of kind `ask`. A `starting` agent owes its cost less
 * its use outside what all agents share (unread: all of it), or joins them by `startGrowth`; an older unread one counts as using a
 * light start. After `UNREADABLE_FIXED_MS` unreadable, fixed ceilings count alone.
 */
export function enforceDecision(rule: CapacityRule, input: EnforceInput): CapacityDecision {
  const learned = enforceCosts(
    rule,
    input.state.fallback.raises,
    input.peaks,
    input.nowMs,
    input.kitCosts,
  );
  const inUseMb = rule.kinds[LIGHT_KIND]!.startMb;
  const pieces: Array<CapacityPiece> = [
    ...input.running.map((piece): CapacityPiece => {
      const kind = runningKind(rule, piece.kind, piece.demandMb, learned);
      return {
        kind,
        demandMb: piece.demandMb ?? (piece.starting === true ? null : inUseMb),
        starting: piece.starting === true,
      };
    }),
    ...input.starting.map((kind) => ({ kind, demandMb: null, starting: true })),
  ];
  const facts = input.facts;
  const ceilings = enforceCeilings(rule, facts?.cpuCores, input.state.fallback.on, input.tier);
  const decision = readOnlyGate(
    facts ?? NO_FACTS,
    capacityDecision(
      {
        ...levelRule(rule, input.strictBefore ?? input.settledBefore),
        ceilings,
        ...(input.agentGrowth === undefined ? {} : { agentGrowth: input.agentGrowth }),
        ...(input.startGrowth === undefined ? {} : { startGrowth: input.startGrowth }),
      },
      {
        facts: facts === null ? NO_FACTS : { ...facts, pieces },
        ask: { kind: input.ask },
        learned,
        previous: input.previous,
        nowMs: input.nowMs,
      },
    ),
  );
  if (decision.reason !== "unreadable") return decision;
  // Nothing whole to read: counted agents only, against the floor and then the fixed ceiling.
  const counted = pieces.length;
  if (counted < rule.floors.agent) return { ...decision, admit: true, reason: "floor" };
  if (!unreadFixed(input.state, input.nowMs)) return decision;
  return counted < UNREAD_AGENT_CEILING
    ? { ...decision, admit: true }
    : { ...decision, reason: "ceiling" };
}
