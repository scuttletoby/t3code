/**
 * Fork (issue 808): the answer card's form, pure: the options picked and the text typed per
 * question, the answers that go to the server, and what the card says after a press.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { RoleQuestionActionAnswer, RoleQuestionCard } from "@t3tools/contracts";

type Question = RoleQuestionCard["questions"][number];

/** One question's form: the option labels picked, and the text typed (its own answer). */
export interface QuestionDraft {
  readonly picked: ReadonlyArray<string>;
  readonly text: string;
}
export type RoleQuestionDraft = Readonly<Record<string, QuestionDraft>>;

const EMPTY: QuestionDraft = { picked: [], text: "" };

export const draftOf = (draft: RoleQuestionDraft, questionId: string): QuestionDraft =>
  draft[questionId] ?? EMPTY;

/** Whether the card shows a text field: a question with no options, or one that allows its own. */
export const takesText = (question: Question): boolean =>
  question.options.length === 0 || question.allowCustomAnswer !== false;

/** A press on an option: a multi-select toggles it, a single-select picks it (again: unpicks). */
export function pickOption(
  draft: RoleQuestionDraft,
  question: Question,
  label: string,
): RoleQuestionDraft {
  const now = draftOf(draft, question.id);
  const had = now.picked.includes(label);
  const picked =
    question.multiSelect === true
      ? had
        ? now.picked.filter((each) => each !== label)
        : [...now.picked, label]
      : had
        ? []
        : [label];
  return { ...draft, [question.id]: { ...now, picked } };
}

export function typeAnswer(
  draft: RoleQuestionDraft,
  questionId: string,
  text: string,
): RoleQuestionDraft {
  return { ...draft, [questionId]: { ...draftOf(draft, questionId), text } };
}

/**
 * What goes to the server: per question with an answer, its picked labels and typed text (one
 * value alone as a string, more as a list). A question left blank is left out; the thread's
 * message reads "(no answer)" for it.
 */
export function answersOf(
  questions: ReadonlyArray<Question>,
  draft: RoleQuestionDraft,
): Record<string, string | ReadonlyArray<string>> {
  const answers: Record<string, string | ReadonlyArray<string>> = {};
  for (const question of questions) {
    const { picked, text } = draftOf(draft, question.id);
    const typed = takesText(question) ? text.trim() : "";
    const values = typed.length > 0 ? [...picked, typed] : picked;
    if (values.length === 0) continue;
    answers[question.id] = values.length === 1 ? values[0]! : values;
  }
  return answers;
}

/** Answer is pressable once one question has an answer (the server refuses an empty one). */
export const hasAnswer = (questions: ReadonlyArray<Question>, draft: RoleQuestionDraft): boolean =>
  Object.keys(answersOf(questions, draft)).length > 0;

/**
 * After a press: `null` when the card goes (sent, dismissed, or closed before), else what it says
 * and keeps the card for another try.
 */
export function actionNote(state: RoleQuestionActionAnswer["state"]): string | null {
  switch (state) {
    case "answered":
    case "dismissed":
    case "already_answered":
    case "withdrawn":
    case "unknown":
      return null;
    case "empty":
      return "Answer at least one question.";
    case "unknown_question":
      return "This question changed. Reload the thread and answer again.";
    case "unsent":
      return "The answer could not be sent to the thread. Nothing changed; try again.";
    case "unreadable":
      return "The server could not save this question. Try again; an answer already sent is not sent twice.";
  }
}
