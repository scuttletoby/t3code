/**
 * Fork: the pressure level of the capacity rule (README.md in `capacity/`): the raw level of one read
 * and the hysteresis between reads. Pure: the caller keeps the state and passes the clock.
 */
import { isFiniteNumber } from "./capacityFormat.ts";

export type CapacityLevel = "ok" | "elevated" | "severe";

/** Memory stall percentages (PSI some/full avg10), 0-100. */
export interface CapacityPsi {
  readonly someAvg10Pct: number;
  readonly fullAvg10Pct: number;
}

/** Linux page counters and cumulative machine full stall time, all from one boot. */
export interface SwapActivity {
  readonly boot: string;
  readonly inPages: number;
  readonly outPages: number;
  readonly directPages: number;
  readonly fullUs: number;
}

/** The pressure level the caller keeps between reads (hysteresis), one per box it asks for. */
export interface PressureState {
  readonly swapActivity?: SwapActivity & { readonly atMs: number };
  readonly level: CapacityLevel;
  /** When the readings last became quiet enough to step down; `null` when they are not. */
  readonly calmSinceMs: number | null;
  /**
   * Swap free at the last read (`swapFillingMb` compares the next one with it); `null` or absent:
   * none read (no swap, unreadable, or no read yet), so the swap trend is unknown.
   */
  readonly swapFreeMb?: number | null;
  /**
   * When a read at level "ok" first saw an elevated read (`nextPressure` goes up only on a second
   * one); `null` or absent: none pending.
   */
  readonly elevatedSeenMs?: number | null;
}

export interface PressureRule {
  readonly coldSwap: {
    readonly minSeconds: number;
    readonly maxSeconds: number;
    readonly minInPagesPerSecond: number;
    readonly maxOutPagesPerSecond: number;
    readonly maxDirectPagesPerSecond: number;
  };
  readonly elevated: {
    readonly psiSomeAvg10Pct: number;
    readonly psiFullAvg10Pct: number;
    readonly availableBelowMarginPercent: number;
    readonly swapFreeBelowPercent: number;
  };
  readonly severe: {
    readonly psiFullAvg10Pct: number;
    readonly availableBelowMarginPercent: number;
  };
  readonly calm: {
    readonly psiSomeAvg10Pct: number;
    readonly psiFullAvg10Pct: number;
    readonly availableAtLeastMarginPercent: number;
  };
  /**
   * Swap is filling when its free MB fell by more than this since the last read: pages are being
   * pushed out now. Swap that is full but not filling (old cold pages) is not a signal.
   */
  readonly swapFillingMb: number;
  /**
   * From "ok", an elevated read counts as the second in a row only this long after the first: PSI
   * avg10 decays to 1/e in 10 s, so one burst must have time to fall under the elevated lines.
   */
  readonly elevatedConfirmSeconds: number;
  readonly elevatedClearSeconds: number;
  readonly severeClearSeconds: number;
}

/** What the level reads: already checked (`"unreadable"` where a reading was broken). */
export interface PressureReadings {
  readonly swapActivity: SwapActivity | null;
  readonly availableMb: number;
  readonly swap: { readonly totalMb: number; readonly freeMb: number } | null | "unreadable";
  /** The machine's PSI. */
  readonly psi: CapacityPsi | null | "unreadable";
  /** The PSI of the box (cgroup, slice) the asked piece goes into. */
  readonly boxPsi: CapacityPsi | null | "unreadable";
  /**
   * The PSI of a cgroup that sits at its own memory limit: its own reclaim holds the
   * machine's some/full up while the rest is calm. `null`: none read (no discount).
   */
  readonly capPsi?: CapacityPsi | null;
  readonly osLevel: CapacityLevel | null | "unreadable";
}

/** A PSI reading, `null` when there is none, `"unreadable"` when it is broken. */
export function readPsi(value: unknown): CapacityPsi | null | "unreadable" {
  if (value === null || value === undefined) return null;
  if (typeof value !== "object" || Array.isArray(value)) return "unreadable";
  const { someAvg10Pct, fullAvg10Pct } = value as Record<string, unknown>;
  const valid = (pct: unknown): pct is number => isFiniteNumber(pct) && pct >= 0 && pct <= 100;
  return valid(someAvg10Pct) && valid(fullAvg10Pct) ? { someAvg10Pct, fullAvg10Pct } : "unreadable";
}

export function readActivity(value: SwapActivity | null | undefined): SwapActivity | null {
  if (!value || typeof value.boot !== "string" || !value.boot) return null;
  return [value.inPages, value.outPages, value.directPages, value.fullUs].every(
    (n) => Number.isSafeInteger(n) && n >= 0,
  )
    ? value
    : null;
}

/** A quiet interval dominated by swap-in can explain a lingering full avg10. Never discount
 * machine some, the box, or the severe reading. A reset, gap or partial read gives no relief. */
