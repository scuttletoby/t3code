/**
 * Fork: the capacity rule of dynamic slots. One budget per machine; pure (no I/O, no clock). Numbers:
 * `capacity/capacity-rule.json`; every evaluator passes `capacity/capacity-vectors.json` (README.md
 * beside them). `...Mb` is whole MB (1048576 bytes), `...CentiCores` hundredths of a core.
 */
import { capacityFormatErrors, isFiniteNumber, isPlainObject } from "./capacityFormat.ts";
import {
  type CapacityLevel,
  type CapacityPsi,
  nextPressure,
  type PressureReadings,
  type PressureRule,
  type PressureState,
  rawLevel,
  readPsi,
} from "./capacityPressure.ts";
import ruleJson from "./capacity/capacity-rule.json" with { type: "json" };

export type { CapacityLevel, CapacityPsi, PressureState } from "./capacityPressure.ts";
export type CapacityGroup = "agent" | "job";
export type CapacityReason =
  | "fits"
  | "floor"
  | "unreadable"
  | "ceiling"
  | "severe"
  | "elevated"
  | "cores"
  | "budget"
  /** Admitted by the slot gate's read-only gate (`slotObserve.ts`), never by this rule. */
  | "read-only";

export interface CapacityKindSpec {
  readonly group: CapacityGroup;
  readonly startMb: number;
  readonly startCentiCores: number;
  /** An agent's usual use (measured): what it owes beside its demand (README.md "The rule"). */
  readonly usualMb?: number;
  /** The cost is `startMb` plus the size the piece declares (a test server's heap). */
  readonly plusDeclared?: boolean;
  readonly declaredFallbackMb?: number;
}

export type CapacityPerGroup = { readonly agent: number; readonly job: number };

/** `agents` running agents grew `mb` together; both rise from point to point. */
export interface AgentGrowthPoint {
  readonly agents: number;
  readonly mb: number;
}

export interface CapacityRule {
  readonly format: "capacity-rule/1";
  readonly margin: {
    readonly minMb: number;
    readonly totalPercent: number;
    readonly noSwapOrNoCapsPercent: number;
  };
  readonly readingBounds: {
    readonly minTotalMb: number;
    readonly maxTotalMb: number;
    readonly maxCpuCores: number;
  };
  readonly kinds: Readonly<Record<string, CapacityKindSpec>>;
  readonly unknownKinds: {
    readonly jobPrefix: string;
    readonly job: string;
    readonly other: string;
  };
  readonly learnedBounds: { readonly minPercent: number; readonly maxPercent: number };
  readonly jobCoresPercent: number;
  readonly floors: CapacityPerGroup;
  /** A safety stop for a broken reading, not a limit (README.md "Ceilings"). */
  readonly ceilings: CapacityPerGroup;
  readonly pressure: PressureRule;
  /** Machine opt-in. Absent on the server observer. */
  readonly growthBlocks?: boolean;
  /**
   * What this machine's agents were measured to grow together, by how many ran (the host kit's
   * `heavy.capacity.mode` `real`): one amount for all of them, in place of `growthRoom` and usual
   * use (`agentGrowthMb`). Absent: today's rule.
   */
  readonly agentGrowth?: ReadonlyArray<AgentGrowthPoint>;
  /**
   * The same, by how many of them were `starting` (`agents` counts those), read only beside
   * `agentGrowth`. Absent: a starting agent owes its whole debt.
   */
  readonly startGrowth?: ReadonlyArray<AgentGrowthPoint>;
  /** What live agents are still likely to grow, counted in owed (README.md "The rule"). */
  readonly growthRoom: {
    readonly trialCapMb: number;
    readonly keptGrowths: number;
    readonly agentsPerKeptGrowth: number;
  };
  /** The CPU brake for one more start; read by the host kit's evaluator only (README.md "CPU brake"), not by this one. */
  readonly cpu?: {
    readonly pressureSomeAvg10Pct: number;
    readonly pressureSomeAvg60Pct?: number;
    readonly loadPerCorePercent: number;
  };
}

