/**
 * Fork (send when ready): a send the composer would refuse for a reason that passes on its own (the machine
 * reconnecting, the previous message still sending, the messages loading) is held and sent once
 * that reason clears, in the mode it was sent with. The text stays in the draft while it waits, so
 * a reload or a closed tab keeps it as a draft; editing it or Cancel keeps it as a draft too.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { create } from "zustand";

import type { ChatComposerProps } from "../../chat/ChatComposer";

/** What a send may wait on: each passes without the person doing anything. */
export interface SendWaits {
  readonly disconnected: boolean;
  readonly previousSend: boolean;
  readonly messagesLoading: boolean;
  readonly preparingMachine: boolean;
  readonly preparingWorktree: boolean;
}

export type SendWait = keyof SendWaits;

const WAIT_ORDER: ReadonlyArray<SendWait> = [
  "disconnected",
  "preparingMachine",
  "messagesLoading",
  "preparingWorktree",
  "previousSend",
];

/**
 * The wait a send would be refused for, or null when nothing waits or upstream keeps the send:
 * an answer to an open question or approval, a queued message being edited, a resume, or a refusal
 * that does not pass on its own (no operate permission, a project clone's reason).
 */
export function sendWaitOn(input: {
  readonly waits: SendWaits;
  readonly upstreamOwnsSend: boolean;
}): SendWait | null {
  if (input.upstreamOwnsSend) return null;
  return WAIT_ORDER.find((wait) => input.waits[wait]) ?? null;
}

export function sendWaitText(wait: SendWait, environmentLabel: string | null): string {
  switch (wait) {
    case "disconnected":
      return `Sends when ${environmentLabel ?? "the machine"} reconnects`;
    case "preparingMachine":
      return "Sends once the machine is ready";
    case "messagesLoading":
      return "Sends once the messages load";
    case "preparingWorktree":
      return "Sends once the worktree is set up";
    case "previousSend":
      return "Sends after your previous message goes through";
  }
}

type ComposerSend = ChatComposerProps["onSend"];

interface HeldSend {
  readonly dispatchMode: Parameters<ComposerSend>[1];
  readonly submissionIntent: Parameters<ComposerSend>[2];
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

/** Sends the held message once nothing makes it wait; true when it sent. */
export function releaseForkHeldSend(
  targetKey: string,
  wait: SendWait | null,
  send: ComposerSend,
): boolean {
  if (wait !== null) return false;
  const held = useForkHeldSendStore.getState().byTargetKey[targetKey];
  if (!held) return false;
  cancelForkHeldSend(targetKey);
  send(undefined, held.dispatchMode, held.submissionIntent);
  return true;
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
 * holds the message; once held the button names the wait. Empty when upstream decides.
 */
export function forkSendWhenReadyProps(input: {
  readonly targetKey: string;
  readonly wait: SendWait | null;
  readonly held: boolean;
  readonly waitText: string | null;
}): ForkSendWhenReadyProps {
  if (input.wait === null) return UPSTREAM_PROPS;
  if (input.held) {
    return { isSendBusy: false, environmentUnavailable: null, sendDisabledReason: input.waitText };
  }
  return {
    isSendBusy: false,
    environmentUnavailable: null,
    sendDisabledReason: null,
    onSend: (event, dispatchMode, submissionIntent) => {
      event?.preventDefault();
      holdForkSend(input.targetKey, { dispatchMode, submissionIntent });
    },
  };
}
