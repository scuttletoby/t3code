/**
 * Fork (issue 808): a role thread's open kept questions as answer cards in the composer's banners
 * (through the prompt mirror's hook, which ChatView already shows), read on each thread change and
 * polled, from the thread's own machine (fork issue 2269); a failed read keeps the cards of the last one (with the text
 * typed in them), or shows none when there was none.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { RoleQuestionCard } from "@t3tools/contracts/rpc";
import { CircleHelpIcon } from "lucide-react";
import { createElement, useEffect, useState } from "react";

import { useQuietThreadShell } from "../../../state/entities";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { RoleQuestionAnswerCard } from "./RoleQuestionAnswerCard";
import { readRoleQuestions } from "./roleQuestionsApi";

/** Between two reads while the thread is open: a question may be kept without a shell change. */
const ROLE_QUESTIONS_POLL_MS = 30_000;

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];

export function useRoleQuestionItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const environmentId = threadRef?.environmentId ?? null;
  const threadId = threadRef?.threadId ?? null;
  const changed = useQuietThreadShell(threadRef)?.updatedAt ?? null;
  const key = environmentId !== null && threadId !== null ? `${environmentId}:${threadId}` : null;
  const [read, setRead] = useState<{
    readonly key: string;
    readonly cards: ReadonlyArray<RoleQuestionCard>;
  } | null>(null);
  // A press found these closed before it: kept with the reason, past the reads that drop them.
  const [over, setOver] = useState<
    ReadonlyArray<{ readonly key: string; readonly card: RoleQuestionCard; readonly why: string }>
  >([]);
  // Closed here (answered or dismissed): hidden at once, before the next read drops it.
  const [closed, setClosed] = useState<ReadonlySet<string>>(() => new Set());

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's kept questions for this thread when it changes, and polls while the thread is open
  useEffect(() => {
    if (key === null || environmentId === null || threadId === null || changed === null) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const readOnce = async () => {
      const result = await readRoleQuestions({ environmentId, threadId }, controller.signal);
      if (controller.signal.aborted) return;
      if (result.type === "read") setRead({ key, cards: result.questions });
      timer = setTimeout(() => void readOnce(), ROLE_QUESTIONS_POLL_MS);
    };
    void readOnce();
    return () => {
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [key, environmentId, threadId, changed]);

  if (key === null || environmentId === null) return NONE;
  const overHere = over.filter((each) => each.key === key);
  const open = read?.key === key ? read.cards : [];
  const shown = [
    ...open,
    ...overHere.flatMap(({ card }) => (open.some(({ id }) => id === card.id) ? [] : [card])),
  ].filter((card) => !closed.has(card.id));
  if (shown.length === 0) return NONE;
  const onOver = (card: RoleQuestionCard, why: string) =>
    setOver((before) => [...before, { key, card, why }]);
  const onClosed = (id: string) => setClosed((before) => new Set(before).add(id));
  return shown.map((card) => ({
    id: `fork-role-question:${card.id}`,
    variant: "info",
    icon: createElement(CircleHelpIcon),
    title: card.role === "assistant" ? "Your assistant asked you" : "The orchestrator asked you",
    description:
      "It carries on without waiting. Your answer reaches this thread as a message once it is free.",
    children: createElement(RoleQuestionAnswerCard, {
      environmentId,
      card,
      over: overHere.find((each) => each.card.id === card.id)?.why ?? null,
      onOver,
      onClosed,
    }),
  }));
}
