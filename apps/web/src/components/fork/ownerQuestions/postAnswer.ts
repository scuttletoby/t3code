/** Fork: one answer to an owner question, sent through upstream's issue calls. */
import { issueWriteAccess } from "@t3tools/client-runtime/issue-presentation";
import {
  type AtomCommandResult,
  createEnvironmentRpcCommand,
  isAtomCommandOutcomeUnknown,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  DEFAULT_OWNER_QUESTION_RULE,
  type IssueDetail,
  type OwnerQuestionEntry,
  WS_METHODS,
} from "@t3tools/contracts";
import { msg } from "gt-react";

import { readableFailure } from "~/components/pullRequest/pullRequestDetail.logic";
import { toastManager } from "~/components/ui/toast";
import { connectionAtomRuntime } from "~/connection/runtime";
import type { MessageResolver } from "~/i18n/messages";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import { issueEnvironment } from "~/state/issues";

import { type AnswerEnd, answerQuestion } from "./ownerAnswer.logic";

type CommandFailure = Extract<AtomCommandResult<unknown, unknown>, { readonly _tag: "Failure" }>;
export type PostedAnswer = AnswerEnd<CommandFailure>;

const readIssue = createEnvironmentRpcCommand(connectionAtomRuntime, {
  label: "environment-data:fork:owner-question-read",
  tag: WS_METHODS.issuesDetail,
});
const QUIET = { reportFailure: false } as const;

/** Reads the issue again, posts `body` if it still asks what `shown` says, takes the label off. */
export async function postAnswer(
  entry: OwnerQuestionEntry,
  shown: IssueDetail,
  body: string,
): Promise<PostedAnswer> {
  const { environmentId, projectId, tracker, host, scope, key } = entry;
  const issue = { projectId, tracker, host, scope, key };
  const end = await answerQuestion<CommandFailure>({
    shown,
    body,
    rule: DEFAULT_OWNER_QUESTION_RULE,
    read: async () => {
      const read = await runAtomCommand(
        appAtomRegistry,
        readIssue,
        { environmentId, input: { ...issue, refresh: true } },
        QUIET,
      );
      return read._tag === "Success" ? read.value : null;
    },
    access: (fresh) =>
      issueWriteAccess(
        fresh,
        appAtomRegistry.get(issueEnvironment.comment.permissionAtom(environmentId)),
      ),
    comment: (text) =>
      runAtomCommand(
        appAtomRegistry,
        issueEnvironment.comment,
        { environmentId, input: { ...issue, body: text } },
        QUIET,
      ),
    setLabels: (labels) =>
      runAtomCommand(
        appAtomRegistry,
        issueEnvironment.update,
        { environmentId, input: { ...issue, labels } },
        QUIET,
      ),
    outcomeUnknown: isAtomCommandOutcomeUnknown,
  });
  if (end.kind === "not-posted") {
    // The row shows what the issue says now. A post already refreshes it.
    const detail = issueEnvironment.detail({ environmentId, input: issue });
    issueEnvironment.oweDetailRefresh(appAtomRegistry, detail);
    appAtomRegistry.refresh(detail);
  }
  return end;
}

/** Why nothing was posted. */
export function answerProblem(
  end: Extract<PostedAnswer, { kind: "not-posted" }>,
  m: MessageResolver,
): string {
  switch (end.why) {
    case "unread":
      return m(msg("Not posted: the issue could not be read again just before posting."));
    case "closed":
      return m(msg("Not posted: this issue was closed."));
    case "answered":
      return m(msg("Not posted: this question was answered already."));
    case "changed":
      return m(msg("Not posted: the question changed. Read it again first."));
    case "not-allowed":
      return m(msg("Not posted: you can’t comment on this issue from here."));
    case "unknown":
      return m(
        msg(
          "The connection closed before the answer was confirmed. Try again: it is never posted twice.",
        ),
      );
    case "refused":
      return m(
        msg`Not posted: ${{
          problem: readableFailure(
            squashAtomCommandFailure(end.failure),
            m(msg("The tracker refused it.")),
          ),
        }}`,
      );
  }
}

/** Posted, but the label that marks the question is still on. */
export function warnLabelLeft(end: PostedAnswer, issue: string, m: MessageResolver) {
  if (end.kind !== "posted" || end.labelLeft === null) return;
  toastManager.add({
    type: "warning",
    title: m(msg`Answer posted, but ${{ issue }} is still marked as needing an answer`),
    description:
      "reason" in end.labelLeft
        ? m(msg("You don’t have permission to change labels on this issue."))
        : readableFailure(
            squashAtomCommandFailure(end.labelLeft.failure),
            m(msg("The tracker refused it.")),
          ),
  });
}
