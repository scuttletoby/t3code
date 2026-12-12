/**
 * Fork (issue 808): the answer card of a role thread's kept questions. A question the assistant or
 * a project orchestrator asked with `roleQuestionsWait` off is kept as an open owner question
 * (apps/server/src/fork/roleQuestion.ts); the card lists a thread's open ones, and the person's
 * answer goes to that thread once, as a message. Written by apps/server/src/fork, read by the web.
 */
import * as Schema from "effect/Schema";

import { ThreadId } from "./baseSchemas.ts";
import { OrchestrationV2UserInputQuestion } from "./orchestrationV2.ts";

/** `GET ?threadId=`: that thread's open kept questions, oldest first. */
export const ROLE_QUESTIONS_PATH = "/api/fork/role-questions";
/** `POST { id, answers }`: the person's answer, sent to the thread once. */
export const ROLE_QUESTION_ANSWER_PATH = "/api/fork/role-questions/answer";
/** `POST { id }`: the person dismisses it without an answer; nothing is sent. */
export const ROLE_QUESTION_DISMISS_PATH = "/api/fork/role-questions/dismiss";

/** One open kept question call, as its card shows it. */
export const RoleQuestionCard = Schema.Struct({
  id: Schema.String,
  threadId: ThreadId,
  role: Schema.Literals(["assistant", "orchestrator"]),
  questions: Schema.Array(OrchestrationV2UserInputQuestion),
  askedAt: Schema.String,
});
export type RoleQuestionCard = typeof RoleQuestionCard.Type;

/** A thread's open kept questions, or why they cannot be read (never shown as "none"). */
export const RoleQuestionsRead = Schema.Union([
  Schema.Struct({
    state: Schema.Literal("read"),
    threadId: ThreadId,
    questions: Schema.Array(RoleQuestionCard),
  }),
  Schema.Struct({ state: Schema.Literal("unreadable") }),
]);
export type RoleQuestionsRead = typeof RoleQuestionsRead.Type;

/** An answer: per question id, the chosen labels or the typed text. */
export const RoleQuestionAnswerBody = Schema.Struct({
  id: Schema.String,
  answers: Schema.Record(Schema.String, Schema.Union([Schema.String, Schema.Array(Schema.String)])),
});
export type RoleQuestionAnswerBody = typeof RoleQuestionAnswerBody.Type;

/** What an Answer or Dismiss press did. */
export const RoleQuestionActionAnswer = Schema.Struct({
  /**
   * `answered`: the thread got the answer as a message; `dismissed`: closed, nothing sent;
   * `already_answered` / `withdrawn`: it took no answer any more (the first answer stands, or its
   * thread ended or it was dismissed); `empty`: no question has an answer; `unknown_question`: an
   * answer names no question of it; `unknown`: no such kept question; `unsent`: the message could
   * not be sent, nothing changed; `unreadable`: its record cannot be read or written (an answer
   * already sent is not sent again: answer again to record it).
   */
  state: Schema.Literals([
    "answered",
    "dismissed",
    "already_answered",
    "withdrawn",
    "empty",
    "unknown_question",
    "unknown",
    "unsent",
    "unreadable",
  ]),
});
export type RoleQuestionActionAnswer = typeof RoleQuestionActionAnswer.Type;