/** The rule from parsed JSON, or the reasons it cannot be used (shape, then cross-references). */
export function parseCapacityRule(
  value: unknown,
):
  | { readonly ok: true; readonly rule: CapacityRule }
  | { readonly ok: false; readonly errors: ReadonlyArray<string> } {
  const errors = [...capacityFormatErrors(value, "rule")];
  if (errors.length > 0) return { ok: false, errors };
  const parsed = value as CapacityRule;
  // Notes (`//` keys) are skipped by the format check; they are never kinds.
  const rule: CapacityRule = {
    ...parsed,
    kinds: Object.fromEntries(
      Object.entries(parsed.kinds).filter(([name]) => !name.startsWith("//")),
    ),
  };
  const needKind = (name: string, group: CapacityGroup, where: string) => {
    if (rule.kinds[name]?.group !== group)
      errors.push(`rule.${where}: "${name}" is not a ${group} kind`);
  };
  needKind(rule.unknownKinds.job, "job", "unknownKinds.job");
  needKind(rule.unknownKinds.other, "agent", "unknownKinds.other");
  for (const [name, spec] of Object.entries(rule.kinds)) {
    if (spec.startMb < 1) errors.push(`rule.kinds.${name}.startMb: must be at least 1`);
  }
  if (rule.learnedBounds.minPercent > rule.learnedBounds.maxPercent) {
    errors.push("rule.learnedBounds: minPercent is above maxPercent");
  }
  if (rule.readingBounds.minTotalMb > rule.readingBounds.maxTotalMb) {
    errors.push("rule.readingBounds: minTotalMb is above maxTotalMb");
  }
  if (rule.growthRoom.agentsPerKeptGrowth < 1) {
    errors.push("rule.growthRoom.agentsPerKeptGrowth: must be at least 1");
  }
  return errors.length > 0 ? { ok: false, errors } : { ok: true, rule };
}

const shipped = parseCapacityRule(ruleJson);
if (!shipped.ok) throw new Error(`capacity-rule.json: ${shipped.errors.join("; ")}`);
/** The rule this build ships (checked when the module loads). */
export const CAPACITY_RULE: CapacityRule = shipped.rule;

/**
 * A live piece. `demandMb`: anon + shmem + swap now; `null` while not measured (owes its full cost).
 * `unlearned`: its kind's start cost, never a learned one (another user's agent: this user's runs
 * are no evidence about it).
 */
export interface CapacityPiece {
  readonly kind: string;
  readonly demandMb: number | null;
  readonly declaredMb?: number;
  readonly unlearned?: boolean;
  /**
   * An agent younger than its reader's settle window (`AGENT_SETTLE_MS`): it owes its cost less its
   * use outside what all agents share (`agentGrowth`, or the kept growths), unless `startGrowth`
   * says what starting ones were measured to grow.
   */
  readonly starting?: boolean;
  /** Seconds it has run (absent: just started, or the age is not known). Not used by the rule. */
  readonly runSeconds?: number;
  /**
   * A job's: what its reader measured it can still grow at its age; it owes at most that,
   * never more than its debt. Absent or not a number from 0 to the machine's total: its whole debt.
   */
  readonly owesMb?: number;
}

/**
 * MB held for a folder or a name; `useMb` is what the holder uses now (`null`: unknown, holds all),
 * `owedMb` what live pieces working in it still owe at their full cost (not held twice).
 */
export interface CapacityReservation {
  readonly mb: number;
  readonly useMb: number | null;
  readonly owedMb?: number;
}

/**
 * What the machine said. A missing or broken `totalMb`, `availableMb`, `cpuCores` or `pieces` means
 * nothing can be admitted ("unreadable"). `swap`/`psi`/`boxPsi`/`osLevel`: `null` or absent when there
 * is none, `"unreadable"` when there is one that could not be read (level at least "elevated").
 */
