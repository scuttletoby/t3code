import { useMessages } from "gt-react";

import { useClientSettings } from "../../../hooks/useSettings";
import { formatDayAwareTimestamp } from "../../../timestampFormat";

/** A moment as this person reads it: "14:02", "yesterday at 14:02". */
export function useProtectedTime(now: number) {
  const m = useMessages();
  const timestampFormat = useClientSettings((settings) => settings.timestampFormat);
  return (at: string) => formatDayAwareTimestamp(at, timestampFormat, now, undefined, m);
}
