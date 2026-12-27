/**
 * Fork (assistant panel): what opening and closing does to the rest of the window. What the panel
 * covers turns inert, never closed or moved; Escape and the panel buttons reach the assistant first;
 * a person opening the right panel or another thread sees that instead; focus goes back.
 */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import {
  type FocusEvent,
  type RefObject,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
} from "react";

import type { ComposerHandleRef } from "../../../composerHandleContext";
import { resolveShortcutCommand } from "../../../keybindings";
import { isElementOfAnyWindow, useOwnerWindow } from "../../../lib/ownerWindow";
import { selectThreadPanelOpen, useRightPanelStore } from "../../../rightPanelStore";
import { primaryServerKeybindingsAtom } from "../../../state/server";
import { registerCommands } from "../../../shortcuts/dispatcher";
import { ESCAPE_LAYER_SELECTOR } from "../../chat/composerFocusRedirect";
import type { AssistantPlacement } from "./assistantPanel.logic";
import { personPanelActions, useAssistantPanelStore } from "./assistantPanelStore";
import { CHAT_COLUMN, RIGHT_PANEL } from "./useAssistantPlacement";
import { PAGE } from "./usePagePlacement";

/** Layers that take Escape before the panel does; the find bar closes with it as well. */
const DETAILS_CARD = '[data-thread-details-panel="inline"]';
const OWN_ESCAPE = "[data-thread-find-bar]";

/**
 * The thread shown last and whether the open panel lay over it. Kept outside the component: a new
 * chat's first message replaces the chat view, and the corner in it.
 */
let lastHost: { key: string; covered: boolean } | null = null;

const close = () => useAssistantPanelStore.getState().close();

function markWorkspace(
  box: HTMLElement,
  marks: {
    readonly view: AssistantPlacement["view"];
    readonly covers: AssistantPlacement["covers"] | null;
    readonly width: number;
  } | null,
) {
  const set = (name: string, value: string | null | undefined) =>
    value == null ? box.removeAttribute(name) : box.setAttribute(name, value);
  set("data-fork-assistant-view", marks?.view);
  set("data-fork-assistant-covers", marks?.covers);
  if (marks === null) box.style.removeProperty("--fork-assistant-width");
  else box.style.setProperty("--fork-assistant-width", `${marks.width}px`);
}

