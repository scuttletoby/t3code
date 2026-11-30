/** Fork (send when ready): the chip above the composer while a held message waits to send. */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { ClockIcon } from "lucide-react";

import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { Button } from "../../ui/button";

export function heldSendChip(status: string | null, onCancel: () => void): ComposerBannerStackItem {
  return {
    id: "fork-send-when-ready",
    variant: "info",
    icon: <ClockIcon />,
    title: "Message waiting to send",
    description: `${status ?? "It sends on its own once the thread can take it"}. Edit it, press Esc or Cancel to keep it as a draft.`,
    actions: (
      <Button
        size="xs"
        variant="ghost"
        onPointerDown={(event) => event.preventDefault()}
        onClick={onCancel}
      >
        Cancel
      </Button>
    ),
  };
}
