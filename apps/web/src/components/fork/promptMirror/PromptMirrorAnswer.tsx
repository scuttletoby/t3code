/**
 * Fork (prompt mirror): a task's secret or link card in the parent thread. It is upstream's own card,
 * read from the task's thread and bound to the task's machine, so the value goes straight there.
 * Until that thread holds the card, nothing shows and the banner's text stands.
 */
import type { EnvironmentId } from "@t3tools/contracts";
import type { FormEvent } from "react";

import type { ThreadStructureVisibleTurnItem } from "@t3tools/client-runtime/state/shell";

import { useQuietThreadProjection } from "../../../state/entities";
import { useEnvironment } from "../../../state/environments";
import { LinkRequestCard } from "../../chat/LinkRequestCard";
import { SecretRequestCard } from "../../chat/SecretRequestCard";
import { type AnswerHere, answerCardItem } from "./promptMirrorAnswer.logic";

const NO_ITEMS: ReadonlyArray<ThreadStructureVisibleTurnItem> = [];

/**
 * The banner sits inside the composer's form, and upstream's cards are forms of their own: a card's
 * submit (Enter or "Save securely") must not also submit the composer (send its draft or Resume).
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

export function PromptMirrorAnswer({ answer }: { readonly answer: AnswerHere }) {
  // Upstream's child approval cards read a waiting child's thread the same way.
  const thread = useQuietThreadProjection(answer.threadRef);
  const card = answerCardItem(
    thread?.projection.visibleTurnItems ?? NO_ITEMS,
    answer.kind,
    answer.promptId,
  );
  if (card === null) return null;
  const { environmentId } = answer.threadRef;
  return (
    <div className="contents" onSubmit={keepSubmitInCard}>
      {card.item.type === "secret_request" ? (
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
      )}
    </div>
  );
}
