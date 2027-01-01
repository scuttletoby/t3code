/**
 * Fork (issue 3290): the one list "Waiting on you" shows. Everything that waits is a row with a
 * place in the order: what stops work now first, then what waits longest. A question the issue
 * says needs only a yes goes to "Quick yes", all else to "Needs your thought". Pure.
 */
import {
  isOwnerDecision,
  type IssueDetail,
  labelEventsOf,
  type OwnerQuestionEntry,
  type OwnerQuestionParts,
  ownerQuestionAskedAt,
  ownerQuestionParts,
  type OwnerQuestionRule,
  type QuestionCheck,
  type WaitingFacts,
} from "@t3tools/contracts";

import { ownerDecisionBody } from "./ownerAnswer.logic";

export interface WaitingPlace {
  readonly key: string;
  /** Work stands still until it is done. */
  readonly stops: boolean;
  /** Since when it waits (ms), or null when nobody knows: never guessed. */
  readonly since: number | null;
}

/** What stops work first, then the longest waiting; a start nobody knows comes last. */
function byPlace(a: WaitingPlace, b: WaitingPlace): number {
  return (
    Number(b.stops) - Number(a.stops) ||
    (a.since ?? Number.MAX_VALUE) - (b.since ?? Number.MAX_VALUE) ||
    (a.key < b.key ? -1 : 1)
  );
}

/** Both groups in the order shown. The sidebar counts these same rows. */
export function waitingGroups<Row extends WaitingPlace>(
  rows: ReadonlyArray<Row>,
  isQuick: (row: Row) => boolean,
): {
  readonly thought: ReadonlyArray<Row>;
  readonly quick: ReadonlyArray<Row>;
  readonly count: number;
  readonly stopped: number;
} {
  const sorted = rows.toSorted(byPlace);
  return {
    thought: sorted.filter((row) => !isQuick(row)),
    quick: sorted.filter(isQuick),
    count: rows.length,
    stopped: rows.filter((row) => row.stops).length,
  };
}

/** How long, in the largest whole unit. A clock that runs ahead counts as just now. */
export function waitingAge(
  since: number,
  now: number,
): { readonly count: number; readonly unit: "min" | "h" | "day" } {
  const minutes = Math.max(1, Math.floor((now - since) / 60_000));
  if (minutes < 60) return { count: minutes, unit: "min" };
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? { count: hours, unit: "h" } : { count: Math.floor(hours / 24), unit: "day" };
}

/** An open question as its row shows it; what its issue has not said yet is null. */
export interface WaitingQuestion {
  readonly entry: OwnerQuestionEntry;
  readonly text: string;
  readonly recommendation: string | null;
  /** The answer "yes, as recommended" posts, without how sure the asker is. */
  readonly answer: string;
  readonly until: string | null;
  readonly askedAt: number | null;
  readonly again: QuestionCheck | null;
  readonly quick: boolean;
  /** The issue as shown: an answer is posted only while it still reads so. */
  readonly shown: IssueDetail | null;
}

/** The question alone: the title without the words that mark it, or the body's `Question:` line. */
export function questionText(title: string, parts: OwnerQuestionParts | null): string {
  const text = title.trim().replace(/^owner question(?![\p{L}\p{N}])\s*[:–—-]?\s*/iu, "");
  return text.endsWith("?") ? text : (parts?.question ?? text);
}

/** The recommendation as an answer: "yes, with tax (fairly sure)." is "yes, with tax". */
export function recommendedAnswer(recommendation: string | null): string {
  return (recommendation ?? "")
    .replace(
      /\s*\([^()]*\b(?:sure|unsure|guess|certain|uncertain|confident|confidence)\b[^()]*\)\s*\.?\s*$/i,
      "",
    )
    .replace(/(?<!\.)\.\s*$/, "")
    .trim();
}

