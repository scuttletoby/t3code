/** Fork (send when ready): the composer's held send and its release; see sendWhenReady.logic.ts. */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ActiveTurnComposerAction } from "@t3tools/client-runtime/state/composer-dispatch";
import { useEffect } from "react";

import type { ThreadSyncPhase } from "@t3tools/client-runtime/state/threads";
import {
  composerDraftHasUserContent,
  composerTargetKey,
  type ComposerThreadTarget,
  useComposerDraftStore,
} from "../../../composerDraftStore";
import { useClientSettingsHydrated } from "../../../hooks/useSettings";
import { composerDraftContentChanged } from "../../chat/composerSend.logic";
import type { ChatComposerProps } from "../../chat/ChatComposer";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import { useForkQuickReplySend } from "../assistantLook/quickReplies";
import { disconnectedChip, heldSendChip } from "./heldSendChip";
import { useForkQueuedStartRetry } from "./queuedStartRetry";
import {
  cancelForkHeldSend,
  type ForkSendWhenReadyProps,
  forkSendWhenReadyProps,
  heldRetry,
  releaseForkHeldSend,
  reholdRefusedSend,
  sendWaitOn,
  syncWaits,
  sendWaitText,
  upstreamOwnerOf,
  upstreamOwnerText,
  useForkHeldSendStore,
} from "./sendWhenReady.logic";

function notSent(description: string): void {
  toastManager.add(
    stackedThreadToast({
      type: "warning",
      title: "Message not sent: it is still in the composer",
      description,
    }),
  );
}

/** The composer props that hold a send the composer would refuse, show it waiting, and release it. */
export function useForkSendWhenReady(input: {
  readonly target: ComposerThreadTarget;
  readonly send: ChatComposerProps["onSend"];
  readonly bannerItems: ChatComposerProps["bannerItems"];
  readonly disconnected: boolean;
  readonly environmentLabel: string | null;
  readonly previousSend: boolean;
  readonly syncPhase: ThreadSyncPhase | null;
  readonly preparingMachine: boolean;
  readonly preparingWorktree: boolean;
  readonly rewinding: boolean;
  readonly sendingFeedback: boolean;
  readonly canOperate: boolean;
  readonly approvalPending: boolean;
  readonly questionPending: boolean;
  readonly editingQueued: boolean;
  readonly cloneBlocked: boolean;
  readonly busyElsewhere: boolean;
  readonly running: boolean;
  readonly canSteer: boolean;
  readonly followUpBehavior: ActiveTurnComposerAction;
}): ForkSendWhenReadyProps {
  const { target, send } = input;
  const targetKey = composerTargetKey(target);
  const held = useForkHeldSendStore((state) => state.byTargetKey[targetKey] !== undefined);
  const retry = useForkHeldSendStore((state) => state.byTargetKey[targetKey]?.retry);
  const settingsHydrated = useClientSettingsHydrated();
  const hasContent = useComposerDraftStore((state) =>
    composerDraftHasUserContent(state.getComposerDraft(target)),
  );
  const wait = sendWaitOn({
    disconnected: input.disconnected,
    previousSend: input.previousSend,
    ...syncWaits(input.syncPhase),
    preparingMachine: input.preparingMachine,
    preparingWorktree: input.preparingWorktree,
    rewinding: input.rewinding,
    sendingFeedback: input.sendingFeedback,
    settingsLoading: !settingsHydrated,
  });
  const owner = upstreamOwnerOf({
    approvalPending: input.approvalPending,
    questionPending: input.questionPending,
    cannotOperate: !input.canOperate,
    cloneBlocked: input.cloneBlocked,
    editingQueued: input.editingQueued,
    busyElsewhere: input.busyElsewhere,
  });
  const turn = {
    running: input.running,
    canSteer: input.canSteer,
    followUpBehavior: input.followUpBehavior,
  };

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- sends the held message in the render where its wait ended, with that render's send state
  useEffect(() => {
    if (!held) return;
    const before = useComposerDraftStore.getState().getComposerDraft(target);
    const release = releaseForkHeldSend({
      targetKey,
      wait,
      owner,
      turn,
      previousSend: input.previousSend,
      send,
    });
    if (release === null) return;
    // Sent or edited, the draft's content changed. Untouched, upstream refused it: most often a
    // send already under way, so it is held once more behind it; a second refusal is said, not silent.
    void Promise.resolve(release.sent).then(() => {
      const after = useComposerDraftStore.getState().getComposerDraft(target);
      if (composerDraftContentChanged(before, after)) return;
      if (heldRetry(targetKey) !== undefined) return;
      if (reholdRefusedSend(targetKey, release)) return;
      notSent("The thread could not take it yet. Send it again when it is ready.");
    });
  });

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- an edit, Esc, or leaving the thread drops the hold and leaves the text as a draft
  useEffect(() => {
    if (!held) return;
    let draft = useComposerDraftStore.getState().getComposerDraft(target);
    const stopWatchingDraft = useComposerDraftStore.subscribe((state) => {
      const next = state.getComposerDraft(target);
      if (composerDraftContentChanged(draft, next)) cancelForkHeldSend(targetKey);
      draft = next;
    });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.isComposing) cancelForkHeldSend(targetKey);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      stopWatchingDraft();
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [held, target, targetKey]);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- a hold belongs to the thread on screen: a new key (another thread, a draft that got its thread) drops it
  useEffect(() => () => cancelForkHeldSend(targetKey), [targetKey]);
  // The assistant look's quick-reply buttons send through this composer's send (quickReplies.ts).
  useForkQuickReplySend(targetKey, send);
  const retryChip = useForkQueuedStartRetry(target);
  const bannerItems = retryChip === null ? input.bannerItems : [...input.bannerItems, retryChip];

  const waitText = wait === null ? null : sendWaitText(wait, input.environmentLabel);
  const props = forkSendWhenReadyProps({
    targetKey,
    wait,
    owner,
    held,
    hasContent,
    waitText,
    onRefused: notSent,
  });
  if (!held) {
    // Upstream's disconnected state is laid over while a draft can be held, so say it here.
    if (wait !== "disconnected" || owner !== null || !hasContent) {
      return retryChip === null ? props : { ...props, bannerItems };
    }
    return { ...props, bannerItems: [...bannerItems, disconnectedChip(input.environmentLabel)] };
  }
  const status =
    owner !== null
      ? upstreamOwnerText(owner)
      : retry !== undefined
        ? "Sends after the send under way goes through"
        : waitText;
  const chip = heldSendChip(status, () => cancelForkHeldSend(targetKey));
  return { ...props, bannerItems: [...bannerItems, chip] };
}
