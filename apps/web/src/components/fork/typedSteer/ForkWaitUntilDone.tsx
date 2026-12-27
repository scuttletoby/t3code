// Fork (issue 2931): the choice next to Send while a turn runs. A typed message goes into the running
// turn; "Wait until done" sends this one as the next turn instead. With the setting on Queue the
// button offers the opposite. A provider that cannot read it between steps gets a plain line.
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { CornerUpRightIcon, ListPlusIcon } from "lucide-react";
import type { MouseEvent, MouseEventHandler } from "react";

import { SharedTooltipTrigger } from "~/components/ui/shared-tooltip";
import { cn } from "~/lib/utils";

const TEXT_CLASS = "h-7 shrink-0 px-2 text-sm text-foreground/80";

interface Props {
  readonly isRunning: boolean;
  readonly hasSendableContent: boolean;
  readonly isEditingQueuedMessage: boolean;
  readonly pendingAction: object | null;
  readonly canSteer: boolean;
  readonly followUpBehavior: "queue" | "steer";
  readonly canOperateThread: boolean;
  readonly isSendBusy: boolean;
  readonly isSendHeld?: boolean;
  readonly sendDisabledReason: string | null;
  readonly isEnvironmentUnavailable: boolean;
  readonly onSubmitMessage: MouseEventHandler<HTMLButtonElement>;
}

/** Upstream's Send reads a Ctrl or Command click as "the other way, for this message". */
const asAlternateClick = (event: MouseEvent<HTMLButtonElement>): MouseEvent<HTMLButtonElement> => ({
  ...event,
  ctrlKey: true,
  metaKey: true,
  preventDefault: () => event.preventDefault(),
});

export function ForkWaitUntilDone(props: Props) {
  const { canSteer, followUpBehavior, onSubmitMessage } = props;
  if (
    !props.isRunning ||
    !props.hasSendableContent ||
    props.isEditingQueuedMessage ||
    props.pendingAction !== null
  ) {
    return null;
  }
  if (!canSteer) {
    return (
      <span role="status" className={cn(TEXT_CLASS, "flex items-center")}>
        Goes in when this turn ends
      </span>
    );
  }
  const waits = followUpBehavior === "steer";
  const Icon = waits ? ListPlusIcon : CornerUpRightIcon;
  const label = waits ? "Wait until done" : "Send now";
  return (
    <SharedTooltipTrigger
      render={
        <button
          type="button"
          className={cn(
            TEXT_CLASS,
            "flex cursor-pointer items-center gap-1.5 rounded-(--control-radius) font-medium outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-64",
          )}
          aria-label={label}
          disabled={
            !props.canOperateThread ||
            props.isSendBusy ||
            props.isSendHeld === true ||
            props.sendDisabledReason !== null ||
            props.isEnvironmentUnavailable
          }
          onPointerDown={(event) => event.preventDefault()}
          onClick={(event) => onSubmitMessage(asAlternateClick(event))}
        />
      }
      label={
        waits
          ? "Not urgent: the agent gets it as its next turn. Send puts it into this turn, at the agent's next step."
          : "The agent reads it at its next step. Send waits until this turn is done."
      }
    >
      <Icon aria-hidden="true" className="size-4" />
      <span className="@max-[480px]/composer-surface:hidden">{label}</span>
    </SharedTooltipTrigger>
  );
}
