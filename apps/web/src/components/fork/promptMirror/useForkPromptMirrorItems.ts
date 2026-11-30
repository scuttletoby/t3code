/**
 * Fork (prompt mirror): what a parent thread's open delegated tasks wait on, as banners
 * (`GET /api/fork/prompt-mirror`), joined into both ChatView banner lists. Read on each thread
 * change and polled, since a child's prompt need not change the parent's shell. Primary only. A
 * secret or link card of a task on a machine this app is connected to holds the task's own card.
 */
import type { EnvironmentId, MirrorEntry, ScopedThreadRef } from "@t3tools/contracts";
import { createElement, useEffect, useState } from "react";

import { useQuietThreadShell } from "../../../state/entities";
import { useConnectedEnvironmentIds } from "../../../state/environments";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { PromptMirrorAnswer, PromptMirrorMachineName } from "./PromptMirrorAnswer";
import { answerHere } from "./promptMirrorAnswer.logic";
import type { PromptMirrorRead } from "./promptMirrorApi";
import { isNotKnown, type PromptMirrorAnswerCard, promptMirrorItems } from "./promptMirrorItems";

/**
 * While cards of open prompts show: they go once their prompt is answered, which the parent's shell
 * may not carry. Cards that are not known (a machine down) are read at the idle pace: each read
 * asks the server to try that machine again.
 */
export const PROMPT_MIRROR_POLL_SHOWN_MS = 10_000;
/** While none show: a child may start waiting without the parent's shell changing. */
export const PROMPT_MIRROR_POLL_IDLE_MS = 30_000;

const NO_ENTRIES: ReadonlyArray<MirrorEntry> = [];

/** The mirror calls load on the first read, not with the composer (outside the hook: the React Compiler cannot compile `import()`). */
const loadPromptMirrorApi = () => import("./promptMirrorApi");

/**
 * One read with the mirror calls `load` gives: a load that fails (a chunk gone after a deploy) is a
 * failed read, so the hook reads again later instead of stopping.
 */
export async function readPromptMirrorWith(
  load: () => Promise<typeof import("./promptMirrorApi")>,
  threadRef: ScopedThreadRef,
  options: { readonly signal?: AbortSignal } = {},
): Promise<PromptMirrorRead> {
  let api: typeof import("./promptMirrorApi");
  try {
    api = await load();
  } catch {
    return { type: "failed" };
  }
  return api.readPromptMirror(threadRef, options);
}

/** When to read again after a read: `null` stops (the thread is on another environment). */
export function nextPromptMirrorRead(read: PromptMirrorRead): number | null {
  if (read.type === "elsewhere") return null;
  if (read.type === "failed") return PROMPT_MIRROR_POLL_IDLE_MS;
  return read.mirror.entries.some((entry) => !isNotKnown(entry))
    ? PROMPT_MIRROR_POLL_SHOWN_MS
    : PROMPT_MIRROR_POLL_IDLE_MS;
}

/** The cards a read shows: none unless it read them (a failed read is never kept as old cards). */
export function promptMirrorEntries(read: PromptMirrorRead): ReadonlyArray<MirrorEntry> {
  return read.type === "read" ? read.mirror.entries : NO_ENTRIES;
}

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];

/** The task's own card, for a card answered from this app (the parent's machine or a connected one). */
export function promptMirrorAnswerCard(
  parent: ScopedThreadRef,
  connected: ReadonlyArray<EnvironmentId>,
): PromptMirrorAnswerCard {
  return (entry) => {
    const answer = answerHere(entry, parent, connected);
    if (answer === null) return null;
    return {
      card: createElement(PromptMirrorAnswer, { answer }),
      machine: createElement(PromptMirrorMachineName, {
        environmentId: answer.threadRef.environmentId,
      }),
    };
  };
}

export function useForkPromptMirrorItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const environmentId = threadRef?.environmentId ?? null;
  const threadId = threadRef?.threadId ?? null;
  const shell = useQuietThreadShell(threadRef);
  const connected = useConnectedEnvironmentIds();
  // The thread's change marker: a turn end, a request, a wake from a waiting task.
  const changed = shell?.updatedAt ?? null;
  const [read, setRead] = useState<{
    readonly key: string;
    readonly entries: ReadonlyArray<MirrorEntry>;
  } | null>(null);
  const key = environmentId !== null && threadId !== null ? `${environmentId}:${threadId}` : null;
  const entries = read !== null && read.key === key ? read.entries : NO_ENTRIES;

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's prompt mirror for this thread when it changes, and polls while the thread is open
  useEffect(() => {
    if (key === null || environmentId === null || threadId === null || changed === null) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const readOnce = async () => {
      const result = await readPromptMirrorWith(
        loadPromptMirrorApi,
        { environmentId, threadId },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      // A failed read shows nothing: the cards are a hint, the task's own thread holds the prompt.
      setRead({ key, entries: promptMirrorEntries(result) });
      const wait = nextPromptMirrorRead(result);
      if (wait !== null) timer = setTimeout(() => void readOnce(), wait);
    };
    void readOnce();
    return () => {
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [key, environmentId, threadId, changed]);

  if (entries.length === 0 || environmentId === null || threadId === null) return NONE;
  return promptMirrorItems(entries, promptMirrorAnswerCard({ environmentId, threadId }, connected));
}
