/**
 * Fork (issue 808): the answer card's three calls, to the machine that holds the role thread (fork
 * issue 2269: any connected machine, over its `fork.ownerRead` / `fork.ownerAct`): its open kept
 * questions, the person's answer and a dismissal.
 */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { RoleQuestionActionAnswer, RoleQuestionCard } from "@t3tools/contracts/rpc";

import { actOwnerView, readOwnerView } from "../ownerViews/ownerViewsApi";

export type RoleQuestionsFetch =
  /** Offline, an older server, a refused or failed call, or an unreadable store. */
  | { readonly type: "failed" }
  | { readonly type: "read"; readonly questions: ReadonlyArray<RoleQuestionCard> };

export async function readRoleQuestions(
  threadRef: ScopedThreadRef,
  signal?: AbortSignal,
): Promise<RoleQuestionsFetch> {
  const answer = await readOwnerView(
    threadRef.environmentId,
    { view: "roleQuestions", threadId: threadRef.threadId },
    signal ? { signal } : {},
  );
  if (answer === null || answer === "not_run" || answer.questions.state !== "read")
    return { type: "failed" };
  if (answer.questions.threadId !== threadRef.threadId) return { type: "failed" };
  return { type: "read", questions: answer.questions.questions };
}

export async function answerRoleQuestion(
  environmentId: EnvironmentId,
  id: string,
  answers: Readonly<Record<string, string | ReadonlyArray<string>>>,
): Promise<RoleQuestionActionAnswer["state"]> {
  const answer = await actOwnerView(environmentId, { act: "roleAnswer", id, answers });
  if (answer.act !== "roleAnswer") throw new Error("The machine's answer could not be read.");
  return answer.answer.state;
}

export async function dismissRoleQuestion(
  environmentId: EnvironmentId,
  id: string,
): Promise<RoleQuestionActionAnswer["state"]> {
  const answer = await actOwnerView(environmentId, { act: "roleDismiss", id });
  if (answer.act !== "roleDismiss") throw new Error("The machine's answer could not be read.");
  return answer.answer.state;
}