export interface CapacityFacts {
  readonly totalMb?: number | null;
  readonly availableMb?: number | null;
  readonly cpuCores?: number | null;
  /** Each piece runs under its own memory cap (full tier). Without it the margin is wider. */
  readonly pieceCaps: boolean;
  readonly swap?: { readonly totalMb: number; readonly freeMb: number } | null | "unreadable";
  /** The machine's memory PSI (`/proc/pressure/memory`). */
  readonly psi?: CapacityPsi | null | "unreadable";
  /** The memory PSI of the box (cgroup, slice) the asked piece goes into; absent without boxes. */
  readonly boxPsi?: CapacityPsi | null | "unreadable";
  /**
   * The memory PSI of a cgroup that sits at its own memory limit; the machine's PSI counts
   * without it, but for the severe line. Absent, `null` or broken: no discount.
   */
  readonly capPsi?: CapacityPsi | null | "unreadable";
  /** Sample time when capPsi came from a descendant and this box had room. */
  readonly boxCapAtMs?: number | null;
  /** True only for a job-group sample with no running job and a verified empty slice. */
  readonly idleJobBox?: boolean;
  readonly osLevel?: CapacityLevel | null | "unreadable";
  readonly pieces?: ReadonlyArray<CapacityPiece> | null;
  readonly reservations?: ReadonlyArray<CapacityReservation> | null;
}

/** Learned costs by kind (later PR). Clamped to the rule's bounds around the start cost. */
export type CapacityLearned = Readonly<
  Record<string, { readonly mb: number; readonly centiCores?: number }>
>;

interface Readings extends PressureReadings {
  readonly totalMb: number;
  readonly centiCores: number;
  readonly pieces: ReadonlyArray<{
    readonly kind: string;
    readonly demandMb: number;
    /** No reading that can be trusted (just started): in no measurement of the agents' growth. */
    readonly unread: boolean;
    readonly declaredMb: unknown;
    readonly unlearned: boolean;
    readonly starting: boolean;
    readonly owesMb: number | null;
  }>;
  readonly reservedMb: number;
  /** Reserved and not used, whatever live pieces owe there (the first job's room). */
  readonly unusedReservedMb: number;
}

/** Whole MB, rounded down (a reading never claims more than it saw). */
const floorMb = (value: number): number => Math.floor(value);
const ceilDiv = (numerator: number, denominator: number): number =>
  Math.ceil(numerator / denominator);
const sumOf = (values: ReadonlyArray<number>): number => values.reduce((sum, mb) => sum + mb, 0);

