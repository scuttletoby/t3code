/**
 * Fork (send when ready): a send refused for a reason that passes on its own is held and sent once
 * it clears. The text stays in the draft, so a reload, leaving the thread, an edit, Esc or Cancel
 * leave it a draft. A hold lives in one tab: a second tab holding the same text sends its own copy.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type ActiveTurnComposerAction,
  resolveComposerDispatchMode,
} from "@t3tools/client-runtime/state/composer-dispatch";
import { create } from "zustand";

import type { ThreadSyncPhase } from "@t3tools/client-runtime/state/threads";
import type { ChatComposerProps } from "../../chat/ChatComposer";

/** What a send may wait on: each passes without the person doing anything. */
export interface SendWaits {
  readonly disconnected: boolean;
  readonly previousSend: boolean;
  readonly messagesLoading: boolean;
  /** Catching up after a reconnect: the client may not know yet of an approval or a turn change. */
  readonly syncing: boolean;
  readonly preparingMachine: boolean;
  readonly preparingWorktree: boolean;
  readonly rewinding: boolean;
  readonly sendingFeedback: boolean;
  /** The saved settings are still being read: upstream's send returns silently until then. */
  readonly settingsLoading: boolean;
}

export type SendWait = keyof SendWaits;

const WAIT_ORDER: ReadonlyArray<SendWait> = [
  "disconnected",
  "preparingMachine",
  "rewinding",
  "sendingFeedback",
  "settingsLoading",
  "messagesLoading",
  "syncing",
  "preparingWorktree",
  "previousSend",
];

/** The thread's sync waits: a held message goes only once the thread is live (a failed sync keeps it held). */
export function syncWaits(phase: ThreadSyncPhase | null) {
  return {
    messagesLoading: phase === "loading",
    syncing: phase === "syncing" || phase === "failed",
  };
}

export function sendWaitOn(waits: SendWaits): SendWait | null {
  return WAIT_ORDER.find((wait) => waits[wait]) ?? null;
}

/**
 * Where upstream keeps the send, and a held message must not go: its send would answer or decline
 * an approval or a question, or upstream refuses or is busy with something the fork does not hold.
 */
export interface UpstreamOwners {
  readonly approvalPending: boolean;
  readonly questionPending: boolean;
  readonly cannotOperate: boolean;
  readonly cloneBlocked: boolean;
  readonly editingQueued: boolean;
  readonly busyElsewhere: boolean;
}

export type UpstreamOwner = keyof UpstreamOwners;

const OWNER_ORDER: ReadonlyArray<UpstreamOwner> = [
  "approvalPending",
  "questionPending",
  "cannotOperate",
  "cloneBlocked",
  "editingQueued",
  "busyElsewhere",
];

export function upstreamOwnerOf(owners: UpstreamOwners): UpstreamOwner | null {
  return OWNER_ORDER.find((owner) => owners[owner]) ?? null;
}

export function sendWaitText(wait: SendWait, environmentLabel: string | null): string {
  switch (wait) {
    case "disconnected":
      return `Sends when ${environmentLabel ?? "the machine"} reconnects`;
    case "preparingMachine":
      return "Sends once the machine is ready";
    case "rewinding":
      return "Sends once the rewind finishes";
    case "sendingFeedback":
      return "Sends once your feedback is sent";
    case "settingsLoading":
      return "Sends once your settings load";
    case "messagesLoading":
      return "Sends once the messages load";
    case "syncing":
      return "Sends once the thread catches up";
    case "preparingWorktree":
      return "Sends once the worktree is set up";
    case "previousSend":
      return "Sends after your previous message goes through";
  }
}

/** Why a held message waits while upstream owns the send. */
export function upstreamOwnerText(owner: UpstreamOwner): string {
  switch (owner) {
    case "approvalPending":
      return "Waiting: answer the approval first";
    case "questionPending":
      return "Waiting: answer the question first";
    case "cannotOperate":
      return "Waiting: this connection cannot change threads";
    case "cloneBlocked":
      return "Waiting: the project is not ready";
    case "editingQueued":
      return "Waiting: finish editing the queued message";
    case "busyElsewhere":
      return "Waiting for the thread to finish what it started";
  }
}

type ComposerSend = ChatComposerProps["onSend"];
type SubmissionIntent = Parameters<ComposerSend>[2];

/** The turn state at release, from which the mode is picked as upstream's send would pick it. */
export interface ReleaseTurn {
  readonly running: boolean;
  readonly canSteer: boolean;
  readonly followUpBehavior: ActiveTurnComposerAction;
}

/** Upstream's mode for the same press now; a held message never restarts (redirects) a turn. */
function releaseDispatchMode(turn: ReleaseTurn, submissionIntent: SubmissionIntent) {
  const mode = resolveComposerDispatchMode({
    running: turn.running,
    alternateModifier: submissionIntent === "alternate",
    activeTurnDefault: turn.followUpBehavior,
    canSteer: turn.canSteer,
  });
  return mode === "restart" ? "queue" : mode;
}

