/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork (issue 1824): what the page and the top thread's banner show of the commands agent guards
 * refused. Pure, so it is tested without the page.
 */
import type { GuardApproval, GuardApprovalDecideAnswer, GuardApprovals } from "@t3tools/contracts";

/**
 * The banner's requests in this thread: for commands, those whose top orchestrator thread it is;
 * for one-time guard overrides, both the requesting thread itself and its top thread.
 */
export function approvalsForThread(
  approvals: ReadonlyArray<GuardApproval>,
  threadId: string,
): ReadonlyArray<GuardApproval> {
  return approvals.filter(
    (approval) =>
      approval.topThreadId === threadId ||
      (approval.kind === "override" && approval.threadId === threadId),
  );
}

/** What a read shows besides the rows; `null` when nothing is wrong. */
export function guardApprovalsProblem(read: GuardApprovals | null | undefined): string | null {
  if (read === undefined) return null;
  if (read === null)
    return "The guard approvals could not be read (the machine is offline, or runs an older T3).";
  if (read.state === "unreadable")
    return `The guard approvals folder cannot be read: ${read.issue}`;
  const notes = [
    read.more > 0 ? `${read.more} more waiting; decide these first.` : null,
    ...read.skipped.map((skip) => `Skipped ${skip.file}: ${skip.issue}`),
  ];
  const shown = notes.filter((note) => note !== null);
  return shown.length === 0 ? null : shown.join("\n");
}

/** One line for what a tap did. `retry`: the wake failed, so another tap may send it. */
export function decideAnswerText(answer: GuardApprovalDecideAnswer): {
  readonly text: string;
  readonly retry: boolean;
} {
  switch (answer.state) {
    case "unknown":
      return { text: "This request is gone or too old: nothing was decided.", retry: false };
    case "unreadable":
      return { text: `Not decided: ${answer.issue}`, retry: false };
    case "changed":
      return {
        text: "The request changed since it was shown: nothing was decided. Read it again.",
        retry: false,
      };
    case "decided":
    case "already": {
      const verb = answer.decision === "approved" ? "Approved" : "Declined";
      const head = answer.state === "already" ? `${verb} earlier` : verb;
      const wake = answer.wake;
      switch (wake.type) {
        case "woken":
          return {
            text: `${head}. ${wake.top ? "Its thread is gone, so its top thread was" : "The thread was"} ${wake.held ? "told (it gets the message when an agent slot frees)" : "woken"}.`,
            retry: false,
          };
        case "nobody":
          return {
            text: `${head}. Its thread and top thread are gone: nobody was woken.`,
            retry: false,
          };
        case "failed":
          return { text: `${head}. ${wake.message}`, retry: true };
        case "earlier":
          return { text: `${head}. Its thread was told then.`, retry: false };
      }
    }
  }
}

/**
 * Characters that hide, reorder or fake text: controls (all but a newline), bidi marks, zero-width
 * and other invisible marks, unusual spaces, line and paragraph separators, lone surrogates.
 */
const HIDDEN =
  /[\u0000-\u0009\u000b-\u001f\u007f-\u00a0\u00ad\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180e\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\u3164\ud800-\udfff\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb\u{e0000}-\u{e007f}]/u;

/** A piece of shown text from offset `at`; `escaped` pieces stand for one hidden character. */
export interface ShownPart {
  readonly at: number;
  readonly text: string;
  readonly escaped: boolean;
}

/** The text with every hidden character as a visible escape, so what is approved is what is seen. */
export function shownParts(text: string): ReadonlyArray<ShownPart> {
  const parts: Array<ShownPart> = [];
  let plain = "";
  let at = 0;
  for (const char of text) {
    if (!HIDDEN.test(char)) {
      plain += char;
      at += char.length;
      continue;
    }
    if (plain !== "") parts.push({ at: at - plain.length, text: plain, escaped: false });
    plain = "";
    const code = (char.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0");
    parts.push({ at, text: `\\u{${code}}`, escaped: true });
    at += char.length;
  }
  if (plain !== "") parts.push({ at: at - plain.length, text: plain, escaped: false });
  return parts;
}

/** Lines and characters (code points) of a command, and whether it is too long to show folded. */
export function commandSize(command: string): {
  readonly lines: number;
  readonly chars: number;
  readonly long: boolean;
  readonly text: string;
} {
  const lines = command.split("\n").length;
  const chars = Array.from(command).length;
  return {
    lines,
    chars,
    long: lines > 12 || chars > 1500,
    text: `${lines} ${lines === 1 ? "line" : "lines"}, ${chars} ${chars === 1 ? "character" : "characters"}`,
  };
}
