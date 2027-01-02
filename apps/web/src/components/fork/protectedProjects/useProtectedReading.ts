import type { ProtectedReading } from "@t3tools/shared/forkProtectedCopy";
import { useLocale, useMessages } from "gt-react";

import { useClientSettings } from "../../../hooks/useSettings";
import { formatDayAwareTimestamp } from "../../../timestampFormat";

/** A moment as this person reads it ("14:02", "yesterday at 14:02"), and "A or B". */
export function useProtectedReading(now: number): ProtectedReading {
  const locale = useLocale();
  const m = useMessages();
  const timestampFormat = useClientSettings((settings) => settings.timestampFormat);
  return {
    time: (at) => formatDayAwareTimestamp(at, timestampFormat, now, undefined, m),
    either: (names) => new Intl.ListFormat(locale, { type: "disjunction" }).format(names),
  };
}
