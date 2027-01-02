/**
 * Fork: the "Waiting on you" rows for steps only a person at a machine can take. A failed read or
 * an unreadable file is told apart, so a missing row never reads as "nothing to do".
 */
import type { NeedsYouStep, NeedsYouStepDoneAnswer, NeedsYouSteps } from "@t3tools/contracts";

export interface NeedsYouStepsView {
  readonly rows: ReadonlyArray<NeedsYouStep>;
  readonly loading: boolean;
  /** Some or all steps are not known now. */
  readonly unread: boolean;
}

/** `undefined`: still loading. `null`: a read that failed. */
export function needsYouStepsView(answer: NeedsYouSteps | null | undefined): NeedsYouStepsView {
  if (answer === undefined) return { rows: [], loading: true, unread: false };
  if (answer === null || answer.state === "unreadable")
    return { rows: [], loading: false, unread: true };
  // A missing title means the server could not verify that the asking thread is still active.
  const rows = answer.steps.filter((step) => step.threadTitle !== null);
  return { rows, loading: false, unread: rows.length < answer.steps.length };
}

/** Whether a Done was saved: done, already and unknown all mean the step no longer waits. */
export const doneSaved = (answer: NeedsYouStepDoneAnswer): boolean => answer.state !== "unreadable";
