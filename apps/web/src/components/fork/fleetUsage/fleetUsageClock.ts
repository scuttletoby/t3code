/**
 * Fork (fleet usage, fork issue 1146): the clock a fleet answer is aged by. It ticks every minute
 * on its own, so a kept answer (the server stopped answering) goes stale even while the page's
 * `now` stands still. A reader of `asLimitAccounts` (the work panel) passes this too.
 */
import { useNowMinute } from "../../../hooks/useNowMinute";

/** This client's time, at least `floorMs`, moving every minute. */
export function useFleetUsageNow(floorMs = 0): number {
  const minute = useNowMinute();
  return Math.max(floorMs, Date.parse(`${minute}:00.000Z`));
}