function readFacts(rule: CapacityRule, facts: CapacityFacts): Readings | null {
  const bounds = rule.readingBounds;
  const { totalMb, availableMb, cpuCores } = facts;
  if (!isFiniteNumber(totalMb) || !isFiniteNumber(availableMb) || !isFiniteNumber(cpuCores))
    return null;
  const total = floorMb(totalMb);
  // Bounds catch unit mix-ups: bytes or kB passed as MB (any machine of 1 GB or more read in kB is
  // above maxTotalMb), or GB passed as MB (below minTotalMb).
  if (total < bounds.minTotalMb || total > bounds.maxTotalMb) return null;
  if (availableMb < 0 || availableMb > totalMb) return null;
  if (cpuCores <= 0 || cpuCores > bounds.maxCpuCores) return null;
  if (!Array.isArray(facts.pieces)) return null;
  const pieces = facts.pieces.map((piece: unknown) => {
    const record = isPlainObject(piece) ? piece : {};
    const demand = record.demandMb;
    const measured = isFiniteNumber(demand) && demand >= 0 && demand <= totalMb;
    const owes = record.owesMb;
    return {
      kind: typeof record.kind === "string" ? record.kind : "",
      // An impossible demand (negative, larger than the machine) is not trusted: it owes in full.
      demandMb: measured ? floorMb(demand) : 0,
      unread: !measured,
      declaredMb: record.declaredMb,
      unlearned: record.unlearned === true,
      starting: record.starting === true,
      owesMb: isFiniteNumber(owes) && owes >= 0 && owes <= totalMb ? Math.ceil(owes) : null,
    };
  });
  const reservations: unknown = facts.reservations ?? [];
  if (!Array.isArray(reservations)) return null;
  let reservedMb = 0;
  let unusedReservedMb = 0;
  for (const reservation of reservations as Array<unknown>) {
    const record = isPlainObject(reservation) ? reservation : {};
    // A size above the largest machine is a unit slip: it holds that much (keeps sums exact).
    const mb =
      isFiniteNumber(record.mb) && record.mb > 0
        ? Math.min(Math.ceil(record.mb), bounds.maxTotalMb)
        : 0;
    const use = record.useMb;
    const useMb = isFiniteNumber(use) && use >= 0 && use <= totalMb ? floorMb(use) : 0;
    const owed = record.owedMb;
    const owedMb = isFiniteNumber(owed) && owed >= 0 && owed <= totalMb ? floorMb(owed) : 0;
    const leftMb = Math.max(0, mb - useMb);
    unusedReservedMb += leftMb;
    reservedMb += Math.max(0, leftMb - owedMb);
  }
  const swap: Readings["swap"] = (() => {
    const value: unknown = facts.swap;
    if (value === null || value === undefined) return null;
    if (!isPlainObject(value)) return "unreadable";
    const { totalMb: swapTotal, freeMb: swapFree } = value;
    if (!isFiniteNumber(swapTotal) || !isFiniteNumber(swapFree)) return "unreadable";
    if (swapTotal < 0 || swapFree < 0 || swapFree > swapTotal || swapTotal > bounds.maxTotalMb)
      return "unreadable";
    return swapTotal === 0 ? null : { totalMb: floorMb(swapTotal), freeMb: floorMb(swapFree) };
  })();
  const os: unknown = facts.osLevel;
  const osLevel: Readings["osLevel"] =
    os === null || os === undefined
      ? null
      : os === "ok" || os === "elevated" || os === "severe"
        ? os
        : "unreadable";
  return {
    totalMb: total,
    availableMb: floorMb(availableMb),
    centiCores: Math.floor(cpuCores * 100),
    pieces,
    reservedMb,
    unusedReservedMb,
    swap,
    psi: readPsi(facts.psi),
    boxPsi: readPsi(facts.boxPsi),
    capPsi: capPsiOf(facts.capPsi),
    boxCapAtMs: facts.boxCapAtMs ?? null,
    idleJobBox: facts.idleJobBox === true,
    osLevel,
  };
}

/** A cgroup's PSI at its own limit: only a good reading discounts (never calmer than the machine). */
function capPsiOf(value: unknown): CapacityPsi | null {
  const psi = readPsi(value);
  return typeof psi === "object" && psi !== null ? psi : null;
}

/** The kind a name stands for: itself when known, else the rule's expensive default for its group. */
function capacityKind(rule: CapacityRule, kind: string): string {
  if (Object.hasOwn(rule.kinds, kind) && !kind.startsWith("//")) return kind;
  return kind.startsWith(rule.unknownKinds.jobPrefix)
    ? rule.unknownKinds.job
    : rule.unknownKinds.other;
}

interface Cost {
  readonly mb: number;
  readonly centiCores: number;
  /** The cost before learning (still with the declared size): what a floor may count. */
  readonly unlearnedMb: number;
}

function costOf(
  rule: CapacityRule,
  kind: string,
  learned: CapacityLearned | undefined,
  declaredMb: unknown,
): Cost {
  const spec = rule.kinds[kind]!;
  const sane =
    isFiniteNumber(declaredMb) && declaredMb > 0 && declaredMb <= rule.readingBounds.maxTotalMb
      ? Math.ceil(declaredMb)
      : null;
  if (spec.plusDeclared === true) {
    const mb = spec.startMb + (sane ?? spec.declaredFallbackMb ?? 0);
    return { mb, centiCores: spec.startCentiCores, unlearnedMb: mb };
  }
  const { minPercent, maxPercent } = rule.learnedBounds;
  const clamp = (value: unknown, start: number): number =>
    isFiniteNumber(value) && value > 0
      ? Math.min(
          Math.max(Math.ceil(value), ceilDiv(start * minPercent, 100)),
          Math.floor((start * maxPercent) / 100),
        )
      : start;
  const own = learned !== undefined && Object.hasOwn(learned, kind) ? learned[kind] : undefined;
  // A declared size is a floor of any other kind's cost: a piece that says it needs more (heavy's
  // reservation for a job: its --mb or its kind's learned peak) owes that, never only its kind's cost.
  const floor = sane ?? 0;
  return {
    mb: Math.max(clamp(own?.mb, spec.startMb), floor),
    centiCores: clamp(own?.centiCores, spec.startCentiCores),
    unlearnedMb: Math.max(spec.startMb, floor),
  };
}

