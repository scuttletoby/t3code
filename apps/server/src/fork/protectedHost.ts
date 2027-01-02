/**
 * Fork: what the screens of protected projects and `t3 protect` ask of this computer. Nothing
 * provides it yet, so neither can change anything; the part that turns both on does.
 */
import {
  PROTECTED_REASONS,
  type ProjectId,
  type ProtectedAgents,
  type ProtectedAnswers,
  type ProtectedMachineReport,
  type ProtectedOutcome,
  type ProtectedPlan,
  type ProtectedReason,
  type ProtectedReasonSent,
} from "@t3tools/contracts";
import { sendReason } from "@t3tools/shared/forkProtected";
import * as Context from "effect/Context";
import type * as Effect from "effect/Effect";

import type { ProtectedPart, ProtectedPartRefusal } from "./protectedPart.ts";

export class ProtectedHost extends Context.Service<
  ProtectedHost,
  {
    readonly machine: string;
    readonly projects: Effect.Effect<
      ReadonlyArray<{ readonly id: ProjectId; readonly title: string }>
    >;
    /** A fresh look, not what was known before. */
    readonly report: (project: ProjectId) => Effect.Effect<ProtectedMachineReport>;
    readonly plan: (project: ProjectId) => Effect.Effect<ProtectedPlan>;
    readonly protect: (answers: ProtectedAnswers) => Effect.Effect<ProtectedOutcome>;
    readonly repair: Effect.Effect<ProtectedOutcome>;
    readonly test: Effect.Effect<ProtectedOutcome>;
    readonly undo: (deleteFreeTimeFiles: boolean) => Effect.Effect<ProtectedOutcome>;
  }
>()("t3/fork/protectedHost") {}

/** A key of the list that came with every blank its sentence has. */
const isReason = (reason: {
  readonly key: string;
  readonly blanks?: Readonly<Record<string, string>> | undefined;
}): reason is ProtectedReason =>
  Object.hasOwn(PROTECTED_REASONS, reason.key) &&
  [
    ...PROTECTED_REASONS[reason.key as keyof typeof PROTECTED_REASONS].text.matchAll(/\{(\w+)\}/g),
  ].every(([, name = ""]) => typeof reason.blanks?.[name] === "string");

const reasonOf = ({ reason, notPossible }: ProtectedPartRefusal): ProtectedReasonSent => {
  if (reason !== undefined && isReason(reason)) return sendReason(reason);
  // Its own sentence, in English. What nobody foresaw is never shown as more than this.
  return notPossible === undefined
    ? sendReason({ key: "check-failed" })
    : { key: "not-possible", text: notPossible };
};

type Answers = {
  [Action in "setup" | "repair" | "check" | "undo"]: ProtectedPart[Action] extends Effect.Effect<
    infer Answer
  >
    ? Answer
    : ProtectedPart[Action] extends (...input: never) => Effect.Effect<infer Answer>
      ? Answer
      : never;
}[keyof Pick<ProtectedPart, "setup" | "repair" | "check" | "undo">];

/**
 * What a person reads of a system part's answer. `agents` comes from the gate: a setup that was
 * refused before it changed anything holds nobody back.
 */
export const protectedOutcomeOf = (
  answer: Answers,
  gate: { readonly agents: ProtectedAgents },
): ProtectedOutcome => {
  if ("questions" in answer) {
    return {
      result: "questions",
      links: answer.questions.links,
      oldCopies: answer.questions.oldCopies > 0,
    };
  }
  if ("undone" in answer) {
    return { result: "undone", left: answer.left, atNextStart: answer.atNextStart };
  }
  if ("done" in answer || answer.closed) return { result: "done" };
  return answer.declined === true
    ? { result: "declined" }
    : { result: "refused", reason: reasonOf(answer), agents: gate.agents, staysClosed: false };
};
