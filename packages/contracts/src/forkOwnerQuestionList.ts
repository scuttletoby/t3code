/**
 * Fork: what "Waiting on you" lists, on the web page and the phone alike. It reads upstream's issue
 * listing (the repositories T3 already lists for each project, none named here) and keeps the
 * issues the owner-question rule (forkOwnerQuestions.ts) says wait on the owner.
 */
import type { EnvironmentId } from "./baseSchemas.ts";
import {
  isOwnerQuestion,
  type OwnerDecisionComment,
  type OwnerQuestionLabelEvent,
  type OwnerQuestionRule,
  ownerQuestionStatus,
  ownerQuestionTitleForms,
} from "./forkOwnerQuestions.ts";
import type { IssueEvent, IssueListEntry, IssueListInput, IssueListResult } from "./issue.ts";

/** One listing asked of one server, as the apps' issue-list atoms take it. */
export interface OwnerQuestionListTarget {
  readonly environmentId: EnvironmentId;
  readonly input: IssueListInput;
}

/** A listed issue with the server that listed it. */
export interface OwnerQuestionEntry extends IssueListEntry {
  readonly environmentId: EnvironmentId;
}

/** Rows per repository a listing reads, the most the tracker API gives in one page. */
export const OWNER_QUESTION_LIST_LIMIT = 200;

/** Every open issue, newest first; the rule picks the questions, as titles cannot be searched. */
const OWNER_QUESTION_LIST_INPUT: IssueListInput = {
  state: "open",
  limit: OWNER_QUESTION_LIST_LIMIT,
  sort: "updated",
};

/**
 * Two listings per connected server that can list issues, across all of its projects: every open
 * issue (`all`, which finds the questions asked by title), and the open issues carrying the rule's
 * label (`labelled`), so a labelled question is found even in a repository with more open issues
 * than one listing reads.
 */
export function ownerQuestionTargets(
  environmentIds: ReadonlyArray<EnvironmentId>,
  rule: OwnerQuestionRule,
): {
  readonly all: ReadonlyArray<OwnerQuestionListTarget>;
  readonly labelled: ReadonlyArray<OwnerQuestionListTarget>;
} {
  const labelledInput: IssueListInput = { ...OWNER_QUESTION_LIST_INPUT, labels: [rule.label] };
  return {
    all: environmentIds.map((environmentId) => ({
      environmentId,
      input: OWNER_QUESTION_LIST_INPUT,
    })),
    labelled: environmentIds.map((environmentId) => ({ environmentId, input: labelledInput })),
  };
}

/** One listing as the page holds it: what it asked, what answered, and the first server error. */
export interface OwnerQuestionListing {
  readonly targets: ReadonlyArray<OwnerQuestionListTarget>;
  readonly answers: ReadonlyArray<readonly [EnvironmentId, IssueListResult]>;
  readonly error: string | null;
}

/** A repository whose listing stopped at the limit; `labelled` when it was the labelled one. */
export interface CutScope {
  readonly host: string;
  readonly scope: string;
  readonly labelled: boolean;
}

/**
 * What the listings did not read: servers with no answer yet, a server or project that failed, and
 * repositories cut at the limit (a listing names each one with more rows in `nextCursors`).
 */
export interface ListingGaps {
  readonly unread: ReadonlyArray<EnvironmentId>;
  readonly failed: boolean;
  readonly cut: ReadonlyArray<CutScope>;
}

export function listingGaps(listings: {
  readonly all: OwnerQuestionListing;
  readonly labelled: OwnerQuestionListing;
}): ListingGaps {
  const unread = new Set<EnvironmentId>();
  let failed = false;
  const cut: CutScope[] = [];
  const seenCuts = new Set<string>();
  for (const [which, listing] of [
    ["all", listings.all],
    ["labelled", listings.labelled],
  ] as const) {
    const answered = new Set(listing.answers.map(([environmentId]) => environmentId));
    for (const target of listing.targets) {
      if (!answered.has(target.environmentId)) unread.add(target.environmentId);
    }
    if (listing.error !== null) failed = true;
    for (const [, answer] of listing.answers) {
      if (answer.errors.length > 0) failed = true;
      // A cursor's key lowercases the scope; the listing's scopes keep the name as it is written.
      const named = new Map(
        (answer.scopes ?? []).flatMap((ref) =>
          ref.host === undefined
            ? []
            : [[`${ref.host} ${ref.scope}`.toLowerCase(), { host: ref.host, scope: ref.scope }]],
        ),
      );
      for (const key of Object.keys(answer.nextCursors)) {
        // Keyed `"<host> <scope>"`.
        const space = key.indexOf(" ");
        const ref = named.get(key.toLowerCase());
        const host = ref?.host ?? (space < 0 ? "" : key.slice(0, space));
        const scope = ref?.scope ?? key.slice(space + 1);
        const id = `${which}\u0000${key.toLowerCase()}`;
        if (seenCuts.has(id)) continue;
        seenCuts.add(id);
        cut.push({ host, scope, labelled: which === "labelled" });
      }
    }
  }
  return { unread: [...unread], failed, cut };
}