/** `max(minMb, totalPercent of total)`, x `noSwapOrNoCapsPercent` without swap or per-piece caps. */
function marginOf(rule: CapacityRule, readings: Readings, pieceCaps: boolean): number {
  const base100 = Math.max(rule.margin.minMb * 100, readings.totalMb * rule.margin.totalPercent);
  const wide = !pieceCaps || readings.swap === null || readings.swap === "unreadable";
  return wide
    ? ceilDiv(base100 * rule.margin.noSwapOrNoCapsPercent, 10_000)
    : ceilDiv(base100, 100);
}

/** Unreadable readings: at least "elevated" ("severe" stays). */
function unreadableLevel(previous: PressureState | null | undefined): {
  readonly level: CapacityLevel;
  readonly pressure: PressureState;
} {
  const level: CapacityLevel = previous?.level === "severe" ? "severe" : "elevated";
  return { level, pressure: { level, calmSinceMs: null } };
}

function quietPsi(rule: CapacityRule, psi: PressureReadings["psi"]): boolean {
  return (
    psi !== null &&
    psi !== "unreadable" &&
    psi.someAvg10Pct < rule.pressure.calm.psiSomeAvg10Pct &&
    psi.fullAvg10Pct < rule.pressure.calm.psiFullAvg10Pct
  );
}

function pressureOf(
  rule: CapacityRule,
  readings: Readings,
  marginMb: number,
  input: { readonly previous?: PressureState | null; readonly nowMs?: number },
): { readonly pressure: PressureState; readonly signals: ReadonlyArray<string> } {
  const raw = rawLevel(rule.pressure, readings, marginMb, input.previous?.swapFreeMb, input.nowMs);
  const idle =
    readings.idleJobBox === true && readings.boxPsi === null && quietPsi(rule, readings.psi);
  const next = nextPressure(rule.pressure, raw, input.previous, input.nowMs, idle);
  // The swap free of this read, for the next one's trend (`swapFillingMb`).
  const swap = readings.swap;
  const pressure = {
    ...next,
    swapFreeMb: typeof swap === "object" && swap !== null ? swap.freeMb : null,
  };
  return { pressure, signals: levelSignals(rule, raw.signals, pressure, input.nowMs) };
}

/**
 * Why a level is not "ok", for the log: what this read tripped, else that it holds the level of
 * earlier reads until the calm time has passed (how long it has been calm so far).
 */
function levelSignals(
  rule: CapacityRule,
  tripped: ReadonlyArray<string>,
  pressure: PressureState,
  nowMs: number | undefined,
): ReadonlyArray<string> {
  if (pressure.level === "ok") return [];
  if (tripped.length > 0) return tripped;
  if (isFiniteNumber(pressure.idleSinceMs) && isFiniteNumber(nowMs)) {
    const elapsed = Math.floor((nowMs - pressure.idleSinceMs) / 1000);
    return [`held: empty job slice calm ${elapsed} s of ${rule.pressure.elevatedConfirmSeconds} s`];
  }
  const clearSeconds =
    pressure.level === "severe"
      ? rule.pressure.severeClearSeconds
      : rule.pressure.elevatedClearSeconds;
  const since = pressure.calmSinceMs;
  return [
    typeof since === "number" && typeof nowMs === "number" && since <= nowMs
      ? `held: calm ${Math.floor((nowMs - since) / 1000)} s of ${clearSeconds} s`
      : "held: not calm yet",
  ];
}

