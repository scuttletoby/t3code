/**
 * Fork (assistant panel): the open panel's conversation, the assistant's own thread in a second chat
 * view, as a side chat is.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from "react";

import { ComposerHandleContext } from "../../../composerHandleContext";
import { observeResize } from "../../../lib/observeResize";
import { hostRightPanel } from "../../../rightPanelStore";
import { useQuietThreadShell } from "../../../state/entities";
import { useEnvironmentShellStatus } from "../../../state/shell";
import { useEnvironmentThread } from "../../../state/threads";
import {
  isThreadRouteSnapshotAuthoritative,
  resolveThreadRouteRenderState,
} from "../../../threadRoutes";
import { useThreadPopout } from "../../../threadPopoutStore";
import ChatView from "../../ChatView";
import { PoppedOutThreadState } from "../../ThreadPopoutHost";
import { useThreadLoadFailure } from "../../ThreadRouteView";
import { BackgroundThreadContext, HiddenThreadContext } from "../../chat/backgroundThread";
import { AssistantPanelRowsContext } from "../assistantLook/useForkAssistantLook";
import { useAssistantPanelStore } from "./assistantPanelStore";
import { useClosedPanelThread } from "./closedPanelThread";
import type { ComposerSlot } from "./composerSlot";

export default function AssistantPanelBody(props: {
  readonly threadRef: ScopedThreadRef;
  readonly hostRef: ScopedThreadRef;
  readonly composer: ComposerSlot;
  /** False while the closed panel keeps its content out of sight. */
  readonly shown: boolean;
  readonly onOpenPage: () => void;
}) {
  const { threadRef, hostRef, shown } = props;
  const { environmentId, threadId } = threadRef;
  const newFrom = useAssistantPanelStore((state) => state.newFrom);
  const poppedOut = useThreadPopout(threadRef) !== undefined;
  // Another server's files are not this thread's, so the panel cannot show them beside it; a page
  // without a thread has no right panel.
  const hosted =
    shown && environmentId === hostRef.environmentId && threadId !== hostRef.threadId && !poppedOut;
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- registers the thread on screen as the one whose right panel shows what the assistant's links open
  useEffect(
    () => (hosted ? hostRightPanel({ environmentId, threadId }, hostRef) : undefined),
    [environmentId, hostRef, hosted, threadId],
  );

  const shell = useQuietThreadShell(threadRef);
  const detail = useEnvironmentThread(
    shell === null ? environmentId : null,
    shell === null ? threadId : null,
  );
  const renderState = resolveThreadRouteRenderState({
    bootstrapComplete: isThreadRouteSnapshotAuthoritative(useEnvironmentShellStatus(environmentId)),
    serverThreadExists: shell !== null,
    serverThreadDeleted: shell?.deletedAt != null,
    unlistedThreadDetail: detail,
    draftThreadExists: false,
  });
  const failure = useThreadLoadFailure(
    shell === null ? threadRef : null,
    renderState,
    detail.error,
  );

  useClosedPanelThread(shown || poppedOut || shell === null ? null : threadRef);

  if (poppedOut) return <PoppedOutThreadState threadRef={threadRef} />;
  if (shell === null) {
    return (
      <p className="p-4 text-sm text-muted-foreground" role="status">
        {renderState === "missing" || failure !== null
          ? "Could not load this thread"
          : "Loading the conversation…"}
      </p>
    );
  }
  return (
    <AssistantPanelRowsContext value={{ newFrom }}>
      <BackgroundThreadContext value>
        <HiddenThreadContext value={!shown}>
          <ComposerHandleContext value={props.composer}>
            <ChatView
              environmentId={environmentId}
              threadId={threadId}
              routeKind="server"
              embedded={{
                hostRef,
                // The diff panel and the terminal are the thread page's own.
                openToolDiff: props.onOpenPage,
                runShellCommand: props.onOpenPage,
              }}
            />
            <FocusComposer composer={props.composer} shown={shown} />
            <MessageBoxRows composer={props.composer} />
          </ComposerHandleContext>
        </HiddenThreadContext>
      </BackgroundThreadContext>
    </AssistantPanelRowsContext>
  );
}

/** Puts the focus in the panel's message box each time it opens, once the box is there. */
function FocusComposer(props: { readonly composer: ComposerSlot; readonly shown: boolean }) {
  const { composer, shown } = props;
  const ready = useSyncExternalStore(composer.subscribe, () => composer.current !== null);
  const focused = useRef(false);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- focuses the opened panel's composer once it is there
  useEffect(() => {
    if (!shown) focused.current = false;
    if (!shown || !ready || focused.current) return;
    focused.current = true;
    // A touch screen's keyboard would cover what was just opened.
    if (!window.matchMedia("(pointer: coarse)").matches) composer.current?.focusAtEnd();
  }, [composer, ready, shown]);
  return null;
}

/**
 * One row is enough for one line. From two lines on the text gets the whole width and the buttons a
 * row below, and it stays so until the box is empty: it must not flip back while someone types.
 */
function MessageBoxRows({ composer }: { readonly composer: ComposerSlot }) {
  const ready = useSyncExternalStore(composer.subscribe, () => composer.current !== null);
  const marker = useRef<HTMLSpanElement | null>(null);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- measures the composer's text, which upstream renders, and marks the panel for its stylesheet
  useLayoutEffect(() => {
    const panel = marker.current?.closest<HTMLElement>("[data-fork-assistant-body]");
    const form = panel?.querySelector<HTMLElement>("[data-chat-composer-form]");
    if (!ready || !panel || !form) return;
    const update = () => {
      const body = form.querySelector<HTMLElement>("[data-chat-composer-body]");
      const editor = body?.querySelector<HTMLElement>('[data-testid="composer-editor"]');
      if (!body || !editor) return;
      const { paddingBottom, paddingTop } = getComputedStyle(body);
      const content =
        body.clientHeight - Number.parseFloat(paddingTop) - Number.parseFloat(paddingBottom);
      const oneLine = content < 1.6 * Number.parseFloat(getComputedStyle(editor).lineHeight);
      if (!oneLine) panel.dataset.tall = "";
      else if (editor.textContent.trim() === "") delete panel.dataset.tall;
    };
    update();
    const typed = new MutationObserver(update);
    typed.observe(form, { characterData: true, childList: true, subtree: true });
    const stop = observeResize([form], update);
    return () => {
      typed.disconnect();
      stop?.();
      delete panel.dataset.tall;
    };
  }, [ready]);
  return <span ref={marker} hidden />;
}