function coldSwapFull(
  rule: PressureRule,
  readings: PressureReadings,
  marginMb: number,
  previous: PressureState | null | undefined,
  nowMs: number | undefined,
): number | null {
  const { swapActivity: current, swap, psi } = readings;
  const old = previous?.swapActivity;
  const limits = rule.coldSwap;
  if (
    !limits ||
    !current ||
    !old ||
    !readActivity(old) ||
    current.boot !== old.boot ||
    !isFiniteNumber(nowMs) ||
    !isFiniteNumber(old.atMs) ||
    !swap ||
    swap === "unreadable" ||
    !psi ||
    psi === "unreadable" ||
    psi.someAvg10Pct >= rule.calm.psiSomeAvg10Pct ||
    readings.availableMb * 100 < marginMb * rule.calm.availableAtLeastMarginPercent
  )
    return null;
  const ms = nowMs - old.atMs;
  const out = current.outPages - old.outPages;
  const direct = current.directPages - old.directPages;
  const full = current.fullUs - old.fullUs;
  if (
    ms >= limits.minSeconds * 1000 &&
    ms <= limits.maxSeconds * 1000 &&
    (current.inPages - old.inPages) * 1000 >= ms * limits.minInPagesPerSecond &&
    out >= 0 &&
    out * 1000 <= ms * limits.maxOutPagesPerSecond &&
    direct >= 0 &&
    direct * 1000 <= ms * limits.maxDirectPagesPerSecond &&
    full >= 0 &&
    full < ms * 10 * rule.calm.psiFullAvg10Pct
  )
    return full / (ms * 10); // microseconds per millisecond as percent
  return null;
}

/** The machine's PSI less the stall of a cgroup at its own limit (never below 0). */
function withoutCap(
  psi: CapacityPsi | null | "unreadable",
  cap: CapacityPsi | null | undefined,
): CapacityPsi | null | "unreadable" {
  if (typeof psi !== "object" || psi === null || cap === null || cap === undefined) return psi;
  return {
    someAvg10Pct: Math.max(0, psi.someAvg10Pct - cap.someAvg10Pct),
    fullAvg10Pct: Math.max(0, psi.fullAvg10Pct - cap.fullAvg10Pct),
  };
}

/**
 * The level of one read: the worse PSI of machine (less a cgroup at its own limit, `capPsi`, but
 * not for the severe line) and box. Swap counts by trend only where there is no PSI: nearly full
 * and filling is elevated, filling never calm, no previous read an unknown trend. `unread`: a part
 * could not be read (elevated at once). `signals`: what set the level, for the log only.
 */
export function rawLevel(
  rule: PressureRule,
  readings: PressureReadings,
  marginMb: number,
  previous?: PressureState | null,
  nowMs?: number,
): {
  readonly level: CapacityLevel;
  readonly calm: boolean;
  readonly trendKnown: boolean;
  readonly unread: boolean;
  readonly signals: ReadonlyArray<string>;
} {
  const { elevated, severe, calm } = rule;
  const { swap, osLevel } = readings;
  const previousSwapFreeMb = previous?.swapFreeMb;
  const machine = withoutCap(readings.psi, readings.capPsi);
  const coldFull = coldSwapFull(rule, readings, marginMb, previous, nowMs);
  const softMachine =
    typeof machine === "object" && machine !== null && coldFull !== null
      ? { ...machine, fullAvg10Pct: Math.min(machine.fullAvg10Pct, coldFull) }
      : machine;
  const softReads = [softMachine, readings.boxPsi].filter(
    (psi): psi is CapacityPsi => typeof psi === "object" && psi !== null,
  );
  const psiUnreadable = readings.psi === "unreadable" || readings.boxPsi === "unreadable";
  const available100 = readings.availableMb * 100;
  const available = (percent: number) =>
    `available ${Math.floor(readings.availableMb)} MB < ${percent}% of margin ${marginMb} MB`;
  const severeSignals = [
    ...psiSignals(readings, "full", severe.psiFullAvg10Pct, readings.psi),
    ...(available100 < marginMb * severe.availableBelowMarginPercent
      ? [available(severe.availableBelowMarginPercent)]
      : []),
    ...(osLevel === "severe" ? ["os level severe"] : []),
  ];
  if (severeSignals.length > 0) {
    return {
      level: "severe",
      calm: false,
      trendKnown: true,
      unread: false,
      signals: severeSignals,
    };
  }
  const swapRead = typeof swap === "object" && swap !== null && readings.psi === null ? swap : null;
  const trendKnown = swapRead === null || isFiniteNumber(previousSwapFreeMb);
  const filling =
    swapRead !== null &&
    isFiniteNumber(previousSwapFreeMb) &&
    previousSwapFreeMb - swapRead.freeMb > rule.swapFillingMb;
  if (psiUnreadable || swap === "unreadable" || osLevel === "unreadable") {
    const signals = [
      ...(readings.psi === "unreadable" ? ["machine psi unread"] : []),
      ...(readings.boxPsi === "unreadable" ? ["box psi unread"] : []),
      ...(swap === "unreadable" ? ["swap unread"] : []),
      ...(osLevel === "unreadable" ? ["os level unread"] : []),
    ];
    return { level: "elevated", calm: false, trendKnown: true, unread: true, signals };
  }
  const elevatedSignals = [
    ...(osLevel === "elevated" ? ["os level elevated"] : []),
    ...psiSignals(readings, "some", elevated.psiSomeAvg10Pct, softMachine),
    ...psiSignals(readings, "full", elevated.psiFullAvg10Pct, softMachine),
    ...(available100 < marginMb * elevated.availableBelowMarginPercent
      ? [available(elevated.availableBelowMarginPercent)]
      : []),
    ...(filling &&
    swapRead !== null &&
    swapRead.freeMb * 100 < swapRead.totalMb * elevated.swapFreeBelowPercent
      ? [`swap filling, ${Math.floor(swapRead.freeMb)} of ${Math.floor(swapRead.totalMb)} MB free`]
      : []),
  ];
  if (elevatedSignals.length > 0) {
    return {
      level: "elevated",
      calm: false,
      trendKnown: true,
      unread: false,
      signals: elevatedSignals,
    };
  }
  const quiet =
    softReads.every(
      (psi) => psi.someAvg10Pct < calm.psiSomeAvg10Pct && psi.fullAvg10Pct < calm.psiFullAvg10Pct,
    ) &&
    available100 >= marginMb * calm.availableAtLeastMarginPercent &&
    !filling;
  return { level: "ok", calm: quiet, trendKnown, unread: false, signals: [] };
}

