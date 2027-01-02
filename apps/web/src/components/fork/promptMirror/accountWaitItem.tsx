/**
 * Fork (issue 3118): the composer chip of a thread whose messages from T3 or an agent wait for its
 * account: out of usage until the reset, or back with other threads first.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { PromptMirror } from "@t3tools/contracts";
import { HourglassIcon } from "lucide-react";

import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";

export function accountWaitItem(
  wait: NonNullable<PromptMirror["accountWait"]>,
  timeOf: (resetsAt: string) => string,
): ComposerBannerStackItem {
  const why =
    wait.resetsAt === null
      ? "Its usage is back; waiting threads go a few at a time."
      : `It is out of usage until ${timeOf(wait.resetsAt)}.`;
  return {
    id: "fork-account-wait",
    variant: "info",
    icon: <HourglassIcon />,
    title: `Automatic messages wait for ${wait.name}`,
    description: `${why} Your own message goes at once.`,
  };
}
