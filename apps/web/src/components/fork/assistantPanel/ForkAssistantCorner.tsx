/**
 * Fork (assistant panel): the assistant's face at the bottom right of every page, and the panel it
 * opens. Drawn over the workspace, never in its flow: the details card and the right panel are only
 * covered (assistantPanel.css), and the thread's text steps aside at its own width (useChatAside).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import "./assistantPanel.css";

import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import { assistantFaceLabel } from "@t3tools/client-runtime/state/thread-roles";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { useNavigate } from "@tanstack/react-router";
import { type CSSProperties, type RefObject, use, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { ComposerHandleRef } from "../../../composerHandleContext";
import { trackRequiredChunkLoad } from "../../../lib/chunkReloadGuard";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { BackgroundThreadContext } from "../../chat/backgroundThread";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import { AssistantFaceIcon } from "../assistantLook/AssistantFaceIcon";
import type { AssistantPlacement } from "./assistantPanel.logic";
import { AssistantPanelFrame } from "./AssistantPanelFrame";
import { useAssistantPanelStore } from "./assistantPanelStore";
import { createComposerSlot } from "./composerSlot";
import { useAssistantActivity, useQuestionCount, useUnseenReplies } from "./useAssistantActivity";
import { useAssistantPanelBehavior } from "./useAssistantPanelBehavior";
import type { AssistantHostChat } from "./useForkAssistantPanel";
import { useAssistantPanelMotion } from "./useAssistantPanelMotion";
import { type AssistantHostLayout, useAssistantPlacement } from "./useAssistantPlacement";
import { useChatAside } from "./useChatAside";

// Imported on first open: a static import pulls ChatView into whatever loads the chat layout, tests
// that stub the thread view included. It mounts in the sync update that opens the panel, never in a
// Suspense retry: tiptap destroys an editor whose mount effect has not run within 1 ms.
type PanelBody = typeof import("./AssistantPanelBody").default;
let loadedBody: PanelBody | undefined;
const loadBody = async () =>
  (loadedBody ??= (await trackRequiredChunkLoad(() => import("./AssistantPanelBody"))).default);

export function ForkAssistantCorner(props: {
  readonly host: AssistantHostChat;
  readonly assistantRef: ScopedThreadRef | null;
}) {
  const { assistantRef, host } = props;
  if (assistantRef === null || host.threadRef === null) return null;
  return (
    <ThreadCorner
      assistantRef={assistantRef}
      host={{ ...host, hostRef: host.threadRef }}
      composerRef={host.composerRef}
    />
  );
}

function ThreadCorner(props: {
  readonly assistantRef: ScopedThreadRef;
  readonly host: AssistantHostLayout;
  readonly composerRef: ComposerHandleRef;
}) {
  const { host } = props;
  const rootRef = useRef<HTMLDivElement | null>(null);
  const { chat, measured, ...placement } = useAssistantPlacement(rootRef, host);
  const overRightPanel = placement.view === "code" || placement.view === "max";
  return (
    <AssistantCorner
      assistantRef={props.assistantRef}
      composerRef={props.composerRef}
      rootRef={rootRef}
      placement={placement}
      hostRef={host.hostRef}
      hostKey={scopedThreadKey(host.hostRef)}
      rightPanelOpen={host.rightPanelOpen}
      // The thread's area ends above an open terminal drawer; the right panel beside it does not.
      drawer={overRightPanel ? 0 : measured.drawerHeight}
      column={overRightPanel ? measured.panelWidth : 0}
      chatLeft={chat.left}
    />
  );
}

/** The face and the panel over the box they are drawn in, whatever that box holds. */
export function AssistantCorner(props: {
  readonly assistantRef: ScopedThreadRef;
  readonly rootRef: RefObject<HTMLDivElement | null>;
  readonly placement: AssistantPlacement;
  /** The thread on screen, or the assistant's own where there is none. */
  readonly hostRef: ScopedThreadRef;
  /** What is on screen: another one closes a panel that lies over it. */
  readonly hostKey: string;
  readonly rightPanelOpen: boolean;
  readonly composerRef: ComposerHandleRef | null;
  readonly drawer: number;
  readonly column: number;
  /** Where the thread's text stands while the panel is closed. */
  readonly chatLeft?: number;
}) {
  const { assistantRef, column, placement, rootRef } = props;
  const navigate = useNavigate();
  const [composer] = useState(createComposerSlot);
  const [Body, setBody] = useState(() => loadedBody);
  const background = use(BackgroundThreadContext);
  const activity = useAssistantActivity(assistantRef);
  const { covers, view } = placement;
  const big = useAssistantPanelStore((state) => state.big);
  const wantsOpen = useAssistantPanelStore((state) => state.open) && view !== "sheet";
  // Until its body is in, an asked-for panel stays closed: it never slides in empty.
  const open = wantsOpen && Body !== undefined;
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- imports the panel body when the panel is asked open, then mounts it with the open in one sync update
  useEffect(() => {
    if (!wantsOpen || Body !== undefined) return;
    let current = true;
    loadBody().then(
      (body) => {
        if (current) flushSync(() => setBody(() => body));
      },
      (error: unknown) => {
        if (!current) return;
        useAssistantPanelStore.getState().close();
        toastManager.add(
          stackedThreadToast({
            type: "error",
            title: "The assistant could not open",
            description: error instanceof Error ? error.message : String(error),
          }),
        );
      },
    );
    return () => {
      current = false;
    };
  }, [wantsOpen, Body]);
  const motion = useAssistantPanelMotion({
    cornerRef: rootRef,
    open,
    big,
    place: view,
    width: placement.width,
  });
  const { shown } = motion;
  useChatAside(rootRef, {
    hostKey: props.hostKey,
    shown,
    big,
    left: props.chatLeft ?? 0,
    aside: placement.aside,
  });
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
  const show = () => useAssistantPanelStore.getState().show(unseen?.firstMessageId ?? null);
  const { close, rememberFocus } = useAssistantPanelBehavior({
    rootRef,
    assistantRef,
    hostRef: props.hostRef,
    hostKey: props.hostKey,
    rightPanelOpen: props.rightPanelOpen,
    open,
    covers,
    view,
    width: placement.width,
    background,
    hostComposerRef: props.composerRef,
    composer,
    openPage,
    show,
  });

  if (view === "sheet") return <div ref={rootRef} hidden />;
  return (
    <div
      ref={rootRef}
      data-fork-assistant-corner=""
      data-open={shown}
      style={{ "--fork-assistant-drawer": `${props.drawer}px` } as CSSProperties}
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
        <PanelHeader
          big={big}
          resizable={placement.resizable}
          onOpenPage={openPage}
          onClose={close}
        />
        {/* Its keys are the panel's: the chat behind it leaves them alone. */}
        <div data-side-chat-pane="" data-fork-assistant-body="">
          {Body === undefined ? null : (
            <Body
              key={scopedThreadKey(assistantRef)}
              threadRef={assistantRef}
              hostRef={props.hostRef}
              composer={composer}
              shown={shown}
              onOpenPage={openPage}
            />
          )}
        </div>
      </AssistantPanelFrame>
      <button
        type="button"
        data-fork-assistant-button=""
        aria-label={assistantFaceLabel(mood, news)}
        aria-expanded={open}
        onClick={wantsOpen ? close : show}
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
  readonly onOpenPage: () => void;
  readonly onClose: () => void;
}) {
  return (
    <header data-fork-assistant-header="">
      <h2>Assistant</h2>
      {/* Its page has what a thread's page has: the menu, its own window, its right panel. */}
      <button type="button" aria-label="Open the assistant's page" onClick={props.onOpenPage}>
        Page
      </button>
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
