/**
 * Fork (prompt mirror): a card answered where the owner reads, bound to the asking machine and
 * thread: upstream's secret or link card, upstream's approval buttons, or (a question, whose form
 * is that thread's composer) a button to open the thread. Nothing shows until that thread has it.
 */
import { useAtomValue } from "@effect/atom-react";
import {
  isAtomCommandInterrupted,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import { AuthOrchestrationOperateScope, type EnvironmentId } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { T, useGT } from "gt-react";
import { type FormEvent, useState } from "react";
import { createPortal } from "react-dom";

import type { ThreadStructureVisibleTurnItem } from "@t3tools/client-runtime/state/shell";

import { useQuietThreadProjection } from "../../../state/entities";
import { useEnvironment } from "../../../state/environments";
import { useEnvironmentScope } from "../../../state/session";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { environmentThreadDetails, threadEnvironment } from "../../../state/threads";
import { useAtomCommand } from "../../../state/use-atom-command";
import { ApprovalText } from "../../chat/ApprovalText";
import { ComposerPendingApprovalActions } from "../../chat/ComposerPendingApprovalActions";
import { LinkRequestCard } from "../../chat/LinkRequestCard";
import { SecretRequestCard } from "../../chat/SecretRequestCard";
import { Button } from "../../ui/button";
import { markNeedsYouStepDone } from "../ownerQuestions/needsYouStepsApi";
import { doneSaved } from "../ownerQuestions/needsYouSteps.logic";
import { type AnswerHere, answerCardItem } from "./promptMirrorAnswer.logic";

const NO_ITEMS: ReadonlyArray<ThreadStructureVisibleTurnItem> = [];

/**
 * The banner sits inside the composer's form, and upstream's cards are forms of their own: a card's
 * submit (Enter or "Save securely") must not also submit the composer (send its draft or Resume).
 * That holds for React's tree, where the submit would bubble on to the composer's handler.
 */
const keepSubmitInCard = (event: FormEvent) => event.stopPropagation();

/** This app's own name for the machine the card is bound to (not the name the parent's server sent). */
export function PromptMirrorMachineName({
  environmentId,
}: {
  readonly environmentId: EnvironmentId;
}) {
  return useEnvironment(environmentId)?.label.trim() || environmentId;
}

export function PromptMirrorAnswer({
  answer,
  opensThread = false,
}: {
  readonly answer: AnswerHere;
  /** A step's card also opens the thread that recorded it (not when that is the thread shown). */
  readonly opensThread?: boolean;
}) {
  if (answer.kind === "approval") return <ApprovalAnswer answer={answer} />;
  if (answer.kind === "question") {
    return (
      <div>
        <OpenThreadButton answer={answer} size="sm" />
      </div>
    );
  }
  if (answer.kind === "step") return <StepDoneAnswer answer={answer} opensThread={opensThread} />;
  return <CardAnswer answer={answer} kind={answer.kind} />;
}

/** Opens the asking thread: a question's form is its composer, a step shows there as recorded. */
function OpenThreadButton({
  answer,
  size,
}: {
  readonly answer: AnswerHere;
  readonly size: "sm" | "xs";
}) {
  const navigate = useNavigate();
  return (
    <Button
      size={size}
      variant="outline"
      onClick={() =>
        void navigate({
          to: "/$environmentId/$threadId",
          params: buildThreadRouteParams(answer.threadRef),
        })
      }
    >
      <T>Open its thread</T>
    </Button>
  );
}

/**
 * A step only a person at that machine can take: its Done, sent to the machine that keeps the step
 * (any connected one: fork issue 2269). The card goes on the mirror's next read.
 */
function StepDoneAnswer({
  answer,
  opensThread,
}: {
  readonly answer: AnswerHere;
  readonly opensThread: boolean;
}) {
  const gt = useGT();
  const [state, setState] = useState<"idle" | "saving" | "saved">("idle");
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="flex flex-col gap-1 text-xs">
      <div className="flex flex-wrap gap-1.5">
        {opensThread ? <OpenThreadButton answer={answer} size="xs" /> : null}
        <Button
          size="xs"
          variant="outline"
          disabled={state !== "idle"}
          onClick={() => {
            setState("saving");
            setError(null);
            markNeedsYouStepDone(answer.threadRef.environmentId, answer.promptId).then(
              (done) => {
                const saved = doneSaved(done);
                setError(
                  saved ? null : gt`That machine could not read or write its list of steps.`,
                );
                setState(saved ? "saved" : "idle");
              },
              (cause: unknown) => {
                setError(cause instanceof Error ? cause.message : gt`Done was not saved.`);
                setState("idle");
              },
            );
          }}
        >
          {state === "saved" ? (
            <T>Marked done</T>
          ) : (
            <T context="button: a person did this step">Done</T>
          )}
        </Button>
      </div>
      {error !== null ? (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** An approval, answered with upstream's own buttons, sent to the asking machine and thread. */
function ApprovalAnswer({ answer }: { readonly answer: AnswerHere }) {
  const gt = useGT();
  const { threadRef } = answer;
  const canRespond = useEnvironmentScope(threadRef.environmentId, AuthOrchestrationOperateScope);
  const respond = useAtomCommand(threadEnvironment.respondToApproval, { reportFailure: false });
  const pending = useAtomValue(environmentThreadDetails.pendingRequestsAtom(threadRef));
  const [responding, setResponding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const approval = pending?.approvals.find((candidate) => candidate.requestId === answer.promptId);
  if (approval === undefined) return null;
  return (
    <div className="flex flex-col gap-2 text-xs">
      <ApprovalText text={approval.detail || approval.requestKind} />
      {approval.reason ? <p className="text-muted-foreground">{approval.reason}</p> : null}
      <div className="flex flex-wrap gap-2">
        <ComposerPendingApprovalActions
          environmentId={threadRef.environmentId}
          requestId={approval.requestId}
          isResponding={responding}
          canRespond={approval.responseCapability === "live"}
          disabled={!canRespond}
          options={approval.options}
          onRespondToApproval={async (requestId, decision) => {
            if (!canRespond || responding) return;
            setResponding(true);
            setError(null);
            const result = await respond({
              environmentId: threadRef.environmentId,
              input: { threadId: threadRef.threadId, requestId, decision },
            });
            if (result._tag === "Failure" && !isAtomCommandInterrupted(result)) {
              const failure = squashAtomCommandFailure(result);
              setError(
                failure instanceof Error
                  ? failure.message
                  : gt`Failed to submit approval decision.`,
              );
            }
            setResponding(false);
            return result;
          }}
        />
      </div>
      {error !== null ? (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function CardAnswer({
  answer,
  kind,
}: {
  readonly answer: AnswerHere;
  readonly kind: "secret" | "pairing";
}) {
  // In the page itself, Chromium stops a nested form's submit at the form around it (the composer),
  // before it reaches React's root: no React handler would run and the browser would submit for real,
  // reloading the app. React also listens on a portal's own node, so the card goes through one, set
  // inside the banner: React gets the submit there, below the composer's form.
  const [cardNode, setCardNode] = useState<HTMLDivElement | null>(null);
  // Upstream's child approval cards read a waiting child's thread the same way.
  const thread = useQuietThreadProjection(answer.threadRef);
  const card = answerCardItem(
    thread?.projection.visibleTurnItems ?? NO_ITEMS,
    kind,
    answer.promptId,
  );
  if (card === null) return null;
  const { environmentId } = answer.threadRef;
  const cardElement =
    card.item.type === "secret_request" ? (
      <SecretRequestCard
        environmentId={environmentId}
        item={card.item}
        visibility={card.visibility}
      />
    ) : (
      <LinkRequestCard
        environmentId={environmentId}
        item={card.item}
        visibility={card.visibility}
      />
    );
  return (
    <div className="contents" ref={setCardNode} onSubmit={keepSubmitInCard}>
      {cardNode === null ? null : createPortal(cardElement, cardNode)}
    </div>
  );
}
