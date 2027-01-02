/**
 * Fork (issue 3169): the composer chip of a thread whose usage limit reset and that waits for its turn
 * to resume, with the account it waits for. One ChatView line calls it; its item joins both banner lists.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { limitTurnFromMs, limitTurnText } from "@t3tools/client-runtime/fork/limit-turn";
import type { ScopedThreadRef } from "@t3tools/contracts";
import { HourglassIcon } from "lucide-react";

import { useDeadlinePassed } from "../../../hooks/useDeadline";
import { useQuietThreadShell } from "../../../state/entities";
import { useEnvironmentProviders } from "../../../state/environments";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];

export function useForkLimitTurnItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const shell = useQuietThreadShell(threadRef);
  const providers = useEnvironmentProviders();
  const waits = useDeadlinePassed(limitTurnFromMs(shell));
  if (!waits || shell === null) return NONE;
  return [
    {
      id: "fork-limit-turn",
      variant: "info",
      icon: <HourglassIcon />,
      title: limitTurnText(shell, providers.get(shell.environmentId)),
      description: "It resumes by itself. Send a message to go first.",
    },
  ];
}
