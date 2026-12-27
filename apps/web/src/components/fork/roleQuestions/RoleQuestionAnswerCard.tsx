/**
 * Fork (issue 808): the answer card of one kept question call of a role thread: each question with
 * its options and a text field, Answer (sent to the thread once, as a message) and Dismiss (closed
 * with no message). The card sits inside the composer's form, so nothing here submits that form.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { RoleQuestionCard } from "@t3tools/contracts/rpc";
import { type KeyboardEvent, useState } from "react";

import { Button } from "../../ui/button";
import { Input } from "../../ui/input";
import {
  actionNote,
  answersOf,
  draftOf,
  hasAnswer,
  pickOption,
  type RoleQuestionDraft,
  takesText,
  typeAnswer,
} from "./roleQuestionCard.logic";
import { answerRoleQuestion, dismissRoleQuestion } from "./roleQuestionsApi";

export function RoleQuestionAnswerCard({
  environmentId,
  card,
  over,
  onOver,
  onClosed,
}: {
  /** The machine that holds the role thread: the answer goes there. */
  readonly environmentId: EnvironmentId;
  readonly card: RoleQuestionCard;
  /** Why the question takes no more answers, once a press found it closed before; else null. */
  readonly over: string | null;
  readonly onOver: (card: RoleQuestionCard, why: string) => void;
  /** The card is done: sent, dismissed, or its closing note read. */
  readonly onClosed: (id: string) => void;
}) {
  const [draft, setDraft] = useState<RoleQuestionDraft>({});
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const ready = hasAnswer(card.questions, draft);

  const press = async (
    kind: Parameters<typeof actionNote>[0],
    action: () => Promise<Parameters<typeof actionNote>[1]>,
  ) => {
    if (busy) return;
    setBusy(true);
    setNote(null);
    try {
      const next = actionNote(kind, await action());
      if (next === null) onClosed(card.id);
      else if (next.over) onOver(card, next.text);
      else setNote(next.text);
    } catch (error) {
      setNote(error instanceof Error ? error.message : "The server could not be asked.");
    }
    setBusy(false);
  };
  const send = () => {
    if (!ready || over !== null) return;
    void press("answer", () =>
      answerRoleQuestion(environmentId, card.id, answersOf(card.questions, draft)),
    );
  };
  const said = over ?? note;
  // Enter in a field sends this answer, never the composer's draft around it.
  const keepEnterInCard = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    event.stopPropagation();
    send();
  };

  return (
    <div className="flex flex-col gap-3 text-xs">
      {card.questions.map((question) => {
        const { picked, text } = draftOf(draft, question.id);
        return (
          <div key={question.id} className="flex flex-col gap-1.5">
            <p>
              <span className="font-medium">{question.header}:</span> {question.question}
            </p>
            {question.options.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {question.options.map((option) => (
                  <Button
                    key={option.label}
                    type="button"
                    size="xs"
                    variant={picked.includes(option.label) ? "default" : "outline"}
                    aria-pressed={picked.includes(option.label)}
                    title={option.description}
                    disabled={busy || over !== null}
                    onClick={() => setDraft(pickOption(draft, question, option.label))}
                  >
                    {option.label}
                  </Button>
                ))}
              </div>
            ) : null}
            {takesText(question) ? (
              <Input
                size="sm"
                value={text}
                disabled={busy}
                readOnly={over !== null}
                aria-label={`${question.header}: your answer`}
                placeholder={question.options.length > 0 ? "Or your own answer" : "Your answer"}
                onChange={(event) => setDraft(typeAnswer(draft, question, event.target.value))}
                onKeyDown={keepEnterInCard}
              />
            ) : null}
          </div>
        );
      })}
      <div className="flex flex-wrap gap-2">
        {over !== null ? (
          <Button type="button" size="sm" variant="outline" onClick={() => onClosed(card.id)}>
            Close
          </Button>
        ) : (
          <>
            <Button type="button" size="sm" disabled={!ready || busy} onClick={send}>
              Answer
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() =>
                void press("dismiss", () => dismissRoleQuestion(environmentId, card.id))
              }
            >
              Dismiss
            </Button>
          </>
        )}
      </div>
      {said !== null ? (
        <p role="alert" className="text-destructive">
          {said}
        </p>
      ) : null}
    </div>
  );
}
