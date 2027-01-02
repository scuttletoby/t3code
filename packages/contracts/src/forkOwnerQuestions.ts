/**
 * Fork: the owner-question rule, written once. Which issues ask the owner something, and which
 * comment answers one. The web's "Waiting on you" page reads it, and later the server's agent tools
 * do too; neither keeps a copy. The defaults are the owner's wording; a project will be able to
 * rename them in its own config.
 */

/** How a project marks an owner question and its answer. */
export interface OwnerQuestionRule {
  /** An issue carrying this label waits on the owner, whatever its title. Case does not matter. */
  readonly label: string;
  /** A title starting with one of these asks the owner (`Owner question: ...`). */
  readonly titlePrefixes: ReadonlyArray<string>;
  /** A title like `<Topic> Q<n>: ...` (`Issues page Q1: ...`) asks the owner too. */
  readonly topicQuestionTitles: boolean;
  /**
   * A comment starting with this, then an optional ISO date, then `:` or ` (`, answers the question
   * (`Owner decision: ...`, `Owner decision (in chat): ...`, `Owner decision 2026-11-14: ...`).
   * `Owner decision needed` does not.
   */
  readonly decisionPrefix: string;
}

export const DEFAULT_OWNER_QUESTION_RULE: OwnerQuestionRule = {
  label: "status:needs-owner-decision",
  titlePrefixes: ["Owner question"],
  topicQuestionTitles: true,
  decisionPrefix: "Owner decision",
};

/** What the rule reads of an issue; a listing's row and a detail both have it. */
export interface OwnerQuestionIssue {
  readonly title: string;
  readonly labels: ReadonlyArray<{ readonly name: string }>;
  readonly state: { readonly category: "open" | "closed" };
}

// A topic of a few words, then ` Q<n>:`. Bounded, so a long title costs nothing.
const TOPIC_QUESTION = /^[^\s:][^:\n]{0,80} Q\d{1,3}:/;
/** How the help text writes the topic-question form that `TOPIC_QUESTION` matches. */
const TOPIC_QUESTION_FORM = "<Topic> Q<n>:";

/** The title forms the rule asks by, as help text names them: the prefixes, then the topic form. */
export function ownerQuestionTitleForms(rule: OwnerQuestionRule): ReadonlyArray<string> {
  return rule.topicQuestionTitles
    ? [...rule.titlePrefixes, TOPIC_QUESTION_FORM]
    : rule.titlePrefixes;
}

const startsWithWord = (text: string, prefix: string): boolean => {
  const head = text.slice(0, prefix.length);
  if (head.toLowerCase() !== prefix.toLowerCase()) return false;
  // `Owner question:` asks; `Owner questions are...` does not.
  return !/[\p{L}\p{N}]/u.test(text.charAt(prefix.length));
};

const hasRuleLabel = (issue: OwnerQuestionIssue, rule: OwnerQuestionRule): boolean => {
  const label = rule.label.toLowerCase();
  return issue.labels.some((entry) => entry.name.toLowerCase() === label);
};

/** True when the issue asks the owner something, open or not. */
export function isOwnerQuestion(issue: OwnerQuestionIssue, rule: OwnerQuestionRule): boolean {
  if (hasRuleLabel(issue, rule)) return true;
  const title = issue.title.trim();
  if (rule.titlePrefixes.some((prefix) => startsWithWord(title, prefix))) return true;
  return rule.topicQuestionTitles && TOPIC_QUESTION.test(title);
}

// The day a decision may carry after its prefix (`Owner decision 2026-11-14: ...`).
const DECISION_DATE = /^ \d{4}-\d{2}-\d{2}/;

/** Preserve a typed decision prefix even when its text still needs clarification. */
export function ownerDecisionText(body: string, rule: OwnerQuestionRule): string | null {
  const text = body.trimStart().replace(/^\*\*|^__/, "");
  const prefix = rule.decisionPrefix;
  if (text.slice(0, prefix.length).toLowerCase() !== prefix.toLowerCase()) return null;
  const rest = text
    .slice(prefix.length)
    .replace(/^\*\*|^__/, "")
    .replace(DECISION_DATE, "")
    .replace(/^\*\*|^__/, "");
  return (
    /^(?: \([^)\n]+\))?:(?:\*\*|__)?\s*(.*)/s
      .exec(rest)?.[1]
      ?.trim()
      .replace(/^[*_]+|[*_]+$/g, "")
      .trim() ?? null
  );
}

