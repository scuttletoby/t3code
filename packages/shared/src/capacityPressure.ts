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
  /** A first elevated read older than this is no longer "in a row": the next one starts again. */
  readonly elevatedConfirmWithinSeconds: number;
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

/**
 * The level of one read. PSI is the worse of machine and box; anything unreadable is elevated. Swap
 * counts by trend, not level: nearly full and filling is elevated, filling is never calm. With no
 * previous swap read the trend is unknown (`trendKnown: false`; see `nextPressure`). `unread`: a part
 * could not be read (elevated at once, see `nextPressure`).
 */
export function rawLevel(
  rule: PressureRule,
  readings: PressureReadings,
  marginMb: number,
  previousSwapFreeMb?: number | null,
): {
  readonly level: CapacityLevel;
  readonly calm: boolean;
  readonly trendKnown: boolean;
  readonly unread: boolean;
} {
  const { elevated, severe, calm } = rule;
  const { swap, osLevel } = readings;
  const psiReads = [readings.psi, readings.boxPsi].filter(
    (psi): psi is CapacityPsi => typeof psi === "object" && psi !== null,
  );
  const psiUnreadable = readings.psi === "unreadable" || readings.boxPsi === "unreadable";
  const available100 = readings.availableMb * 100;
  if (
    psiReads.some((psi) => psi.fullAvg10Pct >= severe.psiFullAvg10Pct) ||
    available100 < marginMb * severe.availableBelowMarginPercent ||
    osLevel === "severe"
  ) {
    return { level: "severe", calm: false, trendKnown: true, unread: false };
  }
  const swapRead = typeof swap === "object" && swap !== null ? swap : null;
  const trendKnown = swapRead === null || isFiniteNumber(previousSwapFreeMb);
  const filling =
    swapRead !== null &&
    isFiniteNumber(previousSwapFreeMb) &&
    previousSwapFreeMb - swapRead.freeMb > rule.swapFillingMb;
  if (psiUnreadable || swap === "unreadable" || osLevel === "unreadable") {
    return { level: "elevated", calm: false, trendKnown: true, unread: true };
  }
  if (
    osLevel === "elevated" ||
    psiReads.some(
      (psi) =>
        psi.someAvg10Pct >= elevated.psiSomeAvg10Pct ||
        psi.fullAvg10Pct >= elevated.psiFullAvg10Pct,
    ) ||
    available100 < marginMb * elevated.availableBelowMarginPercent ||
    (filling &&
      swapRead !== null &&
      swapRead.freeMb * 100 < swapRead.totalMb * elevated.swapFreeBelowPercent)
  ) {
    return { level: "elevated", calm: false, trendKnown: true, unread: false };
  }
  const quiet =
    psiReads.every(
      (psi) => psi.someAvg10Pct < calm.psiSomeAvg10Pct && psi.fullAvg10Pct < calm.psiFullAvg10Pct,
    ) &&
    available100 >= marginMb * calm.availableAtLeastMarginPercent &&
    !filling;
  return { level: "ok", calm: quiet, trendKnown, unread: false };
}

/**
 * The next level. Severe, no previous state, an unread part, no `nowMs` or a clock that went back: at
 * once. From "ok" to "elevated" only on a second elevated read `elevatedConfirmSeconds` up to
 * `elevatedConfirmWithinSeconds` after the first (`elevatedSeenMs`). Down one step after the clear
 * time of calm reads; no `nowMs` never steps down, and an unknown swap trend never ends the wait.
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
    if (raw.level === "ok") return { level: "ok", calmSinceMs: null };
    const seen = previous.elevatedSeenMs;
    if (raw.unread === true || !isFiniteNumber(nowMs)) {
      return { level: "elevated", calmSinceMs: null };
    }
    // The first elevated read: one sample is no trend yet.
    if (!isFiniteNumber(seen)) return { level: "ok", calmSinceMs: null, elevatedSeenMs: nowMs };
    // The same sample again (asks and cached reads within the PSI window).
    if (seen <= nowMs && nowMs < seen + rule.elevatedConfirmSeconds * 1000) {
      return { level: "ok", calmSinceMs: null, elevatedSeenMs: seen };
    }
    // Too old to be in a row: this read is a new first one.
    if (nowMs >= seen + rule.elevatedConfirmWithinSeconds * 1000) {
      return { level: "ok", calmSinceMs: null, elevatedSeenMs: nowMs };
    }
    // A second sample, or a clock that went back.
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
