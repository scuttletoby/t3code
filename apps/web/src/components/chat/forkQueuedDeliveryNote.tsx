// Fork (issue 1499 part 3, S5): one line under a queued row saying whether it steers into the running
// turn's next step, waits for the turn to end or is paused with its queue, and why (forkQueuedDelivery.ts).
import { usageHoldLabels, waitsForUsage } from "@t3tools/client-runtime/fork/usage-hold";
import {
  resolveActiveThreadRun,
  type QueuedThreadRun,
} from "@t3tools/client-runtime/state/thread-workflows";
import { useMessages } from "gt-react";

import { useThreadRouteRef } from "~/hooks/useThreadRouteTarget";
import { cn } from "~/lib/utils";
import { useQuietThreadProjection } from "~/state/entities";
import { useUpdatePause } from "../fork/updatePause/useForkUpdatePauseItems";
import { ForkUsageHoldNote, type ForkUsageHold } from "../fork/usageHold/ForkUsageHoldNote";
import { SharedTooltipTrigger } from "../ui/shared-tooltip";
import {
  awaitingDelivery,
  queuedDelivery,
  queuePauseReason,
  sendNowAvailable,
  type QueuedDeliveryContext,
} from "./forkQueuedDelivery";

const STEERED_RUN_STATUSES = new Set(["preparing", "starting", "running"]);

/** The open thread's running run and its provider's steering, when this row is of that thread. */
function useDeliveryContext(entry: QueuedThreadRun | undefined): QueuedDeliveryContext | null {
  const route = useThreadRouteRef();
  const ref = entry !== undefined && route?.threadId === entry.run.threadId ? route : null;
  const projection = useQuietThreadProjection(ref)?.projection;
  const updatePaused = useUpdatePause(ref?.environmentId ?? null) !== null;
  if (projection == null || entry === undefined) return null;
  const activeRun = resolveActiveThreadRun(projection);
  const providerThread = projection.providerThreads.find(
    (thread) => thread.id === activeRun?.providerThreadId,
  );
  const session = projection.providerSessions.find(
    (candidate) => candidate.id === providerThread?.providerSessionId,
  );
  const runMessage = projection.messages.find((message) => message.id === activeRun?.userMessageId);
  return {
    activeRunId: activeRun?.id ?? null,
    turns: session?.capabilities.turns ?? null,
    // As the server's fork/steerIn.ts picks its target (CommandPolicy.isNativeMaintenanceCommand).
    takesEarlierSteers:
      activeRun !== null &&
      STEERED_RUN_STATUSES.has(activeRun.status) &&
      runMessage !== undefined &&
      !(
        runMessage.attachments.length === 0 &&
        ["/compact", "/logout"].includes(runMessage.text.trim().toLowerCase())
      ),
    pausedWhy: queuePauseReason(projection, entry.run),
    updatePaused,
  };
}

export function ForkQueuedDeliveryNote({
  entry,
  sending,
  note = null,
  activeRunId = null,
  canAct = false,
  canSend = false,
}: Partial<ForkUsageHold> & {
  readonly entry: QueuedThreadRun | undefined;
  readonly sending: boolean;
}) {
  const context = useDeliveryContext(entry);
  const messages = useMessages();
  const environmentId = useThreadRouteRef()?.environmentId;
  if (sending || entry === undefined) {
    return (
      <span role="status" className="me-1 text-xs text-foreground">
        {awaitingDelivery(sending)}
      </span>
    );
  }
  // The first row that waits for its account's usage.
  if (note !== null && environmentId !== undefined)
    return <ForkUsageHoldNote {...{ note, environmentId, activeRunId, canAct, canSend }} />;
  // Below the row whose note names the account and the reset (ForkUsageHoldNote.tsx).
  if (waitsForUsage(entry)) {
    return (
      <span className="me-1 text-xs leading-none text-muted-foreground">
        {usageHoldLabels(messages).waits}
      </span>
    );
  }
  const delivery = queuedDelivery(entry, context);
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
      {delivery.kind === "queued" && (
        <span className="hidden text-foreground group-has-[button[aria-busy=false]:enabled]/queued:inline">
          {" · "}
          {sendNowAvailable}
        </span>
      )}
    </SharedTooltipTrigger>
  );
}
