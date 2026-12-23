/**
 * Fork (issue 810, step 1): a delegated child's report against the records. Pure: the report, the
 * brief and what the records say about what the report names go in; typed mismatches come out, so
 * the same inputs always give the same answer. Only facts a record can prove are checked.
 */

/** What a report claims. */
export interface ReportClaims {
  /** Its last `PR <full URL>, head <SHA>, checks and reviews <state>` line. */
  readonly pr?: {
    readonly host: string;
    /** `owner/name`, as the URL spells it. */
    readonly repository: string;
    readonly number: number;
    readonly head: string;
    /** `green`: the state says the checks passed and names nothing else; `other`: anything else. */
    readonly checks: "green" | "other";
  };
  /** The brief items it answers with an `N. done` or `N. not done: why` line. */
  readonly items: ReadonlySet<number>;
  /** The comments it names by URL (`#issuecomment-N`), once each. */
  readonly comments: ReadonlyArray<{ readonly id: string; readonly url: string }>;
}

/** The PR as the forge showed it; absent from the input: not read, so nothing is claimed. */
export type PullRequestFacts =
  | { readonly found: false }
  | {
      readonly found: true;
      readonly head: string | null;
      /** The forge's check state of the head; null: none known. */
      readonly checks: "passing" | "failing" | "pending" | null;
      /** Heads the PR had before, from the head ledger. */
      readonly earlierHeads: ReadonlyArray<string>;
    };

export type CommentFacts =
  | { readonly found: false }
  | { readonly found: true; readonly author: string | null; readonly createdAt: string };

export interface ReportRecords {
  readonly pr?: PullRequestFacts;
  /** By comment id; a comment not here was not read. */
  readonly comments: ReadonlyMap<string, CommentFacts>;
  /** The login this machine posts as; null: not known, so no author is checked. */
  readonly login: string | null;
  /** When the task started (ISO); null: not known, so no comment is too old. */
  readonly startedAt: string | null;
}

export type ReportMismatch =
  | { readonly kind: "pr_missing"; readonly pr: string }
  | {
      readonly kind: "head_mismatch";
      readonly pr: string;
      readonly reported: string;
      readonly head: string;
    }
  | {
      readonly kind: "checks_mismatch";
      readonly pr: string;
      readonly head: string;
      readonly checks: "failing" | "pending";
    }
  | { readonly kind: "item_not_reported"; readonly item: number }
  | { readonly kind: "comment_missing"; readonly url: string }
  | { readonly kind: "comment_not_own"; readonly url: string; readonly author: string | null }
  | { readonly kind: "comment_before_task"; readonly url: string; readonly createdAt: string };

const PR_LINE =
  /\bPR\s+<?(https?:\/\/[^\s/]+)\/([^\s/]+\/[^\s/]+)\/pull\/(\d+)[^\s,]*?>?,?\s+head\s+([0-9a-f]{7,64})\b(.*)$/iu;
const CHECKS = /checks(?:\s+and\s+reviews)?\s*:?\s*(.*)$/iu;
const GREEN = /\b(?:green|pass(?:ed|es|ing)?|success(?:ful)?)\b/iu;
/** A word that makes a state more than green: something is red, running or not done. */
const NOT_ONLY_GREEN =
  /\b(?:red|fail\w*|pending|running|queued|waiting|progress|not|no|cancel\w*|block\w*|error\w*)\b/iu;