/** True when every server answered every listing in full: only then can nothing be waiting. */
export function readInFull(gaps: ListingGaps): boolean {
  return gaps.unread.length === 0 && !gaps.failed && gaps.cut.length === 0;
}

/** What the rule reads of one question's detail: its comments and the times a label went on. */
export interface OwnerQuestionRead {
  readonly comments: ReadonlyArray<OwnerDecisionComment>;
  readonly labelEvents: ReadonlyArray<OwnerQuestionLabelEvent>;
}

/** The `labeled` events of a detail, as the rule reads them; a deleted actor counts as a person. */
export function labelEventsOf(
  events: ReadonlyArray<Pick<IssueEvent, "kind" | "detail" | "actor" | "createdAt">>,
): ReadonlyArray<OwnerQuestionLabelEvent> {
  return events.flatMap((event) =>
    event.kind === "labeled"
      ? [{ label: event.detail, byBot: event.actor?.isBot === true, createdAt: event.createdAt }]
      : [],
  );
}

/** The page's help text: which issues ask the owner, worded from the rule itself. */
export function ownerQuestionRuleText(rule: OwnerQuestionRule): string {
  const forms = ownerQuestionTitleForms(rule).map((form) => `"${form}"`);
  const titles =
    forms.length <= 1
      ? (forms[0] ?? "")
      : `${forms.slice(0, -1).join(", ")} or ${forms[forms.length - 1]}`;
  return titles === ""
    ? `An issue asks you when it carries the label ${rule.label}.`
    : `An issue asks you when its title starts with ${titles}, or it carries the label ${rule.label}.`;
}

/**
 * The open owner questions among the listed issues, newest first. An issue that two projects or two
 * servers both list (the same repository) is kept once, from the first server that listed it.
 */
export function ownerQuestionCandidates(
  answers: ReadonlyArray<readonly [EnvironmentId, IssueListResult]>,
  rule: OwnerQuestionRule,
): ReadonlyArray<OwnerQuestionEntry> {
  const seen = new Set<string>();
  const candidates: OwnerQuestionEntry[] = [];
  for (const [environmentId, answer] of answers) {
    for (const entry of answer.entries) {
      if (entry.state.category !== "open" || !isOwnerQuestion(entry, rule)) continue;
      const id = entry.url.toLowerCase();
      if (seen.has(id)) continue;
      seen.add(id);
      candidates.push({ ...entry, environmentId });
    }
  }
  return [...candidates].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

/**
 * The questions still waiting, by the action's rule (rule-cases.json): a decision from someone who
 * may decide takes one off unless a person put the label back after it. GitHub's issue read gives
 * each decision comment its `authorAssociation`; a tracker that does not say is judged by the words
 * alone. `checking` counts the ones not read yet.
 */
export function waitingOnYou<Entry extends OwnerQuestionEntry>(
  candidates: ReadonlyArray<Entry>,
  readOf: (candidate: Entry) => OwnerQuestionRead | undefined,
  rule: OwnerQuestionRule,
): { readonly waiting: ReadonlyArray<Entry>; readonly checking: number } {
  const waiting: Entry[] = [];
  let checking = 0;
  for (const candidate of candidates) {
    const read = readOf(candidate);
    const status = ownerQuestionStatus(candidate, read?.comments, rule, read?.labelEvents);
    if (status === "waiting") waiting.push(candidate);
    if (status === "unknown") checking += 1;
  }
  return { waiting, checking };
}
