/**
 * Fork (assistant panel): the assistant's face at the bottom right of every thread, and the panel it
 * opens. Drawn over the workspace, never in its flow: the thread, its details card and its right
 * panel keep their size and place, and are only covered (assistantPanel.css).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import "./assistantPanel.css";

import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { type CSSProperties, use, useRef, useState } from "react";

import type { ComposerHandleRef } from "../../../composerHandleContext";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { BackgroundThreadContext } from "../../chat/backgroundThread";
import { AssistantFaceIcon } from "../assistantLook/AssistantFaceIcon";
import { assistantFaceLabel } from "./assistantPanel.logic";
import AssistantPanelBody from "./AssistantPanelBody";
import { AssistantPanelFrame } from "./AssistantPanelFrame";
import { useAssistantPanelStore } from "./assistantPanelStore";
import { createComposerSlot } from "./composerSlot";
import { useAssistantActivity, useQuestionCount, useUnseenReplies } from "./useAssistantActivity";
import { useAssistantPanelBehavior } from "./useAssistantPanelBehavior";
import type { AssistantHostChat } from "./useForkAssistantPanel";
import { useAssistantPanelMotion } from "./useAssistantPanelMotion";
import { type AssistantHostLayout, useAssistantPlacement } from "./useAssistantPlacement";

export function ForkAssistantCorner(props: {
  readonly host: AssistantHostChat;
  readonly assistantRef: ScopedThreadRef | null;
}) {
  const { assistantRef, host } = props;
  if (assistantRef === null || host.threadRef === null) return null;
  return (
    <AssistantCorner
      assistantRef={assistantRef}
      host={{ ...host, hostRef: host.threadRef }}
      composerRef={host.composerRef}
    />
  );
}

function AssistantCorner(props: {
  readonly assistantRef: ScopedThreadRef;
  readonly host: AssistantHostLayout;
  readonly composerRef: ComposerHandleRef;
}) {
  const { assistantRef, host } = props;
  const navigate = useNavigate();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [composer] = useState(createComposerSlot);
  const background = use(BackgroundThreadContext);
  const placement = useAssistantPlacement(rootRef, host);
  const activity = useAssistantActivity(assistantRef);
  const { covers, measured, view } = placement;
  const big = useAssistantPanelStore((state) => state.big);
  const open = useAssistantPanelStore((state) => state.open) && view !== "sheet";
  const motion = useAssistantPanelMotion({
    cornerRef: rootRef,
    open,
    big,
    place: view,
    width: placement.width,
  });
  const { shown } = motion;
  // Opening is what makes a message seen, so an open panel never says "new".
  const mood = open && activity.mood === "new" ? "quiet" : activity.mood;
  const unseen = useUnseenReplies(mood === "new" ? assistantRef : null, activity.lastVisitedAt);
  const questions = useQuestionCount(mood === "question" ? assistantRef : null);
  const news = mood === "new" ? (unseen?.count ?? 1) : mood === "question" ? questions : 0;
  const openPage = () => {
    useAssistantPanelStore.getState().close();
    void navigate({
      to: "/$environmentId/$threadId",
      params: buildThreadRouteParams(assistantRef),
    });
  };
  const { close, rememberFocus } = useAssistantPanelBehavior({
    rootRef,
    assistantRef,
    host,
    open,
    covers,
    view,
    width: placement.width,
    background,
    hostComposerRef: props.composerRef,
    composer,
    openPage,
  });

  if (view === "sheet") return <div ref={rootRef} hidden />;
  // The thread's area ends above an open terminal drawer; the right panel beside it does not.
  const drawer = view === "code" || view === "max" ? 0 : measured.drawerHeight;
  const column = view === "code" || view === "max" ? measured.panelWidth : 0;
  return (
    <div
      ref={rootRef}
      data-fork-assistant-corner=""
      data-open={shown}
      style={{ "--fork-assistant-drawer": `${drawer}px` } as CSSProperties}
      onFocus={rememberFocus}
    >
      {/* Two parts side by side, so Bigger darkens the thread and leaves the code as dark as it was. */}
      <div
        data-fork-assistant-dim={shown && covers === "all"}
        aria-hidden="true"
        style={{ right: column }}
        onClick={close}
      />
      <div
        data-fork-assistant-dim={shown && covers !== "nothing"}
        aria-hidden="true"
        style={{ left: "auto", width: column }}
        onClick={close}
      />
      <AssistantPanelFrame motion={motion}>
        <PanelHeader big={big} resizable={placement.resizable} onClose={close} />
        {/* Its keys are the panel's: the chat behind it leaves them alone. */}
        <div data-side-chat-pane="" data-fork-assistant-body="">
          <AssistantPanelBody
            key={scopedThreadKey(assistantRef)}
            threadRef={assistantRef}
            hostRef={host.hostRef}
            composer={composer}
            shown={shown}
            onOpenPage={openPage}
          />
        </div>
      </AssistantPanelFrame>
      <button
        type="button"
        data-fork-assistant-button=""
        aria-label={assistantFaceLabel(mood, news)}
        aria-expanded={open}
        onClick={
          open
            ? close
            : () => useAssistantPanelStore.getState().show(unseen?.firstMessageId ?? null)
        }
      >
        <AssistantFaceIcon mood={mood} className="size-full" />
        {!open && news > 0 ? (
          <span data-fork-assistant-count={mood} aria-hidden="true">
            {news}
          </span>
        ) : null}
      </button>
    </div>
  );
}

function PanelHeader(props: {
  readonly big: boolean;
  readonly resizable: boolean;
  readonly onClose: () => void;
}) {
  return (
    <header data-fork-assistant-header="">
      <h2>Assistant</h2>
      {props.resizable ? (
        <button type="button" onClick={() => useAssistantPanelStore.getState().setBig(!props.big)}>
          {props.big ? "Smaller" : "Bigger"}
        </button>
      ) : null}
      <button type="button" data-fork-assistant-close="" onClick={props.onClose}>
        Close
      </button>
    </header>
  );
}