/**
 * The pressure level alone, exactly as `capacityDecision` gives it (a status line, the brake).
 * The caller keeps `pressure` for the next read and passes the clock; nothing is kept here.
 */
export function capacityLevel(
  rule: CapacityRule,
  input: {
    readonly facts: CapacityFacts;
    readonly previous?: PressureState | null;
    readonly nowMs?: number;
  },
): {
  readonly level: CapacityLevel;
  readonly pressure: PressureState;
  readonly marginMb: number | null;
} {
  const readings = readFacts(rule, input.facts);
  if (readings === null) return { ...unreadableLevel(input.previous), marginMb: null };
  const marginMb = marginOf(rule, readings, input.facts.pieceCaps === true);
  const { pressure } = pressureOf(rule, readings, marginMb, input);
  return { level: pressure.level, pressure, marginMb };
}

export interface CapacityInput {
  readonly facts: CapacityFacts;
  readonly ask: { readonly kind: string; readonly declaredMb?: number };
  readonly learned?: CapacityLearned;
  readonly previous?: PressureState | null;
  readonly nowMs?: number;
}

export interface CapacityDecision {
  readonly admit: boolean;
  readonly reason: CapacityReason;
  /** The kind the ask was counted as. */
  readonly kind: string;
  readonly level: CapacityLevel;
  /** Keep this for the next read. */
  readonly pressure: PressureState;
  /** `null` when the readings were unreadable. Can be negative. */
  readonly freeMb: number | null;
  readonly marginMb: number | null;
  readonly owedMb: number | null;
  readonly reservedMb: number | null;
  readonly costMb: number;
  /**
   * What set a level that is not "ok" (`rawLevel`'s signals, or "held" while it waits for calm);
   * empty at "ok". For the observe log only: no answer depends on it.
   */
  readonly signals: ReadonlyArray<string>;
}

/**
 * Admit one piece of `ask.kind` or not, and why. The checks and their order: "The rule" in
 * capacity/README.md. The floor never passes a ceiling, "severe" or an unreadable reading.
 */
