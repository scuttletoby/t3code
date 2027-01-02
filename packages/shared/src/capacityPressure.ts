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

/** The pressure level the caller keeps between reads (hysteresis), one per box it asks for. */
export interface PressureState {
  readonly level: CapacityLevel;
  /** When the readings last became quiet enough to step down; `null` when they are not. */
  readonly calmSinceMs: number | null;
  /** First consecutive quiet sample with the job slice empty, during a severe hold. */
  readonly idleSinceMs?: number | null;
  /**
   * Swap free at the last read (`swapFillingMb` compares the next one with it); `null` or absent:
   * none read (no swap, unreadable, or no read yet), so the swap trend is unknown.
   */
  readonly swapFreeMb?: number | null;
  /**
   * When a read at level "ok" first saw an elevated read (`nextPressure` goes up only on a second
   * one); during the wait from "elevated" to "ok": when its one stall sample was first seen.
   * `null` or absent: none pending.
   */
  readonly elevatedSeenMs?: number | null;
  /** First calm read after that stall sample; `null` or absent: none yet. */
  readonly stallOverMs?: number | null;
  /** The last read of the wait from "elevated" to "ok"; absent (an older state): no stall is forgiven. */
  readonly waitReadMs?: number | null;
}

export interface PressureRule {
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
  readonly boxCapAtMs?: number | null;
  readonly idleJobBox?: boolean;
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

/** PSI less the stall of a cgroup at its own limit (never below 0). */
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
  previousSwapFreeMb?: number | null,
  nowMs?: number,
): {
  readonly level: CapacityLevel;
  readonly calm: boolean;
  readonly trendKnown: boolean;
  readonly unread: boolean;
  /** Not calm because of PSI alone (under the severe line): all else would count as calm. */
  readonly stallOnly: boolean;
  readonly signals: ReadonlyArray<string>;
} {
  const { elevated, severe, calm } = rule;
  const { swap, osLevel } = readings;
  // Raw machine severe always wins. Only this sample can vouch for room in the slice
  // and a descendant at its own limit. An unrelated machine cap never excuses the box.
  const available100 = readings.availableMb * 100;
  const box =
    isFiniteNumber(nowMs) &&
    readings.boxCapAtMs === nowMs &&
    readings.psi !== null &&
    readings.psi !== "unreadable" &&
    available100 >= marginMb * elevated.availableBelowMarginPercent
      ? withoutCap(readings.boxPsi, readings.capPsi)
      : readings.boxPsi;
  const machine = withoutCap(readings.psi, readings.capPsi);
  const softReads = [machine, box].filter(
    (psi): psi is CapacityPsi => typeof psi === "object" && psi !== null,
  );
  const psiUnreadable = readings.psi === "unreadable" || readings.boxPsi === "unreadable";
  const available = (percent: number) =>
    `available ${Math.floor(readings.availableMb)} MB < ${percent}% of margin ${marginMb} MB`;
  const severeSignals = [
    ...psiSignals(readings.psi, box, "full", severe.psiFullAvg10Pct),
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
      stallOnly: false,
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
    return {
      level: "elevated",
      calm: false,
      trendKnown: true,
      unread: true,
      stallOnly: false,
      signals,
    };
  }
  const roomy =
    available100 >= marginMb * calm.availableAtLeastMarginPercent &&
    !filling &&
    osLevel !== "elevated";
  const elevatedSignals = [
    ...(osLevel === "elevated" ? ["os level elevated"] : []),
    ...psiSignals(machine, box, "some", elevated.psiSomeAvg10Pct),
    ...psiSignals(machine, box, "full", elevated.psiFullAvg10Pct),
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
      stallOnly: roomy,
      signals: elevatedSignals,
    };
  }
  const noStall = softReads.every(
    (psi) => psi.someAvg10Pct < calm.psiSomeAvg10Pct && psi.fullAvg10Pct < calm.psiFullAvg10Pct,
  );
  return {
    level: "ok",
    calm: noStall && roomy,
    trendKnown,
    unread: false,
    stallOnly: !noStall && roomy,
    signals: [],
  };
}