/** "Until then …": the issue's `If no answer` words as the end of that sentence. */
export function untilText(ifNoAnswer: string | null): string | null {
  const text = ifNoAnswer
    ?.replace(/(?<!\.)\.\s*$/, "")
    .replace(
      /^(?:The|A|An|It|They|This|That|These|Those|We|You|No|Nothing|All|Every|Each|Both|Agents)\b/,
      (word) => word.toLowerCase(),
    )
    .trim();
  return text || null;
}

/** The daily check's mark on a question, unless the question was asked again after the check. */
function checkAgain(
  entry: OwnerQuestionEntry,
  askedAt: number | null,
  checks: ReadonlyArray<QuestionCheck>,
): QuestionCheck | null {
  return (
    checks.find(
      (check) =>
        entry.tracker === "github" &&
        check.repository.toLowerCase() === entry.scope.toLowerCase() &&
        String(check.number) === entry.key &&
        (askedAt === null || askedAt < check.checkedAt),
    ) ?? null
  );
}

/** Whoever can open an issue can write "Quick yes" in it. It counts from the account that answers,
 * or once a person marked the issue as a question. */
function askedByTrusted(detail: IssueDetail, rule: OwnerQuestionRule): boolean {
  const label = rule.label.toLowerCase();
  return (
    (detail.viewer !== null && detail.author?.login === detail.viewer) ||
    (detail.labels.some(({ name }) => name.toLowerCase() === label) &&
      labelEventsOf(detail.events).some(
        (event) => !event.byBot && event.label?.toLowerCase() === label,
      ))
  );
}

/** `checks`: what the daily checks flagged, or null while that is not known. */
export function waitingQuestion(
  entry: OwnerQuestionEntry,
  detail: IssueDetail | null,
  checks: ReadonlyArray<QuestionCheck> | null,
  rule: OwnerQuestionRule,
): WaitingQuestion {
  const parts = detail && ownerQuestionParts(detail.body);
  const askedAt =
    detail && ownerQuestionAskedAt(detail.createdAt, labelEventsOf(detail.events), rule);
  const again = checkAgain(entry, askedAt, checks ?? []);
  const answer = recommendedAnswer(parts?.recommendation ?? null);
  const body = ownerDecisionBody(answer, rule);
  return {
    entry,
    text: questionText(detail?.title ?? entry.title, parts),
    recommendation: parts?.recommendation ?? null,
    answer,
    until: untilText(parts?.ifNoAnswer ?? null),
    askedAt,
    again,
    quick:
      detail !== null &&
      parts?.quickYes === true &&
      checks !== null &&
      again === null &&
      body !== null &&
      // "ask me later" as a recommendation settles nothing with a yes.
      isOwnerDecision(body, rule) &&
      detail.writable &&
      detail.capabilities.comment &&
      detail.viewerPermissions.comment &&
      askedByTrusted(detail, rule),
    shown: detail,
  };
}

/** What the connected machines' facts say together; `undefined`: still being read. */
export function questionChecksOf(facts: ReadonlyArray<WaitingFacts | null | undefined>): {
  readonly checks: ReadonlyArray<QuestionCheck> | null;
  readonly unreadable: boolean;
} {
  const checks: QuestionCheck[] = [];
  let known = true;
  let unreadable = false;
  for (const read of facts) {
    if (read === undefined) known = false;
    // `null`: a T3 that does not send them. It flags nothing, as before.
    else if (read?.questionChecks.state === "unreadable") unreadable = true;
    else if (read) checks.push(...read.questionChecks.questions);
  }
  return { checks: known && !unreadable ? checks : null, unreadable };
}

/** Since when a version is out, as far as the connected machines saw: the first that ran it. */
export function versionSince(
  version: string,
  facts: ReadonlyArray<WaitingFacts | null | undefined>,
): number | null {
  const seen = facts.flatMap((read) =>
    read?.build?.version === version ? [read.build.since] : [],
  );
  return seen.length === 0 ? null : Math.min(...seen);
}
