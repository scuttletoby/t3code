// Fork (issue 1499 part 3): one line under a queued row saying whether it steers into the running
// turn's next step or waits for the turn to end, and why (forkQueuedDelivery.ts).
import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";

import { cn } from "~/lib/utils";
import { SharedTooltipTrigger } from "../ui/shared-tooltip";
import { queuedDelivery } from "./forkQueuedDelivery";

export function ForkQueuedDeliveryNote({ entry }: { readonly entry: QueuedThreadRun | undefined }) {
  const delivery = entry === undefined ? null : queuedDelivery(entry);
  if (delivery === null) return null;
  return (
    <SharedTooltipTrigger
      render={
        <span
          className={cn(
            "me-1 text-xs leading-none",
            delivery.kind === "steering_in" ? "text-foreground/80" : "text-muted-foreground",
          )}
          data-queued-delivery={delivery.kind}
        />
      }
      label={delivery.why}
    >
      {delivery.label}
    </SharedTooltipTrigger>
  );
}
