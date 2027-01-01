/**
 * Fork (issue 3290): how every row of "Waiting on you" looks: what to do, then the project, since
 * when it waits and what it blocks, and one button.
 */
import type { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { part, plural, useGT } from "gt-react";
import type { LucideIcon } from "lucide-react";
import { Fragment, type ReactNode } from "react";

import { useNowMinute } from "~/hooks/useNowMinute";
import { buildThreadRouteParams } from "~/threadRoutes";

import { waitingAge, type WaitingPlace } from "./waitingList.logic";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

export function WaitingRow({
  place,
  icon: Icon,
  title,
  project,
  reference,
  until,
  children,
  button,
}: {
  readonly place: WaitingPlace;
  readonly icon: LucideIcon;
  readonly title: ReactNode;
  /** Left out when no machine named it. */
  readonly project: string | undefined;
  /** The issue's number, beside its project. */
  readonly reference?: ReactNode;
  /** "Until then …": what its wait blocks; left out when nobody said. */
  readonly until?: ReactNode;
  readonly children?: ReactNode;
  readonly button: ReactNode;
}) {
  const age = useWaitingAge(place.since);
  const where =
    project === undefined ? (
      reference
    ) : (
      <>
        {project} {reference}
      </>
    );
  const meta = [
    { id: "where", text: where },
    { id: "age", text: age },
    { id: "until", text: until },
  ].filter(({ text }) => Boolean(text));
  return (
    <div className={NEEDS_YOU_ROW} data-testid="waiting-row">
      <Icon
        className={`mt-0.5 size-4 shrink-0 ${place.stops ? "text-warning" : "text-muted-foreground"}`}
        aria-hidden
      />
      <div className={`${NEEDS_YOU_ROW_TEXT} gap-0.5`}>
        <p className="text-sm font-medium wrap-anywhere">{title}</p>
        {meta.length > 0 ? (
          <p className="text-xs text-muted-foreground wrap-anywhere">
            {meta.map(({ id, text }, index) => (
              <Fragment key={id}>
                {index > 0 ? " · " : null}
                {text}
              </Fragment>
            ))}
          </p>
        ) : null}
        {children}
      </div>
      {button}
    </div>
  );
}

function useWaitingAge(since: number | null): string | null {
  const gt = useGT();
  const now = Date.parse(useNowMinute());
  if (since === null) return null;
  const { count, unit } = waitingAge(since, now);
  if (unit === "min") return gt`waiting ${{ count }} min`;
  if (unit === "h") return gt`waiting ${{ count }} h`;
  return gt`${plural(
    { count },
    { one: part`waiting ${{ count }} day`, other: part`waiting ${{ count }} days` },
  )}`;
}

const LINK = "underline underline-offset-2 hover:text-foreground";

/** A name inside a row that opens what it names. */
export function RowLink({
  onClick,
  children,
}: {
  readonly onClick: () => void;
  readonly children: ReactNode;
}) {
  return (
    <button type="button" className={`${LINK} text-start wrap-anywhere`} onClick={onClick}>
      {children}
    </button>
  );
}

export function useOpenThread() {
  const navigate = useNavigate();
  return (thread: { readonly environmentId: EnvironmentId; readonly threadId: ThreadId }) =>
    void navigate({ to: "/$environmentId/$threadId", params: buildThreadRouteParams(thread) });
}
