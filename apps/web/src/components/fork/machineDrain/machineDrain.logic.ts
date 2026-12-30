/**
 * Fork (issue 884): what the Drain row says about a machine's drain, and what a press answered.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  MachineDrainAnswer,
  MachineDrainStatus,
  MachineUndrainAnswer,
} from "@t3tools/contracts/rpc";

/** `undefined`: not read yet. `null`: not read (offline, refused, an older T3). */
export type MachineDrainRead = MachineDrainStatus | "not_run" | null | undefined;

export interface MachineDrainRowView {
  readonly text: string;
  readonly press: "drain" | "undrain" | null;
}

const MAX_NAMED = 3;

export function machineDrainRowView(
  read: MachineDrainRead,
  linkedCount: number,
): MachineDrainRowView | null {
  if (linkedCount === 0 && !(read && read !== "not_run" && read.drain)) return null;
  if (read === undefined) return { text: "Reading…", press: null };
  if (read === null) {
    return {
      text: "Not read: the machine is offline, refused the read, or runs an older T3.",
      press: null,
    };
  }
  if (read === "not_run") return { text: "This machine's T3 cannot drain.", press: null };
  if (read.drain === null) {
    return { text: "Not draining: new work may start here.", press: "drain" };
  }
  const who =
    read.drain.trigger === "sleep"
      ? "by its sleep; its wake ends it"
      : `by ${read.drain.by}; only Undrain ends it`;
  const lead = `Draining since ${read.drain.since} (${who}). No new work starts here.`;
  if (read.drained) {
    return {
      text: `${lead} Every thread is at a safe point: the machine may go.`,
      press: "undrain",
    };
  }
  const named = read.notPaused
    .slice(0, MAX_NAMED)
    .map((thread) => `${thread.title} (${thread.why})`);
  const more = read.notPaused.length - named.length;
  const waits = [
    ...(read.startingWork > 0 ? [`${read.startingWork} start(s) still going through`] : []),
    ...named,
    ...(more > 0 ? [`${more} more`] : []),
  ];
  return { text: `${lead} Not at a safe point yet: ${waits.join(", ")}.`, press: "undrain" };
}

/** What to tell the person after a press, or `null` when the row's next read says it all. */
export function machineDrainPressText(
  answer:
    | { readonly act: "drain"; readonly answer: MachineDrainAnswer }
    | { readonly act: "undrain"; readonly answer: MachineUndrainAnswer },
): string | null {
  if (answer.answer.state === "refused") {
    return answer.act === "drain"
      ? `Not drained: ${answer.answer.reason}.`
      : `Still draining: ${answer.answer.reason}.`;
  }
  if (answer.act === "drain") {
    return answer.answer.state === "draining" && answer.answer.alreadyDraining
      ? "It was draining already; that drain stays."
      : null;
  }
  return answer.answer.state === "none" ? "It was not draining." : null;
}