export function capacityDecision(rule: CapacityRule, input: CapacityInput): CapacityDecision {
  const kind = capacityKind(rule, input.ask.kind);
  const spec = rule.kinds[kind]!;
  const cost = costOf(rule, kind, input.learned, input.ask.declaredMb);
  const readings = readFacts(rule, input.facts);
  if (readings === null) {
    const { level, pressure } = unreadableLevel(input.previous);
    return {
      admit: false,
      reason: "unreadable",
      kind,
      level,
      pressure,
      freeMb: null,
      marginMb: null,
      owedMb: null,
      reservedMb: null,
      costMb: cost.mb,
      signals: ["readings unread"],
    };
  }
  const marginMb = marginOf(rule, readings, input.facts.pieceCaps === true);
  const live = readings.pieces.map((piece) => {
    const pieceKind = capacityKind(rule, piece.kind);
    const learned = piece.unlearned ? undefined : input.learned;
    const pieceCost = costOf(rule, pieceKind, learned, piece.declaredMb);
    return {
      kind: pieceKind,
      group: rule.kinds[pieceKind]!.group,
      cost: pieceCost,
      demandMb: piece.demandMb,
      unread: piece.unread,
      starting: piece.starting,
      owesMb: piece.owesMb,
    };
  });
  const { owedMb, debts } = owedOf(rule, live);
  const freeMb = readings.availableMb - marginMb - owedMb - readings.reservedMb;
  const { pressure, signals } = pressureOf(rule, readings, marginMb, input);
  const result = (admit: boolean, reason: CapacityReason): CapacityDecision => ({
    admit,
    reason,
    kind,
    level: pressure.level,
    pressure,
    freeMb,
    marginMb,
    owedMb,
    reservedMb: readings.reservedMb,
    costMb: cost.mb,
    signals,
  });

  const groupLive = live.filter((piece) => piece.group === spec.group).length;
  // A safety stop for a broken reading, not a limit: memory and pressure decide.
  if (groupLive >= rule.ceilings[spec.group]) return result(false, "ceiling");
  if (pressure.level === "severe") return result(false, "severe");

  const coreLimit = Math.floor((readings.centiCores * rule.jobCoresPercent) / 100);
  const fail = ((): CapacityReason | null => {
    if (pressure.level !== "ok") {
      // Small machine-wide stalls can keep elevated set for minutes on a quiet job slice.
      // Check raw PSI (full is a subset of some), then require normal CPU and budget room.
      const { psi } = readings;
      const { calm } = rule.pressure;
      const quietJob =
        spec.group === "job" &&
        rule.floors.job > 0 &&
        groupLive >= rule.floors.job &&
        (readings.osLevel === null || readings.osLevel === "ok") &&
        readings.swap !== "unreadable" &&
        readings.availableMb * 100 >= marginMb * calm.availableAtLeastMarginPercent &&
        psi !== null &&
        psi !== "unreadable" &&
        psi.fullAvg10Pct <= psi.someAvg10Pct &&
        psi.someAvg10Pct < calm.psiSomeAvg10Pct &&
        quietPsi(rule, readings.boxPsi);
      if (!quietJob) return "elevated";
    }
    if (spec.group === "job") {
      const jobCores = live.reduce(
        (sum, piece) => sum + (piece.group === "job" ? piece.cost.centiCores : 0),
        0,
      );
      if (jobCores + cost.centiCores > coreLimit) return "cores";
    }
    return cost.mb <= freeMb ? null : "budget";
  })();
  if (fail === null) return result(true, "fits");

  // The floor: a badly learned cost or a full budget never locks the machine, but the floor never
  // takes it below the severe line either (on a small machine physical memory wins).
  const floorCostMb = Math.min(cost.mb, cost.unlearnedMb);
  const afterMb = readings.availableMb - owedMb - floorCostMb;
  const aboveSevere = afterMb * 100 >= marginMb * rule.pressure.severe.availableBelowMarginPercent;
  if (groupLive < rule.floors[spec.group] && aboveSevere) return result(true, "floor");
  // The first job while none runs leaves room for `keptGrowths` whole debts only (agents
  // hardly ever all grow at once, and builds are what writers wait for), beside the margin and all
  // unused reservations (this job pays no debt, so debts there free none of it).
  if (fail === "budget" && spec.group === "job" && groupLive === 0 && rule.floors.job > 0) {
    const keptMb = sumOf([...debts].sort((a, b) => b - a).slice(0, rule.growthRoom.keptGrowths));
    if (cost.mb <= readings.availableMb - marginMb - readings.unusedReservedMb - keptMb) {
      return result(true, "floor");
    }
  }
  return result(false, fail);
}

/** An agent kind's usual use: its measured `usualMb`, else the lowest cost it can learn. */
function usualMbOf(rule: CapacityRule, kind: string): number {
  const spec = rule.kinds[kind]!;
  return spec.usualMb ?? ceilDiv(spec.startMb * rule.learnedBounds.minPercent, 100);
}

/**
 * What `agents` agents grow together: the next measured count's amount; above the highest one in
 * proportion to the count, the most it can be when each further agent grows like those measured.
 */
function agentGrowthMb(points: ReadonlyArray<AgentGrowthPoint>, agents: number): number {
  const last = points[points.length - 1]!;
  return agents > last.agents
    ? ceilDiv(last.mb * agents, last.agents)
    : points.find((point) => point.agents >= agents)!.mb;
}

/**
 * What live pieces may still grow (README.md "The rule"; "One amount for all agents" with
 * `agentGrowth`, where an agent not read yet still owes its whole debt: starts never share a room; a `starting` one
 * does in both forms, unless there is `startGrowth`: then it joins the one amount).
 */