/** Report the same PSI values used to decide the level. */
function psiSignals(
  machine: PressureReadings["psi"],
  box: PressureReadings["boxPsi"],
  line: "some" | "full",
  limit: number,
): ReadonlyArray<string> {
  const key = line === "some" ? "someAvg10Pct" : "fullAvg10Pct";
  return (
    [
      ["machine", machine],
      ["box", box],
    ] as const
  ).flatMap(([where, psi]) =>
    typeof psi === "object" && psi !== null && psi[key] >= limit
      ? [`${where} psi ${line} ${psi[key]}% >= ${limit}%`]
      : [],
  );
}

/**
 * The next level. Severe, no previous state, an unread part, no `nowMs` or a clock that went back: at once. "ok" to
 * "elevated" only on a second elevated read `elevatedConfirmSeconds` after the first (`elevatedSeenMs`). Down one step
 * after the clear time of calm reads (never on an unknown swap trend); one stall sample does not restart "elevated" to
 * "ok" (`stallOnly`), a second in the same wait does.
 */
export function nextPressure(
  rule: PressureRule,
  raw: {
    readonly level: CapacityLevel;
    readonly calm: boolean;
    readonly trendKnown?: boolean;
    readonly unread?: boolean;
    readonly stallOnly?: boolean;
  },
  previous: PressureState | null | undefined,
  nowMs: number | undefined,
  idle = false,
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
  if (previous.level === "severe") {
    const normal = stepDown("elevated", rule.severeClearSeconds);
    if (normal.level !== "severe" || !idle || !raw.calm || !isFiniteNumber(nowMs)) return normal;
    // The usual timer may include busy or elevated samples. Only consecutive quiet, empty
    // readings can release the first-job floor early.
    const since = previous.idleSinceMs;
    const idleSinceMs =
      isFiniteNumber(since) &&
      normal.calmSinceMs !== null &&
      normal.calmSinceMs <= since &&
      since <= nowMs
        ? since
        : nowMs;
    return nowMs - idleSinceMs >= rule.elevatedConfirmSeconds * 1000
      ? { level: "elevated", calmSinceMs: null }
      : { ...normal, idleSinceMs };
  }
  const confirmMs = rule.elevatedConfirmSeconds * 1000;
  const seen = previous.elevatedSeenMs;
  // Reads far apart cannot tell one stall from many: then none is forgiven.
  const close =
    isFiniteNumber(nowMs) &&
    isFiniteNumber(previous.waitReadMs) &&
    previous.waitReadMs <= nowMs &&
    nowMs - previous.waitReadMs <= confirmMs / 2;
  if (raw.level === "elevated" || !raw.calm) {
    // PSI avg10 keeps one short stall above the calm lines for about 10 s: one sample of a running wait.
    return raw.stallOnly === true &&
      close &&
      isFiniteNumber(previous.calmSinceMs) &&
      (!isFiniteNumber(seen) || (seen <= nowMs && nowMs < seen + confirmMs))
      ? {
          level: "elevated",
          calmSinceMs: previous.calmSinceMs,
          waitReadMs: nowMs,
          elevatedSeenMs: isFiniteNumber(seen) ? seen : nowMs,
        }
      : { level: "elevated", calmSinceMs: null };
  }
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
  if (!isFiniteNumber(nowMs)) return stepDown("ok", rule.elevatedClearSeconds);
  if (!isFiniteNumber(seen)) {
    const next = stepDown("ok", rule.elevatedClearSeconds);
    return next.level === "ok" ? next : { ...next, waitReadMs: nowMs };
  }
  if (!close || seen > nowMs) return { level: "elevated", calmSinceMs: nowMs, waitReadMs: nowMs };
  // After a forgiven stall, calm must last `elevatedConfirmSeconds` too.
  const stallOverMs = isFiniteNumber(previous.stallOverMs) ? previous.stallOverMs : nowMs;
  const next = stepDown("ok", rule.elevatedClearSeconds);
  return next.level === "ok" && nowMs - stallOverMs >= confirmMs
    ? next
    : {
        level: "elevated",
        calmSinceMs: previous.calmSinceMs,
        waitReadMs: nowMs,
        elevatedSeenMs: seen,
        stallOverMs,
      };
}
