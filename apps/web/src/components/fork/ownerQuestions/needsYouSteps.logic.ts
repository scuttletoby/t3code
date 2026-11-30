/**
 * Fork: the "Waiting on you" rows for steps only a person at a machine can take. A failed read or
 * an unreadable file is named, so a missing row never reads as "nothing to do".
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the text of the fork's own page, English only like the page; upstream's translation catalogs hold no fork keys. */
import type { NeedsYouStep, NeedsYouSteps } from "@t3tools/contracts";

export interface NeedsYouStepRow {
  readonly id: string;
  /** "Needs you at <machine>". */
  readonly title: string;
  readonly step: string;
  /** Why, and which thread asked, in one line; empty when neither is known. */
  readonly detail: string;
}

export interface NeedsYouStepsView {
  readonly rows: ReadonlyArray<NeedsYouStepRow>;
  /** Why the steps are not known now; `null` when they were read (or are still loading). */
  readonly problem: string | null;
}

/** What the page holds: still loading, the answer, or a read that failed (`null` answer). */
export type NeedsYouStepsLoad =
  | { readonly type: "loading" }
  | { readonly type: "loaded"; readonly answer: NeedsYouSteps | null };

const rowOf = (step: NeedsYouStep, machine: string): NeedsYouStepRow => {
  const parts = [
    step.why === "" ? null : step.why,
    step.threadTitle === null ? null : `Asked by the thread "${step.threadTitle}".`,
  ].filter((part): part is string => part !== null);
  return {
    id: step.id,
    title: `Needs you at ${machine}`,
    step: step.step,
    detail: parts.map((part) => (/[.!?…]$/.test(part) ? part : `${part}.`)).join(" "),
  };
};

export function needsYouStepsView(
  load: NeedsYouStepsLoad,
  machine: string,
  /** Steps pressed Done here, hidden before the next read confirms it. */
  doneHere: ReadonlySet<string> = new Set(),
): NeedsYouStepsView {
  if (load.type === "loading") return { rows: [], problem: null };
  const answer = load.answer;
  if (answer === null) {
    return {
      rows: [],
      problem: `Could not read the steps that need you at ${machine} (it may be unreachable now, or run a T3 Code that does not list them).`,
    };
  }
  if (answer.state === "unreadable") {
    return {
      rows: [],
      problem: `The steps that need you at ${machine} cannot be read: ${answer.issue}.`,
    };
  }
  return {
    rows: answer.steps.filter((step) => !doneHere.has(step.id)).map((step) => rowOf(step, machine)),
    problem: null,
  };
}

/** The page's count line with owner questions and machine steps together. */
export function waitingCountText(questions: number, steps: number): string {
  const questionText =
    questions === 1 ? "1 open owner question" : `${questions} open owner questions`;
  if (steps === 0) return `${questionText} across your projects.`;
  const stepText = steps === 1 ? "1 step on a machine" : `${steps} steps on a machine`;
  return `${questionText} across your projects, and ${stepText}.`;
}