export function useAssistantPanelBehavior(input: {
  readonly rootRef: RefObject<HTMLElement | null>;
  readonly assistantRef: ScopedThreadRef;
  readonly hostRef: ScopedThreadRef;
  readonly hostKey: string;
  readonly rightPanelOpen: boolean;
  readonly open: boolean;
  readonly covers: AssistantPlacement["covers"];
  readonly view: AssistantPlacement["view"];
  readonly width: number;
  /** The chat is kept under Settings: it takes no keys and hides no preview. */
  readonly background: boolean;
  readonly hostComposerRef: ComposerHandleRef | null;
  /** The panel's own composer. */
  readonly composer: ComposerHandleRef;
  readonly openPage: () => void;
  readonly show: () => void;
}): {
  readonly close: () => void;
  readonly rememberFocus: (event: FocusEvent<HTMLElement>) => void;
} {
  const {
    assistantRef,
    background,
    composer,
    covers,
    hostComposerRef,
    hostKey,
    hostRef,
    open,
    rootRef,
    view,
    width,
  } = input;
  const ownerWindow = useOwnerWindow();
  const keybindings = useAtomValue(primaryServerKeybindingsAtom);
  const focusBefore = useRef<HTMLElement | null>(null);
  const hostThreadKey = scopedThreadKey(hostRef);
  const assistantKey = scopedThreadKey(assistantRef);

  // The thread you picked is what you want to see, unless it shows beside the panel anyway.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- closes a panel that would cover the thread the route just moved to, before it paints
  useLayoutEffect(() => {
    if (lastHost !== null && lastHost.key !== hostKey && lastHost.covered) close();
    lastHost = { key: hostKey, covered: open && covers === "all" };
  }, [covers, hostKey, open]);

  // Each change overwrites the last: taken away in between, a movement would lose its duration.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- writes the view on the workspace box, an element this component does not render
  useLayoutEffect(() => {
    const box = rootRef.current?.parentElement;
    if (box) markWorkspace(box, { view, covers: open ? covers : null, width });
  }, [covers, open, rootRef, view, width]);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- takes the view off the workspace box when the corner leaves it
  useLayoutEffect(() => {
    const box = rootRef.current?.parentElement;
    return () => {
      if (box) markWorkspace(box, null);
    };
  }, [rootRef]);

  // The floating preview is its own layer over the page, wherever its slot is.
  const hidesPreviews = open && !background;
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- parks the floating preview drawn above the page while the panel is open, through an attribute on the document
  useLayoutEffect(() => {
    if (!hidesPreviews) return;
    const root = ownerWindow.document.documentElement;
    root.toggleAttribute("data-fork-assistant-open", true);
    return () => {
      root.toggleAttribute("data-fork-assistant-open", false);
    };
  }, [hidesPreviews, ownerWindow]);

  // Each render: the drawer and the panel's content mount after the assistant opened, too.
  const coveredElements = useRef(new Set<Element>());
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- sets inert on covered elements this component does not render
  useLayoutEffect(() => {
    const box = rootRef.current?.parentElement;
    const next = new Set<Element>();
    if (box && open && view === "page" && covers === "all") {
      for (const page of box.parentElement?.querySelectorAll(PAGE) ?? []) next.add(page);
    }
    const column = box?.querySelector(CHAT_COLUMN);
    if (box && open && covers === "nothing") {
      const card = column?.querySelector(DETAILS_CARD);
      if (card) next.add(card);
    }
    if (box && open && covers !== "nothing") {
      const panel = box.querySelector(RIGHT_PANEL);
      // The top bar of each stays bright, and in reach.
      if (covers === "all") {
        for (const child of column?.children ?? []) {
          if (!child.matches("[data-chat-header]")) next.add(child);
        }
      }
      // Everything in the right panel beside the way down to its tab bar.
      let kept = panel?.querySelector("[data-right-panel-tabbar]") ?? null;
      while (panel && kept && kept !== panel) {
        const parent: Element | null = kept.parentElement;
        for (const child of parent?.children ?? []) if (child !== kept) next.add(child);
        kept = parent;
      }
    }
    for (const element of coveredElements.current) {
      if (!next.has(element)) element.removeAttribute("inert");
    }
    for (const element of next) element.setAttribute("inert", "");
    coveredElements.current = next;
  });
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- gives back what an unmounting corner made inert
  useLayoutEffect(
    () => () => {
      for (const element of coveredElements.current) element.removeAttribute("inert");
      coveredElements.current.clear();
    },
    [],
  );

  // After the covers are gone, or the element could not take the focus.
  const wasOpen = useRef(false);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- gives the focus back once the closed panel has left the page
  useLayoutEffect(() => {
    if (open) {
      wasOpen.current = true;
      return;
    }
    if (!wasOpen.current) return;
    wasOpen.current = false;
    const active = ownerWindow.document.activeElement;
    // Someone who closed it by clicking elsewhere has the focus there already.
    if (
      active !== null &&
      active !== ownerWindow.document.body &&
      !rootRef.current?.contains(active)
    ) {
      return;
    }
    const before = focusBefore.current;
    focusBefore.current = null;
    if (before?.isConnected && before.closest("[inert]") === null)
      before.focus({ preventScroll: true });
    if (before === null || ownerWindow.document.activeElement !== before) {
      hostComposerRef?.current?.focusAtEnd();
    }
  }, [hostComposerRef, open, ownerWindow, rootRef]);

  const openPage = useEffectEvent(() => input.openPage());
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- listens to the panel store while open: a person's own panel action closes the assistant
  useEffect(() => {
    if (!open) return;
    const seen = { host: personPanelActions(hostThreadKey), own: personPanelActions(assistantKey) };
    const surfaces = () =>
      useRightPanelStore.getState().byThreadKey[hostThreadKey]?.surfaces.length ?? 0;
    let shown = surfaces();
    return useRightPanelStore.subscribe((state) => {
      // A link in an assistant on another server opened its own page's panel: go and look there.
      if (personPanelActions(assistantKey) > seen.own) return openPage();
      const actions = personPanelActions(hostThreadKey);
      const now = surfaces();
      const acted = actions > seen.host && now >= shown;
      seen.host = actions;
      shown = now;
      if (acted && state.byThreadKey[hostThreadKey]?.isOpen === true) close();
    });
  }, [assistantKey, hostThreadKey, open]);

  /** Whether the right panel or the details card is open under the assistant. */
  const isCovered = (what: "rightPanel" | "threadPanel") =>
    what === "rightPanel"
      ? input.rightPanelOpen
      : view === "side" &&
        selectThreadPanelOpen(
          useRightPanelStore.getState().threadPanelVisibilityByThreadKey,
          hostRef,
          "inline",
        );
  /** Its button or key while covered means "show me that", not "close it". */
  const uncover = (event: Event, what: "rightPanel" | "threadPanel") => {
    if (isCovered(what)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
    close();
  };

  const onKeyDown = useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape") {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      const target = isElementOfAnyWindow(event.target) ? event.target : null;
      const composers = [composer.current, hostComposerRef?.current];
      if (
        ownerWindow.document.querySelector(ESCAPE_LAYER_SELECTOR) !== null ||
        target?.closest(OWN_ESCAPE) ||
        composers.some((handle) => handle?.isModelPickerOpen() || handle?.isVoiceInputActive())
      ) {
        return;
      }
      // With an empty message box the same key stops the work (thread.stop).
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
      return;
    }
    const command = resolveShortcutCommand(event, keybindings);
    if (command === "rightPanel.toggle") uncover(event, "rightPanel");
    if (command === "threadPanel.toggle") uncover(event, "threadPanel");
  });
  const onClick = useEffectEvent((event: MouseEvent) => {
    const target = isElementOfAnyWindow(event.target) ? event.target : null;
    if (target === null || !rootRef.current?.parentElement?.contains(target)) return;
    if (target.closest("[data-right-panel-toggle]")) uncover(event, "rightPanel");
    else if (target.closest("[data-thread-panel-toggle]")) uncover(event, "threadPanel");
  });
  const listening = open && !background;
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- window listeners in the capture phase, ahead of the chat's own Escape and panel handlers, while the panel is open
  useEffect(() => {
    if (!listening) return;
    const keyDown = (event: KeyboardEvent) => onKeyDown(event);
    const click = (event: MouseEvent) => onClick(event);
    ownerWindow.addEventListener("keydown", keyDown, true);
    ownerWindow.addEventListener("click", click, true);
    return () => {
      ownerWindow.removeEventListener("keydown", keyDown, true);
      ownerWindow.removeEventListener("click", click, true);
    };
  }, [listening, ownerWindow]);

  const toggle = useEffectEvent((event: KeyboardEvent) => {
    if (view === "sheet") return false;
    event.preventDefault();
    if (event.repeat) return;
    // Asked open, not yet on screen while its body loads: a second press still closes it.
    if (useAssistantPanelStore.getState().open) close();
    else input.show();
  });
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- registers the assistant's key while its face is on screen
  useEffect(
    () =>
      background
        ? undefined
        : registerCommands({ "assistant.toggle": (event) => toggle(event) }, { capture: true }),
    [background],
  );

  return {
    close,
    // Opening takes the focus from where it goes back to on close.
    rememberFocus: (event) => {
      const from = event.relatedTarget;
      if (from instanceof HTMLElement && !event.currentTarget.contains(from)) {
        focusBefore.current = from;
      }
    },
  };
}
