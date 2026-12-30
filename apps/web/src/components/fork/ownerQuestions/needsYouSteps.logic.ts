/**
 * Fork: the "Waiting on you" rows for steps only a person at a machine can take. A failed read or
 * an unreadable file is named, so a missing row never reads as "nothing to do".
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the text of the fork's own page, English only like the page; upstream's translation catalogs hold no fork keys. */
import type { NeedsYouStep, NeedsYouStepDoneAnswer, NeedsYouSteps } from "@t3tools/contracts";

export interface NeedsYouStepRow {
  readonly id: string;
  /** The thread that recorded it, on the page's machine. */
  readonly threadId: NeedsYouStep["threadId"];
  /** "Needs you at <machine>". */
  readonly title: string;
  readonly step: string;
  readonly link?: string;
  readonly code?: string;
  /** Why, and which thread asked, in one line; empty when neither is known. */
  readonly detail: string;
}

export interface NeedsYouStepsView {
  readonly rows: ReadonlyArray<NeedsYouStepRow>;
  /** Why the steps are not known now; `null` when they were read (or are still loading). */
  readonly problem: string | null;
  /** True only when the steps were read and none shows: never while loading or unreadable. */
  readonly nothingWaits: boolean;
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
    threadId: step.threadId,
    title: `Needs you at ${machine}`,
    step: step.step,
    ...(step.link === undefined ? {} : { link: step.link }),
    ...(step.code === undefined ? {} : { code: step.code }),
    detail: parts.map((part) => (/[.!?…]$/.test(part) ? part : `${part}.`)).join(" "),
  };
};

export function needsYouStepsView(
  load: NeedsYouStepsLoad,
  machine: string,
  /** Steps pressed Done here, hidden before the next read confirms it. */
  doneHere: ReadonlySet<string> = new Set(),
): NeedsYouStepsView {
  if (load.type === "loading") return { rows: [], problem: null, nothingWaits: false };
  const answer = load.answer;
  if (answer === null) {
    return {
      rows: [],
      problem: `Could not read the steps that need you at ${machine} (it may be unreachable now, or run a T3 Code that does not list them).`,
      nothingWaits: false,
    };
  }
  if (answer.state === "unreadable") {
    return {
      rows: [],
      problem: `The steps that need you at ${machine} cannot be read: ${answer.issue}.`,
      nothingWaits: false,
    };
  }
  // A missing title means the server could not verify that the asking thread is still active.
  const open = answer.steps.filter((step) => !doneHere.has(step.id));
  const rows = open.filter((step) => step.threadTitle !== null).map((step) => rowOf(step, machine));
  return {
    rows,
    problem:
      rows.length === open.length
        ? null
        : `Some steps at ${machine} are hidden because their threads couldn’t be checked.`,
    nothingWaits: open.length === 0,
  };
}

/**
 * What the page holds between reads. Reads and Dones take tickets from one counter, in the order
 * they start (a read) or are saved (a Done), so a read that started before a Done cannot show that
 * step again when it lands late, and an older read never replaces a newer one.
 */
export interface NeedsYouStepsState {
  readonly load: NeedsYouStepsLoad;
  /** The ticket of the read `load` holds; -1 before any read landed. */
  readonly readTicket: number;
  /** Steps whose Done was saved here, with the ticket taken when it was saved. */
  readonly doneHere: ReadonlyMap<string, number>;
}

export const initialNeedsYouStepsState: NeedsYouStepsState = {
  load: { type: "loading" },
  readTicket: -1,
  doneHere: new Map(),
};

/** A read that started with `ticket` answered (`null`: it failed). */
export function stepsReadArrived(
  state: NeedsYouStepsState,
  ticket: number,
  answer: NeedsYouSteps | null,
): NeedsYouStepsState {
  if (ticket < state.readTicket) return state;
  // A Done saved after this read started is not in its answer yet: keep that step hidden.
  const doneHere = new Map([...state.doneHere].filter(([, savedAt]) => savedAt > ticket));
  return { load: { type: "loaded", answer }, readTicket: ticket, doneHere };
}

/** A Done the server saved, with the ticket taken when its answer came. */
export function stepDoneSaved(
  state: NeedsYouStepsState,
  id: string,
  ticket: number,
): NeedsYouStepsState {
  return { ...state, doneHere: new Map(state.doneHere).set(id, ticket) };
}

/** Why a Done the server answered was not saved; `null` when the step no longer waits. */
export function doneNotSaved(answer: NeedsYouStepDoneAnswer): string | null {
  // done, already and unknown all mean the step no longer waits.
  return answer.state === "unreadable"
    ? "that machine could not read or write its steps file"
    : null;
}
