/**
 * Fork (issue 808): the answer card's form, pure: the options picked and the text typed per
 * question, the answers that go to the server, and what the card says after a press.
 */
import type { RoleQuestionActionAnswer, RoleQuestionCard } from "@t3tools/contracts/rpc";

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

/**
 * A press on an option: a multi-select toggles it, a single-select picks it (again: unpicks). A
 * single-select takes one answer, so a pick replaces typed text, and typed text the pick.
 */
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
  const text = question.multiSelect === true || picked.length === 0 ? now.text : "";
  return { ...draft, [question.id]: { picked, text } };
}

export function typeAnswer(
  draft: RoleQuestionDraft,
  question: Question,
  text: string,
): RoleQuestionDraft {
  const { picked } = draftOf(draft, question.id);
  const keepsPick = question.multiSelect === true || text.trim().length === 0;
  return { ...draft, [question.id]: { picked: keepsPick ? picked : [], text } };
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

/** What the card says after a press; `over`: the question takes no more answers. */
export interface ActionNote {
  readonly text: string;
  readonly over: boolean;
}

/**
 * After a press: `null` when it did what it says (the card goes), else the card's note: for another
 * try, or why this press did nothing when the question was closed before it.
 */
export function actionNote(
  press: "answer" | "dismiss",
  state: RoleQuestionActionAnswer["state"],
): ActionNote | null {
  const again = (text: string) => ({ text, over: false });
  const over = (text: string) => ({ text, over: true });
  switch (state) {
    case "answered":
    case "dismissed":
      return null;
    case "already_answered":
      return over(
        "This question already has an answer, and that one stands. Nothing was sent now.",
      );
    case "withdrawn":
    case "unknown":
      return press === "dismiss"
        ? null
        : over("This question was closed before your answer. Nothing was sent.");
    case "empty":
      return again("Answer at least one question.");
    case "unknown_question":
      return again("This question changed. Reload the thread and answer again.");
    case "unsent":
      return again("The answer could not be sent to the thread. Nothing changed; try again.");
    case "unreadable":
      return again(
        "The server could not save this question. Try again; an answer already sent is not sent twice.",
      );
  }
}