/**
 * Does this record settle the waiting row? A trusted no-question record can also retire a
 * title-based row without attributing an answer to the owner. A pause needs a return event.
 */
export function isOwnerDecision(body: string, rule: OwnerQuestionRule): boolean {
  const text = body.trimStart().replace(/^\*\*|^__/, "");
  if (
    /^waiting list: no open question[.\s]*$/i.test(text) ||
    /^waiting list: no open question\.\s+orchestrator decision:\s*\w/i.test(text)
  )
    return true;
  const value = ownerDecisionText(body, rule);
  if (!value) return false;
  // A later question does not retract a decision. A clear "yes, …" or "no, …" can also introduce a follow-up.
  const first = value.split(/[.!](?=\s|$)|[\r\n]/, 1)[0] ?? "";
  if (
    !/[\p{L}\p{N}_]/u.test(value) ||
    (first.includes("?") && !/^(?:yes|no)\s*,\s+/i.test(first)) ||
    /^(?:pending|undecided|unknown|not (?:yet|decided|sure)|no decision|needed|tbd)\b/i.test(value)
  )
    return false;
  return (
    !/^(?:later|parked)\b/i.test(value) ||
    /\b(?:when|after|until|on|ask again:)\s+#?\w/i.test(value)
  );
}

/**
 * Who may decide: GitHub's `author_association` of the repository's owner, its organisation's
 * members and its collaborators. Anyone can comment on a public repository; their "Owner decision:"
 * answers nothing.
 */
const OWNER_DECISION_ASSOCIATIONS: ReadonlyArray<string> = ["OWNER", "MEMBER", "COLLABORATOR"];

/** What the rule reads of a comment. */
export interface OwnerDecisionComment {
  readonly body: string;
  /**
   * GitHub's `author_association`. Absent when the source does not say who wrote the comment (a
   * tracker other than GitHub; T3's GitHub issue read gives it to each decision comment), and then
   * the words alone count; null (not read) decides nothing.
   */
  readonly authorAssociation?: string | null;
  /** When it was written (ISO). A decision with no time counts only while nobody asked by label. */
  readonly createdAt?: string;
}

/** True when the comment answers an owner question: the decision's words, from someone who may decide. */
export function isOwnerDecisionComment(
  comment: OwnerDecisionComment,
  rule: OwnerQuestionRule,
): boolean {
  if (
    comment.authorAssociation !== undefined &&
    !OWNER_DECISION_ASSOCIATIONS.includes(comment.authorAssociation ?? "")
  ) {
    return false;
  }
  return isOwnerDecision(comment.body, rule);
}

/**
 * One time the rule's label went on an issue (a tracker's `labeled` event). `byBot`: a bot put it
 * on (the owner-questions action labelling a question asked by title), which does not ask again.
 */
export interface OwnerQuestionLabelEvent {
  readonly label: string | null;
  readonly byBot: boolean;
  readonly createdAt: string;
}

const timeOf = (text: string | undefined, unknown: number): number => {
  const time = text === undefined ? Number.NaN : Date.parse(text);
  return Number.isNaN(time) ? unknown : time;
};

/**
 * True when a decision answers the question as it is asked now. A label a person put back after
 * the last decision asks again, so a re-asked question waits for a newer decision; a label a bot
 * put on does not. An unlabelled question is answered by any decision. A time that cannot be read
 * fails toward waiting: a decision's counts as the oldest, an asking's as the newest.
 */
export function isOwnerQuestionAnswered(
  labelled: boolean,
  comments: ReadonlyArray<OwnerDecisionComment>,
  labelEvents: ReadonlyArray<OwnerQuestionLabelEvent>,
  rule: OwnerQuestionRule,
): boolean {
  const decided = comments
    .filter((comment) => isOwnerDecisionComment(comment, rule))
    .map((comment) => timeOf(comment.createdAt, Number.NEGATIVE_INFINITY));
  if (decided.length === 0) return false;
  if (!labelled) return true;
  const label = rule.label.toLowerCase();
  const asked = labelEvents
    .filter((event) => !event.byBot && (event.label ?? "").toLowerCase() === label)
    .map((event) => timeOf(event.createdAt, Number.POSITIVE_INFINITY));
  return asked.length === 0 || Math.max(...decided) > Math.max(...asked);
}

