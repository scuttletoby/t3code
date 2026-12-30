/** Which issue reads Waiting on you needs, and how to interpret a partial answer. */
import {
  labelEventsOf,
  type IssueListResult,
  type IssueSummary,
  type OwnerDecisionComment,
  type OwnerQuestionRead,
} from "@t3tools/contracts";
import { Option } from "effect";
import { AsyncResult } from "effect/reactivity";

/** A persisted list has had its errors and cursors stripped. It cannot prove completeness. */
export function needsLabelledList(
  answer: Pick<IssueListResult, "nextCursors" | "errors"> | undefined,
  failed: boolean,
) {
  return (
    failed ||
    (answer !== undefined &&
      ("saved" in answer || answer.errors.length > 0 || Object.keys(answer.nextCursors).length > 0))
  );
}

type Version = Pick<IssueSummary, "updatedAt" | "commentCount" | "labels" | "state">;

export function issueVersion(issue: Version) {
  return JSON.stringify([
    issue.updatedAt,
    issue.commentCount,
    issue.state.category,
    issue.labels.map(({ name }) => name.toLowerCase()).toSorted(),
  ]);
}

/** A search result can lag the detail just refreshed by a write. Never roll back to it. */
export function needsDetailRead(row: Version, detail: Version) {
  return (
    row.updatedAt > detail.updatedAt ||
    (row.updatedAt === detail.updatedAt && issueVersion(row) !== issueVersion(detail))
  );
}

export function verdictKey(row: Version & { readonly url: string }) {
  return JSON.stringify([row.url.toLowerCase(), issueVersion(row)]);
}

/** Only an exact revision may be hidden during a recheck. A newer detail can already
 * contain a human re-ask even before search has caught up. */
export function hideAnswered(verdict: Verdict | undefined, row: Version, detail: Version | null) {
  return (
    (verdict === "answered" && detail === null) ||
    (verdict === "posted" && (detail === null || !needsDetailRead(detail, row)))
  );
}

/** Only a known prior answer can stand in for a failed read. A saved waiting row is provisional. */
export function readOfDetail(
  result: AsyncResult.AsyncResult<
    {
      readonly comments: ReadonlyArray<OwnerDecisionComment>;
      readonly events: Parameters<typeof labelEventsOf>[0];
    },
    unknown
  >,
  saved?: Verdict,
): (OwnerQuestionRead & { readonly stale?: true }) | "unavailable" | null {
  const detail = Option.getOrNull(AsyncResult.value(result));
  if (detail != null) {
    return {
      comments: detail.comments,
      labelEvents: labelEventsOf(detail.events),
      ...(AsyncResult.isFailure(result) ? { stale: true as const } : {}),
    };
  }
  if (saved === "waiting") return { comments: [], labelEvents: [], stale: true };
  return AsyncResult.isFailure(result) && !result.waiting ? "unavailable" : null;
}

// Only a verdict for an exact listing revision survives a reload of this tab. The issue
// list itself already persists. Never save comments, permissions or answer text here.
const storageKey = "fork:owner-questions:verdicts:1";
export type Verdict = "waiting" | "answered" | "posted";
export function savedVerdicts(): Map<string, Verdict> {
  try {
    const entries = JSON.parse(sessionStorage.getItem(storageKey) ?? "[]") as unknown;
    const saved = new Map<string, Verdict>();
    if (Array.isArray(entries)) {
      for (const pair of entries) {
        if (!Array.isArray(pair)) continue;
        const [id, value] = pair;
        if (
          typeof id === "string" &&
          (value === "waiting" || value === "answered" || value === "posted")
        )
          saved.set(id, value);
      }
    }
    return saved;
  } catch {
    // Storage can be unavailable or from an interrupted write.
  }
  return new Map();
}

export function saveVerdicts(values: Map<string, Verdict>) {
  const recent = new Map([...values].slice(-500));
  try {
    sessionStorage.setItem(storageKey, JSON.stringify([...recent]));
  } catch {
    // The in-memory view still works when storage is disabled or full.
  }
  return values;
}