const ITEM_LINE = /^\s*(?:[-*]\s+)?(\d+)\s*[.):]\s*(?:not\s+)?done\b/iu;
const BRIEF_ITEM = /^(\d+)[.)]\s+\S/u;
const FENCE = /^\s*(?:```|~~~)/u;
const COMMENT_URL = /https?:\/\/[^\s<>()`'"]+#issuecomment-(\d+)\b/giu;

/** A line without its markdown emphasis and code marks. */
const plain = (line: string) => line.replace(/[*_`]/gu, "");

export function parseReport(report: string): ReportClaims {
  const lines = report.split(/\r?\n/u).map(plain);
  let pr: ReportClaims["pr"];
  for (const line of lines) {
    const match = PR_LINE.exec(line);
    if (match === null) continue;
    const state = CHECKS.exec(match[5]!)?.[1] ?? "";
    pr = {
      host: new URL(match[1]!).host.toLowerCase(),
      repository: match[2]!,
      number: Number(match[3]),
      head: match[4]!.toLowerCase(),
      checks: GREEN.test(state) && !NOT_ONLY_GREEN.test(state) ? "green" : "other",
    };
  }
  const items = new Set<number>();
  for (const line of lines) {
    const match = ITEM_LINE.exec(line);
    if (match !== null) items.add(Number(match[1]));
  }
  const comments = new Map<string, string>();
  for (const match of report.matchAll(COMMENT_URL)) {
    if (!comments.has(match[1]!)) comments.set(match[1]!, match[0]);
  }
  return {
    ...(pr === undefined ? {} : { pr }),
    items,
    comments: [...comments].map(([id, url]) => ({ id, url })),
  };
}

/** The brief's top-level numbered items (a line that starts with `N.` or `N)`), outside code. */
function briefItems(brief: string): ReadonlyArray<number> {
  const items = new Set<number>();
  let code = false;
  for (const line of brief.split(/\r?\n/u)) {
    if (FENCE.test(line)) code = !code;
    else if (!code) {
      const match = BRIEF_ITEM.exec(plain(line));
      if (match !== null) items.add(Number(match[1]));
    }
  }
  return [...items].toSorted((a, b) => a - b);
}

/** A reported head names a commit when it is that commit's start (a short SHA). */
const names = (reported: string, head: string | null) =>
  head !== null && head.toLowerCase().startsWith(reported);

export function checkReport(input: {
  readonly report: string;
  readonly brief: string | null;
  readonly records: ReportRecords;
}): ReadonlyArray<ReportMismatch> {
  const { records } = input;
  const claims = parseReport(input.report);
  const out: ReportMismatch[] = [];
  const pr = claims.pr;
  const facts = records.pr;
  if (pr !== undefined && facts !== undefined) {
    const id = `${pr.repository}#${pr.number}`.toLowerCase();
    if (!facts.found) out.push({ kind: "pr_missing", pr: id });
    // A head the read did not show proves nothing against the report: no claim either way.
    else if (facts.head !== null) {
      const head = facts.head;
      if (names(pr.head, head)) {
        if (pr.checks === "green" && (facts.checks === "failing" || facts.checks === "pending")) {
          out.push({ kind: "checks_mismatch", pr: id, head, checks: facts.checks });
        }
      } else if (!facts.earlierHeads.some((earlier) => names(pr.head, earlier))) {
        // A head the PR had before was superseded by a later push: no mismatch.
        out.push({ kind: "head_mismatch", pr: id, reported: pr.head, head });
      }
    }
  }
  for (const item of input.brief === null ? [] : briefItems(input.brief)) {
    if (!claims.items.has(item)) out.push({ kind: "item_not_reported", item });
  }
  for (const { id, url } of claims.comments) {
    const comment = records.comments.get(id);
    if (comment === undefined) continue;
    if (!comment.found) out.push({ kind: "comment_missing", url });
    else if (
      records.login !== null &&
      comment.author?.toLowerCase() !== records.login.toLowerCase()
    ) {
      out.push({ kind: "comment_not_own", url, author: comment.author });
    } else if (
      records.startedAt !== null &&
      Date.parse(comment.createdAt) < Date.parse(records.startedAt)
    ) {
      out.push({ kind: "comment_before_task", url, createdAt: comment.createdAt });
    }
  }
  return out;
}

/** A mismatch in plain words, for the event's evidence. */
export function mismatchText(mismatch: ReportMismatch): string {
  switch (mismatch.kind) {
    case "pr_missing":
      return `PR ${mismatch.pr} does not exist`;
    case "head_mismatch":
      return `PR ${mismatch.pr} head is ${mismatch.head}, not the reported ${mismatch.reported}, which it never had`;
    case "checks_mismatch":
      return `the report says checks passed, but they are ${mismatch.checks} on PR ${mismatch.pr} head ${mismatch.head}`;
    case "item_not_reported":
      return `brief item ${mismatch.item} not reported`;
    case "comment_missing":
      return `comment ${mismatch.url} does not exist`;
    case "comment_not_own":
      return `comment ${mismatch.url} was posted by ${mismatch.author ?? "an unknown account"}, not this machine's login`;
    case "comment_before_task":
      return `comment ${mismatch.url} was posted at ${mismatch.createdAt}, before the task started`;
  }
}