/**
 * `waiting`: an open owner question no comment answers. `answered`: a comment answers it.
 * `unknown`: an open owner question whose comments are not read yet. `not-waiting`: closed, or not
 * an owner question.
 */
export type OwnerQuestionStatus = "waiting" | "answered" | "unknown" | "not-waiting";

export function ownerQuestionStatus(
  issue: OwnerQuestionIssue,
  comments: ReadonlyArray<OwnerDecisionComment> | undefined,
  rule: OwnerQuestionRule,
  labelEvents: ReadonlyArray<OwnerQuestionLabelEvent> = [],
): OwnerQuestionStatus {
  if (issue.state.category !== "open" || !isOwnerQuestion(issue, rule)) return "not-waiting";
  if (comments === undefined) return "unknown";
  return isOwnerQuestionAnswered(hasRuleLabel(issue, rule), comments, labelEvents, rule)
    ? "answered"
    : "waiting";
}

/** What a question's text says, by the template's labelled parts (docs/fork/owner-questions.md). */
export interface OwnerQuestionParts {
  readonly question: string | null;
  readonly recommendation: string | null;
  readonly ifNoAnswer: string | null;
  /** The issue says a yes is enough, and has a recommendation to say yes to. */
  readonly quickYes: boolean;
}

// `Recommendation: x`, `**Recommendation: x**`, `**Recommendation:** x`, `## Recommendation: x`, `## Recommendation`.
const PART =
  /^ {0,3}(#{1,6}[ \t]+)?(?:\*\*|__)?(Question|Recommendation|Options|If no answer|Not checked|Quick yes)(?:\*\*|__)?[ \t]*(:)?(?:\*\*|__)?[ \t]*(.*)$/i;
const FENCE = /^ {0,3}(`{3,}|~{3,})/;
// `yes, it can be undone` says so; a copied `yes or no` does not.
const SAYS_YES = /^yes\b(?!\s*(?:\/|or\b))/i;

/** Each part is its first line of text, on the label's own line or below it. Code blocks are not read. */
export function ownerQuestionParts(body: string): OwnerQuestionParts {
  const found = new Map<string, string>();
  let current: string | null = null;
  let fence: string | null = null;
  for (const line of body.split(/\r\n|\n|\r/)) {
    const mark = FENCE.exec(line)?.[1];
    if (fence !== null) {
      if (mark?.startsWith(fence)) fence = null;
      continue;
    }
    if (mark !== undefined) {
      fence = mark;
      current = null;
      continue;
    }
    const part = PART.exec(line);
    const rest = part?.[4]?.replace(/[*_\s]+$/, "") ?? "";
    if (part && (part[3] !== undefined || (part[1] !== undefined && rest === ""))) {
      const name = part[2]!.toLowerCase();
      // The first one counts, as a later quote or example cannot change the question.
      current = found.has(name) ? null : name;
      if (current !== null && rest !== "") {
        found.set(current, rest);
        current = null;
      }
      continue;
    }
    if (/^ {0,3}#{1,6}(?:[ \t]|$)/.test(line)) current = null;
    else if (current !== null && line.trim() !== "") {
      found.set(current, line.trim().replace(/^[-*+][ \t]+/, ""));
      current = null;
    }
  }
  const recommendation = found.get("recommendation") ?? null;
  return {
    question: found.get("question") ?? null,
    recommendation,
    ifNoAnswer: found.get("if no answer") ?? null,
    quickYes: recommendation !== null && SAYS_YES.test(found.get("quick yes") ?? ""),
  };
}

/** Since when the question waits (ms): a person's last labelling asks again, else when it was made. */
export function ownerQuestionAskedAt(
  createdAt: string,
  labelEvents: ReadonlyArray<OwnerQuestionLabelEvent>,
  rule: OwnerQuestionRule,
): number | null {
  const label = rule.label.toLowerCase();
  const asked = [
    createdAt,
    ...labelEvents
      .filter((event) => !event.byBot && (event.label ?? "").toLowerCase() === label)
      .map((event) => event.createdAt),
  ]
    .map((at) => Date.parse(at))
    .filter((at) => !Number.isNaN(at));
  return asked.length === 0 ? null : Math.max(...asked);
}
