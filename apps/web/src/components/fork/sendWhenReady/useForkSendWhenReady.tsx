/** Fork (send when ready): the composer's held send and its release; see sendWhenReady.logic.ts. */
import { useEffect } from "react";

import {
  composerTargetKey,
  type ComposerThreadTarget,
  useComposerDraftStore,
} from "../../../composerDraftStore";
import { composerDraftContentChanged } from "../../chat/composerSend.logic";
import type { ChatComposerProps } from "../../chat/ChatComposer";
import {
  cancelForkHeldSend,
  type ForkSendWhenReadyProps,
  forkSendWhenReadyProps,
  releaseForkHeldSend,
  sendWaitOn,
  sendWaitText,
  useForkHeldSendStore,
} from "./sendWhenReady.logic";
import { heldSendChip } from "./heldSendChip";

function useForkHeldSend(target: ComposerThreadTarget): boolean {
  const targetKey = composerTargetKey(target);
  return useForkHeldSendStore((state) => state.byTargetKey[targetKey] !== undefined);
}

/** The composer props that hold a send the composer would refuse, show it waiting, and release it. */
export function useForkSendWhenReady(input: {
  readonly target: ComposerThreadTarget;
  readonly send: ChatComposerProps["onSend"];
  readonly bannerItems: ChatComposerProps["bannerItems"];
  readonly disconnected: boolean;
  readonly environmentLabel: string | null;
  readonly previousSend: boolean;
  readonly messagesLoading: boolean;
  readonly preparingMachine: boolean;
  readonly preparingWorktree: boolean;
  /** Upstream keeps the send: an answer, a queued message's edit, or a refusal that stays. */
  readonly canOperate: boolean;
  readonly answering: boolean;
  readonly editingQueued: boolean;
  readonly cloneBlocked: boolean;
}): ForkSendWhenReadyProps {
  const { target, send } = input;
  const targetKey = composerTargetKey(target);
  const held = useForkHeldSend(target);
  const wait = sendWaitOn({
    waits: {
      disconnected: input.disconnected,
      previousSend: input.previousSend,
      messagesLoading: input.messagesLoading,
      preparingMachine: input.preparingMachine,
      preparingWorktree: input.preparingWorktree,
    },
    upstreamOwnsSend:
      !input.canOperate || input.answering || input.editingQueued || input.cloneBlocked,
  });

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- sends the held message in the render where its wait ended, with that render's send state
  useEffect(() => {
    if (held) releaseForkHeldSend(targetKey, wait, send);
  }, [held, targetKey, wait, send]);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- an edit to the held draft cancels the hold, as upstream's image hold does
  useEffect(() => {
    if (!held) return;
    let draft = useComposerDraftStore.getState().getComposerDraft(target);
    return useComposerDraftStore.subscribe((state) => {
      const next = state.getComposerDraft(target);
      if (composerDraftContentChanged(draft, next)) cancelForkHeldSend(targetKey);
      draft = next;
    });
  }, [held, target, targetKey]);

  const props = forkSendWhenReadyProps({
    targetKey,
    wait,
    held,
    waitText: wait === null ? null : sendWaitText(wait, input.environmentLabel),
  });
  if (!held || wait === null) return props;
  const chip = heldSendChip(() => cancelForkHeldSend(targetKey));
  return { ...props, bannerItems: [...input.bannerItems, chip] };
}