interface HeldSend {
  readonly submissionIntent: SubmissionIntent;
  /**
   * A release upstream refused untouched (a send already under way, past its busy state) is held
   * once more: "armed" until that send shows busy, then "ready" to go when it is through.
   */
  readonly retry?: "armed" | "ready";
}

export const useForkHeldSendStore = create<{
  readonly byTargetKey: Readonly<Record<string, HeldSend>>;
}>(() => ({ byTargetKey: {} }));

/** A second press while held keeps the first hold: one message, one send. */
function holdForkSend(targetKey: string, held: HeldSend): void {
  useForkHeldSendStore.setState((state) =>
    state.byTargetKey[targetKey]
      ? state
      : { byTargetKey: { ...state.byTargetKey, [targetKey]: held } },
  );
}

export function cancelForkHeldSend(targetKey: string): void {
  useForkHeldSendStore.setState((state) => {
    if (!state.byTargetKey[targetKey]) return state;
    const byTargetKey = { ...state.byTargetKey };
    delete byTargetKey[targetKey];
    return { byTargetKey };
  });
}

export function heldRetry(targetKey: string): HeldSend["retry"] {
  return useForkHeldSendStore.getState().byTargetKey[targetKey]?.retry;
}

/**
 * Holds a refused release once more, behind the send under way; false when it was already a
 * retry, so the caller says it was not sent.
 */
export function reholdRefusedSend(
  targetKey: string,
  release: { readonly retried: boolean; readonly submissionIntent: SubmissionIntent },
): boolean {
  if (release.retried) return false;
  holdForkSend(targetKey, { submissionIntent: release.submissionIntent, retry: "armed" });
  return true;
}

/**
 * Sends the held message once nothing waits and upstream does not own the send, in the mode the
 * same press would get now; returns the send's result, or null when it stays held.
 */
export function releaseForkHeldSend(input: {
  readonly targetKey: string;
  readonly wait: SendWait | null;
  readonly owner: UpstreamOwner | null;
  readonly turn: ReleaseTurn;
  /** The previous send shows busy now: arms a retry's release for when it is through. */
  readonly previousSend: boolean;
  readonly send: ComposerSend;
}): {
  readonly sent: unknown;
  readonly retried: boolean;
  readonly submissionIntent: SubmissionIntent;
} | null {
  const held = useForkHeldSendStore.getState().byTargetKey[input.targetKey];
  if (!held) return null;
  if (held.retry === "armed") {
    if (input.previousSend) {
      useForkHeldSendStore.setState((state) => ({
        byTargetKey: { ...state.byTargetKey, [input.targetKey]: { ...held, retry: "ready" } },
      }));
    }
    return null;
  }
  if (input.wait !== null || input.owner !== null) return null;
  cancelForkHeldSend(input.targetKey);
  const { submissionIntent } = held;
  return {
    sent: input.send(
      undefined,
      releaseDispatchMode(input.turn, submissionIntent),
      submissionIntent,
    ),
    retried: held.retry !== undefined,
    submissionIntent,
  };
}

export type ForkSendWhenReadyProps = Partial<
  Pick<
    ChatComposerProps,
    "onSend" | "isSendBusy" | "sendDisabledReason" | "environmentUnavailable" | "bannerItems"
  >
>;

const UPSTREAM_PROPS: ForkSendWhenReadyProps = {};

/**
 * The composer props laid over upstream's: while a send waits its button stays on and a press
 * holds the message; once held the button names the wait. Empty while upstream owns the send, so
 * its own reasons and answers show. A restart press is not held: it would redirect a turn later,
 * so it stays a draft and `onRefused` names the wait.
 */
export function forkSendWhenReadyProps(input: {
  readonly targetKey: string;
  readonly wait: SendWait | null;
  readonly owner: UpstreamOwner | null;
  readonly held: boolean;
  /** An empty draft has nothing to hold: upstream's composer, with its disconnected state, shows. */
  readonly hasContent: boolean;
  readonly waitText: string | null;
  readonly onRefused: (reason: string) => void;
}): ForkSendWhenReadyProps {
  if (input.wait === null || input.owner !== null) return UPSTREAM_PROPS;
  if (!input.held && !input.hasContent) return UPSTREAM_PROPS;
  if (input.held) {
    return { isSendBusy: false, environmentUnavailable: null, sendDisabledReason: input.waitText };
  }
  return {
    isSendBusy: false,
    environmentUnavailable: null,
    sendDisabledReason: null,
    onSend: (event, dispatchMode, submissionIntent) => {
      event?.preventDefault();
      if (dispatchMode === "restart") {
        input.onRefused(input.waitText ?? "The thread cannot take it yet");
        return;
      }
      holdForkSend(input.targetKey, { submissionIntent });
    },
  };
}