function owedOf(
  rule: CapacityRule,
  live: ReadonlyArray<{
    readonly kind: string;
    readonly group: CapacityGroup;
    readonly cost: Cost;
    readonly demandMb: number;
    readonly unread: boolean;
    readonly starting: boolean;
    readonly owesMb: number | null;
  }>,
): { readonly owedMb: number; readonly debts: ReadonlyArray<number> } {
  const room = rule.growthRoom;
  const agents = live.filter((piece) => piece.group === "agent").length;
  const growths = Math.max(room.keptGrowths, ceilDiv(agents, room.agentsPerKeptGrowth));
  // A job with `owesMb` (measured at its age) owes at most that, never more than its debt.
  const debts = live.map((piece) => {
    const debt = Math.max(0, piece.cost.mb - piece.demandMb);
    return piece.group === "job" && piece.owesMb !== null ? Math.min(debt, piece.owesMb) : debt;
  });
  if (rule.agentGrowth !== undefined && rule.agentGrowth.length > 0) {
    const debtsOf = (starting: boolean) =>
      debts.filter((_, index) => {
        const piece = live[index]!;
        return piece.group === "agent" && !piece.unread && piece.starting === starting;
      });
    let pooledMb = sumOf(debtsOf(false));
    let amountMb = agentGrowthMb(rule.agentGrowth, agents);
    const measured = rule.startGrowth;
    if (measured !== undefined && measured.length > 0) {
      const starting = debtsOf(true).sort((a, b) => a - b);
      if (starting.length > 0) {
        const seen = Math.min(starting.length, measured[measured.length - 1]!.agents);
        const startingMb = sumOf(starting);
        pooledMb += startingMb;
        // Above the last point its amount in proportion, but never more than the further ones owe whole (#3427),
        // nor than all of these owe beside the amount of the others.
        const grownMb = Math.min(
          agentGrowthMb(measured, starting.length),
          agentGrowthMb(measured, seen) + sumOf(starting.slice(seen)),
        );
        amountMb = Math.max(amountMb, Math.min(grownMb, amountMb + startingMb));
      }
    }
    return { owedMb: sumOf(debts) - pooledMb + Math.min(pooledMb, amountMb), debts };
  }
  const usual = live.map((piece, index) => {
    if (piece.group === "job" || piece.starting) return debts[index]!;
    return Math.min(debts[index]!, Math.max(0, usualMbOf(rule, piece.kind) - piece.demandMb));
  });
  const rests = debts.map((mb, index) => mb - usual[index]!).sort((a, b) => b - a);
  const growth = sumOf(rests.slice(0, growths));
  const kept = rule.growthBlocks === true ? Math.min(growth, room.trialCapMb) : growth;
  return { owedMb: sumOf(usual) + kept, debts };
}

export interface CapacityFillStep {
  readonly kind: string;
  readonly count: number;
  readonly declaredMb?: number;
}

/**
 * Ask for pieces one by one, as at second zero: each admitted piece joins the live list with no
 * demand yet. Per step: how many were admitted and the reason the first refused one gave (`null`
 * when all were). A step stops at its first refusal (nothing else changes).
 */
export function capacityFill(
  rule: CapacityRule,
  input: Omit<CapacityInput, "ask">,
  steps: ReadonlyArray<CapacityFillStep>,
): {
  readonly admitted: ReadonlyArray<number>;
  readonly stoppedBy: ReadonlyArray<CapacityReason | null>;
} {
  const pieces: Array<CapacityPiece> = Array.isArray(input.facts.pieces)
    ? [...input.facts.pieces]
    : [];
  const piecesReadable = Array.isArray(input.facts.pieces);
  const admitted: Array<number> = [];
  const stoppedBy: Array<CapacityReason | null> = [];
  for (const step of steps) {
    let count = 0;
    let stop: CapacityReason | null = null;
    for (let index = 0; index < step.count; index += 1) {
      const ask =
        step.declaredMb === undefined
          ? { kind: step.kind }
          : { kind: step.kind, declaredMb: step.declaredMb };
      const decision = capacityDecision(rule, {
        ...input,
        facts: piecesReadable ? { ...input.facts, pieces } : input.facts,
        ask,
      });
      if (!decision.admit) {
        stop = decision.reason;
        break;
      }
      count += 1;
      pieces.push({ ...ask, demandMb: null });
    }
    admitted.push(count);
    stoppedBy.push(stop);
  }
  return { admitted, stoppedBy };
}
