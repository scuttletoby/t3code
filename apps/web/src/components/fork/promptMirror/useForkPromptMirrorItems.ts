/**
 * Fork (prompt mirror): a parent's open delegated tasks' prompts as banners in both ChatView lists,
 * read on each thread change and polled (a child's prompt need not change the parent's shell).
 * Prompts upstream already shows answerable here are left to it; a secret or link card of a task on
 * a connected machine holds the task's own card. Read from the thread's own machine (fork issue 2269).
 */
import { useAtomValue } from "@effect/atom-react";
import type { RunStopPresentation } from "@t3tools/client-runtime/state/thread-execution";
import type { EnvironmentId, MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
import * as Hash from "effect/Hash";
import * as Schema from "effect/Schema";
import { useLocalStorage } from "../../../hooks/useLocalStorage";
import { Atom } from "effect/reactivity";
import { createElement, useEffect, useState } from "react";

import { useChildThreadInputs, useQuietThreadShell } from "../../../state/entities";
import { useConnectedEnvironmentIds } from "../../../state/environments";
import { environmentThreadDetails } from "../../../state/threads";
import { usePrimarySettings } from "../../../hooks/useSettings";
import { formatUpcomingTimestamp } from "../../../timestampFormat";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { useGuardApprovalItems } from "../guardApprovals/useGuardApprovalItems";
import { useRoleQuestionItems } from "../roleQuestions/useRoleQuestionItems";
import { accountWaitItem } from "./accountWaitItem";
import { PromptMirrorAnswer, PromptMirrorMachineName } from "./PromptMirrorAnswer";
import { answerHere } from "./promptMirrorAnswer.logic";
import type { PromptMirrorRead } from "./promptMirrorApi";
import {
  entriesNotShownHere,
  isNotKnown,
  type PromptMirrorAnswerCard,
  promptMirrorItems,
} from "./promptMirrorItems";

/**
 * While cards of open prompts show: they go once their prompt is answered, which the parent's shell
 * may not carry. Cards that are not known (a machine down) are read at the idle pace: each read
 * asks the server to try that machine again.
 */
export const PROMPT_MIRROR_POLL_SHOWN_MS = 10_000;
/** While none show: a child may start waiting without the parent's shell changing. */
export const PROMPT_MIRROR_POLL_IDLE_MS = 30_000;

const HIDDEN_STEPS = Schema.Array(Schema.Number);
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

/** When to read again after a read. */
export function nextPromptMirrorRead(read: PromptMirrorRead): number {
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
const NO_RUN_STOP_ATOM = Atom.make<RunStopPresentation | null>(null).pipe(
  Atom.withLabel("fork-prompt-mirror-run-stop:empty"),
);

/** The task's own card, for a card answered from this app (the parent's machine or a connected one). */
export function promptMirrorAnswerCard(
  parent: ScopedThreadRef,
  connected: ReadonlyArray<EnvironmentId>,
): PromptMirrorAnswerCard {
  return (entry) => {
    const answer = answerHere(entry, parent, connected);
    if (answer === null) return null;
    const opensThread =
      answer.kind === "step" &&
      (answer.threadRef.environmentId !== parent.environmentId ||
        answer.threadRef.threadId !== parent.threadId);
    return {
      card: createElement(PromptMirrorAnswer, opensThread ? { answer, opensThread } : { answer }),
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
  // A role thread's own kept questions (issue 808), shown first: this thread holds them.
  const roleQuestionItems = useRoleQuestionItems(threadRef);
  // Requests from this chat and its direct helpers.
  const guardApprovalItems = useGuardApprovalItems(threadRef);
  // Upstream's children asking this parent, from every machine's last thread list (one this app is
  // not connected to now included); only those on connected machines are answerable here.
  const shownHere = useChildThreadInputs(threadRef);
  const connected = useConnectedEnvironmentIds();
  // Upstream hides its "Subagent waiting" banner while the parent waits on the owner, or while a
  // run stop is unresponsive (`useThreadLifecycle`); a child's question then stays here.
  const runStop = useAtomValue(
    threadRef === null || shell === null
      ? NO_RUN_STOP_ATOM
      : environmentThreadDetails.runStopAtom(threadRef),
  );
  const childQuestionsHidden =
    shell?.hasPendingApprovals === true ||
    shell?.hasPendingUserInput === true ||
    runStop?.state === "unresponsive";
  // The thread's change marker: a turn end, a request, a wake from a waiting task.
  const changed = shell?.updatedAt ?? null;
  const [read, setRead] = useState<{
    readonly key: string;
    readonly entries: ReadonlyArray<MirrorEntry>;
    readonly accountWait: PromptMirror["accountWait"];
  } | null>(null);
  const key = environmentId !== null && threadId !== null ? `${environmentId}:${threadId}` : null;
  const [hidden, setHidden] = useLocalStorage("fork:steps:later", [], HIDDEN_STEPS);
  const [expanded, setExpanded] = useState<string | null>(null);
  // Only a fingerprint is saved. A changed instruction or another chat gets its own choice.
  const fingerprint = (entry: MirrorEntry) =>
    Hash.string(
      JSON.stringify([
        environmentId,
        threadId,
        entry.machine?.environmentId,
        entry.childThreadId,
        entry.promptId,
        entry.label,
        entry.why,
        entry.link,
        entry.code,
      ]),
    );
  const entries = read !== null && read.key === key ? read.entries : NO_ENTRIES;
  const accountWait = read !== null && read.key === key ? read.accountWait : undefined;
  const timestampFormat = usePrimarySettings((settings) => settings.timestampFormat);
  const ownItems = [
    ...roleQuestionItems,
    ...guardApprovalItems,
    ...(accountWait === undefined
      ? []
      : [accountWaitItem(accountWait, (at) => formatUpcomingTimestamp(at, timestampFormat))]),
  ];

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
      setRead({
        key,
        entries: promptMirrorEntries(result),
        accountWait: result.type === "read" ? result.mirror.accountWait : undefined,
      });
      timer = setTimeout(() => void readOnce(), nextPromptMirrorRead(result));
    };
    void readOnce();
    return () => {
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [key, environmentId, threadId, changed]);

  if (environmentId === null || threadId === null) return NONE;
  const connectedSet = new Set(connected);
  const kept = entriesNotShownHere(entries, environmentId, {
    children: shownHere,
    connected: connectedSet,
    childQuestionsHidden,
  });
  if (kept.length === 0) return ownItems.length === 0 ? NONE : ownItems;
  const items = promptMirrorItems(
    kept.filter(
      (entry) =>
        (entry.machine === null || connectedSet.has(entry.machine.environmentId)) &&
        (entry.kind !== "step" || !hidden.includes(fingerprint(entry))),
    ),
    connectedSet,
    promptMirrorAnswerCard({ environmentId, threadId }, connected),
    {
      expanded,
      toggle: (id) => setExpanded((current) => (current === id ? null : id)),
      later: (entry) => {
        setHidden((previous) => [...previous.slice(-99), fingerprint(entry)]);
        setExpanded(null);
      },
    },
  );
  return ownItems.length === 0 ? items : [...ownItems, ...items];
}
