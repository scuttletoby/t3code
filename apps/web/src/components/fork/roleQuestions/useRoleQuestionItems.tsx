/**
 * Fork (issue 808): a role thread's open kept questions as answer cards in the composer's banners
 * (through the prompt mirror's hook, which ChatView already shows), read on each thread change and
 * polled. Primary environment only; a failed read shows none (the record stays on the server).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { RoleQuestionCard, ScopedThreadRef } from "@t3tools/contracts";
import { CircleHelpIcon } from "lucide-react";
import { createElement, useEffect, useState } from "react";

import { useQuietThreadShell } from "../../../state/entities";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { RoleQuestionAnswerCard } from "./RoleQuestionAnswerCard";
import { readRoleQuestions } from "./roleQuestionsApi";

/** Between two reads while the thread is open: a question may be kept without a shell change. */
export const ROLE_QUESTIONS_POLL_MS = 30_000;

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
  // Closed here (answered or dismissed): hidden at once, before the next read drops it.
  const [closed, setClosed] = useState<ReadonlySet<string>>(() => new Set());

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's kept questions for this thread when it changes, and polls while the thread is open
  useEffect(() => {
    if (key === null || environmentId === null || threadId === null || changed === null) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const readOnce = async () => {
      const result = await readRoleQuestions({ environmentId, threadId }, controller.signal);
      if (controller.signal.aborted || result.type === "elsewhere") return;
      setRead({ key, cards: result.type === "read" ? result.questions : [] });
      timer = setTimeout(() => void readOnce(), ROLE_QUESTIONS_POLL_MS);
    };
    void readOnce();
    return () => {
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [key, environmentId, threadId, changed]);

  if (read === null || read.key !== key) return NONE;
  const shown = read.cards.filter((card) => !closed.has(card.id));
  if (shown.length === 0) return NONE;
  const onClosed = (id: string) => setClosed((before) => new Set(before).add(id));
  return shown.map((card) => ({
    id: `fork-role-question:${card.id}`,
    variant: "info",
    icon: createElement(CircleHelpIcon),
    title: card.role === "assistant" ? "Your assistant asked you" : "The orchestrator asked you",
    description:
      "It carries on without waiting. Your answer reaches this thread as a message once it is free.",
    children: createElement(RoleQuestionAnswerCard, { card, onClosed }),
  }));
}