/**
 * The machine's and the box's PSI `line` at or over `limit`, as log text (the severe line always reads the whole machine PSI).
 */
function psiSignals(
  readings: PressureReadings,
  line: "some" | "full",
  limit: number,
  machine: PressureReadings["psi"],
): ReadonlyArray<string> {
  const key = line === "some" ? "someAvg10Pct" : "fullAvg10Pct";
  return (
    [
      ["machine", machine],
      ["box", readings.boxPsi],
    ] as const
  ).flatMap(([where, psi]) =>
    typeof psi === "object" && psi !== null && psi[key] >= limit
      ? [`${where} psi ${line} ${psi[key]}% >= ${limit}%`]
      : [],
  );
}

/**
 * The next level. Severe, no previous state, an unread part, no `nowMs` or a clock that went back: at
 * once. From "ok" to "elevated" only on a second elevated read at least `elevatedConfirmSeconds` after
 * the first (`elevatedSeenMs`). Down one step after the clear time of calm reads; no `nowMs` never
 * steps down, and an unknown swap trend never ends the wait.
 */
export function nextPressure(
  rule: PressureRule,
  raw: {
    readonly level: CapacityLevel;
    readonly calm: boolean;
    readonly trendKnown?: boolean;
    readonly unread?: boolean;
  },
  previous: PressureState | null | undefined,
  nowMs: number | undefined,
): PressureState {
  if (raw.level === "severe") return { level: "severe", calmSinceMs: null };
  if (previous === null || previous === undefined) return { level: raw.level, calmSinceMs: null };
  if (previous.level === "ok") {
    const seen = previous.elevatedSeenMs;
    // Reads closer than `elevatedConfirmSeconds` to the first elevated one are the same sample.
    const sameSample =
      isFiniteNumber(seen) &&
      isFiniteNumber(nowMs) &&
      seen <= nowMs &&
      nowMs < seen + rule.elevatedConfirmSeconds * 1000;
    const pending: PressureState = sameSample
      ? { level: "ok", calmSinceMs: null, elevatedSeenMs: seen }
      : { level: "ok", calmSinceMs: null };
    if (raw.level === "ok") return pending;
    if (raw.unread === true || !isFiniteNumber(nowMs)) {
      return { level: "elevated", calmSinceMs: null };
    }
    // The first elevated read: one sample is no trend yet.
    if (!isFiniteNumber(seen)) return { level: "ok", calmSinceMs: null, elevatedSeenMs: nowMs };
    if (sameSample) return pending;
    // A second sample (however long after the first), or a clock that went back.
    return { level: "elevated", calmSinceMs: null };
  }
  const stepDown = (to: CapacityLevel, seconds: number): PressureState => {
    if (!isFiniteNumber(nowMs)) return { level: previous.level, calmSinceMs: previous.calmSinceMs };
    const since =
      isFiniteNumber(previous.calmSinceMs) && previous.calmSinceMs <= nowMs
        ? previous.calmSinceMs
        : nowMs;
    return nowMs - since >= seconds * 1000
      ? { level: to, calmSinceMs: null }
      : { level: previous.level, calmSinceMs: since };
  };
  if (previous.level === "severe") return stepDown("elevated", rule.severeClearSeconds);
  if (raw.level === "elevated" || !raw.calm) return { level: "elevated", calmSinceMs: null };
  if (raw.trendKnown === false) {
    const since =
      isFiniteNumber(previous.calmSinceMs) &&
      (!isFiniteNumber(nowMs) || previous.calmSinceMs <= nowMs)
        ? previous.calmSinceMs
        : isFiniteNumber(nowMs)
          ? nowMs
          : null;
    return { level: previous.level, calmSinceMs: since };
  }
  return stepDown("ok", rule.elevatedClearSeconds);
}
