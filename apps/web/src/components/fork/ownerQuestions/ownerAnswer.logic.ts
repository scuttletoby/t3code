/**
 * Fork (Inbox, fork issue 887 row 5): post the comment and remove the waiting label only
 * when the rule in contracts reads the comment as a decision (owner decision in issue 829).
 */
import {
  type IssueDetail,
  isOwnerDecision,
  labelEventsOf,
  ownerDecisionText,
  type OwnerQuestionRule,
  ownerQuestionStatus,
} from "@t3tools/contracts";

/** The comment the answer box posts, or null for an empty answer. */
export function ownerDecisionBody(answer: string, rule: OwnerQuestionRule): string | null {
  const text = answer.trim();
  if (text === "") return null;
  return ownerDecisionText(text, rule) !== null || isOwnerDecision(text, rule)
    ? text
    : `${rule.decisionPrefix}: ${text}`;
}

export function ownerAnswerWarning(
  body: string | null,
  rule: OwnerQuestionRule,
): "when" | "decision" | null {
  if (body === null || isOwnerDecision(body, rule)) return null;
  return /^(?:later|parked)\b/i.test(ownerDecisionText(body, rule) ?? "") ? "when" : "decision";
}

/** Only a posted decision can hide the row while the tracker refreshes. */
export function shouldHideAfterPost(
  posted: boolean,
  warning: ReturnType<typeof ownerAnswerWarning>,
): boolean {
  return posted && warning === null;
}

/**
 * The issue's labels once answered, the whole set as trackers write it; null when the issue does
 * not carry the rule's label (a question asked by title), so no label write is sent.
 */
export function labelsAfterAnswer(
  labels: ReadonlyArray<{ readonly name: string }>,
  rule: OwnerQuestionRule,
): ReadonlyArray<string> | null {
  const waiting = rule.label.toLowerCase();
  const kept = labels.filter((label) => label.name.toLowerCase() !== waiting);
  return kept.length === labels.length ? null : kept.map((label) => label.name);
}

/** What posting an answer did; `labelLeft` says why the waiting label is still on, if it is. */
export type OwnerAnswerOutcome<F> =
  | { readonly kind: "not-posted"; readonly failure: F }
  | {
      readonly kind: "posted";
      readonly labelLeft: null | { readonly reason: "not-allowed" } | { readonly failure: F };
    };

/**
 * Posts the comment, then takes the waiting label off only for a decision: the comment first, so a failed post never
 * strips the label from a question still waiting; no label write when the issue has no label.
 */
export async function postOwnerAnswer<F extends { readonly _tag: "Failure" }>(input: {
  readonly body: string;
  readonly labels: ReadonlyArray<{ readonly name: string }>;
  readonly rule: OwnerQuestionRule;
  readonly mayChangeLabels: boolean;
  readonly comment: (body: string) => Promise<F | { readonly _tag: "Success" }>;
  readonly setLabels: (labels: ReadonlyArray<string>) => Promise<F | { readonly _tag: "Success" }>;
}): Promise<OwnerAnswerOutcome<F>> {
  const posted = await input.comment(input.body);
  if (posted._tag === "Failure") return { kind: "not-posted", failure: posted };
  if (!isOwnerDecision(input.body, input.rule)) return { kind: "posted", labelLeft: null };
  const labels = labelsAfterAnswer(input.labels, input.rule);
  if (labels === null) return { kind: "posted", labelLeft: null };
  if (!input.mayChangeLabels) return { kind: "posted", labelLeft: { reason: "not-allowed" } };
  const written = await input.setLabels(labels);
  return {
    kind: "posted",
    labelLeft: written._tag === "Failure" ? { failure: written } : null,
  };
}

/**
 * How posting one answer ended. Nothing was posted for any `why`, except that `unknown` cannot say
 * (the connection closed before the tracker's answer came): the next try reads the issue first, so
 * an answer that did arrive is found there and not posted again.
 */
export type AnswerEnd<F> =
  | Extract<OwnerAnswerOutcome<F>, { kind: "posted" }>
  | {
      readonly kind: "not-posted";
      readonly why: "unread" | "closed" | "answered" | "changed" | "not-allowed";
    }
  | { readonly kind: "not-posted"; readonly why: "refused" | "unknown"; readonly failure: F };

/** Does the issue still ask what was shown? */
const asksTheSame = (shown: IssueDetail, fresh: IssueDetail) =>
  shown.title === fresh.title && shown.body === fresh.body;

/**
 * Posts an answer to the question as it was shown: the issue is read again first, so a question
 * answered, closed or changed meanwhile (here, in another window, by a run that stopped half-way)
 * gets no second or wrong answer.
 */
export async function answerQuestion<F extends { readonly _tag: "Failure" }>(
  input: Omit<Parameters<typeof postOwnerAnswer<F>>[0], "labels" | "mayChangeLabels"> & {
    readonly shown: IssueDetail;
    readonly read: () => Promise<IssueDetail | null>;
    readonly access: (fresh: IssueDetail) => {
      readonly comment: boolean;
      readonly labels: boolean;
    };
    readonly outcomeUnknown: (failure: F) => boolean;
  },
): Promise<AnswerEnd<F>> {
  const fresh = await input.read();
  if (fresh === null || fresh.commentsUnavailable) return { kind: "not-posted", why: "unread" };
  if (fresh.state.category !== "open") return { kind: "not-posted", why: "closed" };
  const status = ownerQuestionStatus(
    fresh,
    fresh.comments,
    input.rule,
    labelEventsOf(fresh.events),
  );
  if (status === "answered") return { kind: "not-posted", why: "answered" };
  if (status !== "waiting" || !asksTheSame(input.shown, fresh))
    return { kind: "not-posted", why: "changed" };
  const access = input.access(fresh);
  if (!access.comment) return { kind: "not-posted", why: "not-allowed" };
  const end = await postOwnerAnswer<F>({
    body: input.body,
    labels: fresh.labels,
    rule: input.rule,
    mayChangeLabels: access.labels,
    comment: input.comment,
    setLabels: input.setLabels,
  });
  if (end.kind === "posted") return end;
  return {
    ...end,
    why: input.outcomeUnknown(end.failure) ? "unknown" : "refused",
  };
}

/**
 * "Accept all": one answer after the other, each ending told at once. A stop takes effect before
 * the next one; what was not posted stays to do.
 */
export async function answerEach<Item, End>(
  items: ReadonlyArray<Item>,
  run: {
    readonly answer: (item: Item) => Promise<End>;
    readonly stopped: () => boolean;
    readonly ended: (item: Item, end: End) => void;
  },
): Promise<void> {
  for (const item of items) {
    if (run.stopped()) return;
    run.ended(item, await run.answer(item));
  }
}
