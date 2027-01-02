/**
 * Fork (Inbox, fork issue 887 row 5): an owner question's row: the question, its recommendation
 * and an answer box. Posting sends the "Owner decision: ..." comment through upstream's issue
 * comment call, then takes the waiting label off, as the owner allowed in issue 829. The question
 * leaves the list once the rule reads the answer.
 */
import {
  DEFAULT_OWNER_QUESTION_RULE,
  type IssueDetail,
  type OwnerQuestionEntry,
  type QuestionCheck,
} from "@t3tools/contracts";
import { msg, T, useGT, useMessages } from "gt-react";
import { MessageCircleQuestionIcon } from "lucide-react";
import { useState } from "react";

import { useOpenLink } from "~/browser/useOpenLink";
import { Button } from "~/components/ui/button";
import { Textarea } from "~/components/ui/textarea";
import type { MessageResolver } from "~/i18n/messages";
import { refreshIssueLists } from "~/state/issues";

import { ownerAnswerWarning, ownerDecisionBody, shouldHideAfterPost } from "./ownerAnswer.logic";
import { answerProblem, postAnswer, warnLabelLeft } from "./postAnswer";
import type { WaitingPlace, WaitingQuestion } from "./waitingList.logic";
import { RowLink, WaitingRow } from "./WaitingRow";

const RULE = DEFAULT_OWNER_QUESTION_RULE;

function checkAgainText(check: QuestionCheck, m: MessageResolver): string {
  const issue = `#${check.issue ?? ""}`;
  switch (check.reason) {
    case "issue-closed":
      return m(msg`Check again: ${{ issue }} was closed after this was asked.`);
    case "issue-decided":
      return m(msg`Check again: ${{ issue }} was decided after this was asked.`);
    case "file-changed":
      return m(msg("Check again: a file it names changed after this was asked."));
    case "too-many-references":
      return m(msg("Check again: it names too many issues and files to check them all."));
    default:
      return m(msg("Check again: things may have changed since this was asked."));
  }
}

export function QuestionRow({
  place,
  question,
  problem: earlierProblem,
  onAnswered,
}: {
  readonly place: WaitingPlace;
  readonly question: WaitingQuestion;
  /** Why "Accept all" did not post its answer. */
  readonly problem: string | undefined;
  readonly onAnswered: (entry: OwnerQuestionEntry) => void;
}) {
  const gt = useGT();
  const m = useMessages();
  const openLink = useOpenLink(null);
  const { entry, recommendation, until, shown } = question;
  const [answer, setAnswer] = useState("");
  /** The issue as it read when the box opened: what the answer is for. */
  const [asked, setAsked] = useState<IssueDetail | null>(null);
  const [posting, setPosting] = useState(false);
  const [ownProblem, setProblem] = useState<string | null>(null);
  const problem = ownProblem ?? earlierProblem;
  const body = ownerDecisionBody(answer, RULE);
  const warning = ownerAnswerWarning(body, RULE);
  const issue = entry.displayKey;

  const post = async () => {
    if (body === null || asked === null || posting) return;
    setPosting(true);
    setProblem(null);
    const end = await postAnswer(entry, asked, body);
    setPosting(false);
    if (end.kind === "not-posted") {
      setProblem(answerProblem(end, m));
      // The row above reads the new text now. Opening the box again answers that.
      if (end.why === "changed") setAsked(null);
      return;
    }
    warnLabelLeft(end, issue, m);
    setAnswer("");
    setAsked(null);
    if (shouldHideAfterPost(true, warning)) onAnswered(entry);
    refreshIssueLists(entry.environmentId);
  };

  return (
    <WaitingRow
      place={place}
      icon={MessageCircleQuestionIcon}
      title={question.text}
      project={entry.projectTitle}
      reference={
        <RowLink
          onClick={() => void openLink(entry.url).catch((error: unknown) => console.error(error))}
        >
          {issue}
        </RowLink>
      }
      until={until === null ? null : gt`Until then ${{ until }}`}
      button={
        asked !== null ? null : (
          <Button
            size="sm"
            variant="outline"
            disabled={shown === null}
            onClick={() => {
              setAnswer(question.answer);
              setAsked(shown);
            }}
          >
            <T context="verb, opens the box for an answer">Answer</T>
          </Button>
        )
      }
    >
      {question.again === null ? null : (
        <p className="text-xs text-warning-foreground">{checkAgainText(question.again, m)}</p>
      )}
      {recommendation === null ? null : (
        <p className="text-xs text-muted-foreground wrap-anywhere">
          <span className="font-medium text-foreground">
            <T>Recommended:</T>
          </span>{" "}
          {recommendation}
        </p>
      )}
      {asked === null ? null : (
        <form
          className="mt-1.5 flex flex-col gap-2 text-xs"
          onSubmit={(event) => {
            event.preventDefault();
            void post();
          }}
        >
          <Textarea
            size="sm"
            aria-label={gt`Your answer`}
            value={answer}
            disabled={posting}
            onChange={(event) => setAnswer(event.target.value)}
          />
          <p className="text-muted-foreground wrap-anywhere">
            {gt`Posts “${{ answer: body ?? `${RULE.decisionPrefix}: …` }}” on issue ${{ issue }}.`}
          </p>
          {warning === null ? null : (
            <p role="status">
              {warning === "when" ? (
                <T>
                  This will post, but the question stays on the list until you say when to ask
                  again.
                </T>
              ) : (
                <T>
                  This will post, but the question stays on the list because it needs a clear
                  decision.
                </T>
              )}
            </p>
          )}
          <div className="flex gap-2">
            <Button size="compact" type="submit" disabled={body === null || posting}>
              {posting ? <T>Posting…</T> : <T>Post answer</T>}
            </Button>
            <Button
              size="compact"
              variant="ghost"
              type="button"
              disabled={posting}
              onClick={() => {
                setAsked(null);
                setProblem(null);
              }}
            >
              <T>Cancel</T>
            </Button>
          </div>
        </form>
      )}
      {problem ? (
        <p role="alert" className="text-xs text-destructive">
          {problem}
        </p>
      ) : null}
    </WaitingRow>
  );
}
