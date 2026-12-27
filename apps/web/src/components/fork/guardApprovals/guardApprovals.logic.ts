/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork (issue 1824): what the page and the top thread's banner show of the commands agent guards
 * refused. Pure, so it is tested without the page.
 */
import type {
  GuardApproval,
  GuardApprovalDecideAnswer,
  GuardApprovalDecision,
  GuardApprovals,
} from "@t3tools/contracts/settings";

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

/**
 * What a tap left: `"done"` as asked, `"gone"` with something else to say (decided the other way
 * before, or too old), `"unwoken"` when it is decided but its thread was not told (another tap may
 * send that), `"open"` when nothing was decided.
 */
type TapEnd = "done" | "gone" | "unwoken" | "open";

/** How a tap ended, and one line for it. */
export function tapEnd(
  answer: GuardApprovalDecideAnswer,
  asked: GuardApprovalDecision,
): { readonly end: TapEnd; readonly text: string } {
  switch (answer.state) {
    case "unknown":
      return { end: "gone", text: "This request is gone or too old: nothing was decided." };
    case "unreadable":
      return { end: "open", text: `Not decided: ${answer.issue}` };
    case "changed":
      return {
        end: "open",
        text: "The request changed since it was shown: nothing was decided. Read it again.",
      };
    case "decided":
    case "already": {
      const verb = answer.decision === "approved" ? "Approved" : "Declined";
      if (answer.wake.type === "failed") {
        return { end: "unwoken", text: `${verb}. ${answer.wake.message}` };
      }
      const same = (answer.decision === "approved") === (asked === "approve");
      return same
        ? { end: "done", text: `${verb}.` }
        : { end: "gone", text: `${verb} earlier: that decision stands.` };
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
