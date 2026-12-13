/**
 * Fork (issue 808): the answer card's three calls to the app's own server (the primary
 * environment): a role thread's open kept questions, the person's answer and a dismissal. A thread
 * on another environment has none here.
 */
import {
  ROLE_QUESTION_ANSWER_PATH,
  ROLE_QUESTION_DISMISS_PATH,
  ROLE_QUESTIONS_PATH,
  RoleQuestionActionAnswer,
  type RoleQuestionCard,
  RoleQuestionsRead,
  type ScopedThreadRef,
} from "@t3tools/contracts";
import * as Schema from "effect/Schema";

import { readPrimaryEnvironmentId } from "../../../state/environments";
import { primaryFetch } from "../playtest/playtestApi";

const decodeRead = Schema.decodeUnknownOption(RoleQuestionsRead);
const decodeAction = Schema.decodeUnknownOption(RoleQuestionActionAnswer);

export type RoleQuestionsFetch =
  /** The thread is on another environment: this app cannot ask its server. */
  | { readonly type: "elsewhere" }
  /** An older server without the route, a refused or failed call, or an unreadable store. */
  | { readonly type: "failed" }
  | { readonly type: "read"; readonly questions: ReadonlyArray<RoleQuestionCard> };

export async function readRoleQuestions(
  threadRef: ScopedThreadRef,
  signal?: AbortSignal,
): Promise<RoleQuestionsFetch> {
  const primary = readPrimaryEnvironmentId();
  if (primary === null) return { type: "failed" };
  if (primary !== threadRef.environmentId) return { type: "elsewhere" };
  try {
    const response = await primaryFetch(ROLE_QUESTIONS_PATH, {
      method: "GET",
      searchParams: { threadId: threadRef.threadId },
      ...(signal ? { signal } : {}),
    });
    if (!response.ok) return { type: "failed" };
    const read = decodeRead(await response.json());
    if (read._tag === "None" || read.value.state !== "read") return { type: "failed" };
    if (read.value.threadId !== threadRef.threadId) return { type: "failed" };
    return { type: "read", questions: read.value.questions };
  } catch {
    return { type: "failed" };
  }
}

/** What the server did with a press; throws when it could not be asked or answered oddly. */
async function act(path: string, body: unknown): Promise<RoleQuestionActionAnswer["state"]> {
  const response = await primaryFetch(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  const answer = decodeAction(await response.json());
  if (answer._tag === "None") throw new Error("The server's answer could not be read.");
  return answer.value.state;
}

export const answerRoleQuestion = (
  id: string,
  answers: Readonly<Record<string, string | ReadonlyArray<string>>>,
) => act(ROLE_QUESTION_ANSWER_PATH, { id, answers });

export const dismissRoleQuestion = (id: string) => act(ROLE_QUESTION_DISMISS_PATH, { id });
