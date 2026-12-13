/**
 * Fork (assistant texting look): what ThreadFeed.tsx's seam lines call. While the thread does not
 * hold the assistant role now, or this device's switch is off, `useLook` gives the off look: no
 * bubble style, no face, the `send_to_user` row and the cards stay upstream's, at upstream's sizes.
 */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts";
import type { LegendListRef } from "@legendapp/list/react-native";
import { htmlRenderFrameHeight } from "@t3tools/shared/htmlRender";
import { Atom } from "effect/reactivity";
import {
  type ReactNode,
  type RefObject,
  useLayoutEffect,
  useRef,
  useSyncExternalStore,
} from "react";
import { View } from "react-native";

import { htmlRenderRowHeight } from "../../features/threads/HtmlRenderWebView";
import type { ThreadFeedRow } from "../../features/threads/pending-thread-feed";
import {
  CARD_INDENT,
  cardColumnWidth,
  FACE_GAP,
  FACE_SIZE,
  type Look,
  loadOrFallback,
  OFF_LOOK,
  ON_LOOK,
} from "./assistantLook.logic";
import type { AssistantLookStore } from "./assistantLookStore";

export { cardBesideFace, type Look, rowProps, sentAsReply } from "./assistantLook.logic";

interface Wiring {
  readonly store: AssistantLookStore;
  readonly isAssistantThreadAtom: (key: string) => Atom.Atom<boolean>;
}

const NOT_ASSISTANT = Atom.make(false);
const UPSTREAM_LOOK: Wiring = {
  store: { get: () => false, set: () => {}, subscribe: () => () => {} },
  isAssistantThreadAtom: () => NOT_ASSISTANT,
};
let wiring: Wiring | undefined;

/**
 * Loaded on the first look, not on import: upstream's tests load ThreadFeed without expo-sqlite
 * or the connection catalog. Metro resolves the requires; where a module is not found (vitest),
 * upstream's look quietly; any other failure is logged as an error, then upstream's look.
 */
function loadWiring(): Wiring {
  if (wiring !== undefined) return wiring;
  wiring = loadOrFallback<Wiring>(
    () => ({
      store: (require("./assistantLookDeviceStore") as typeof import("./assistantLookDeviceStore"))
        .assistantLookDeviceStore,
      isAssistantThreadAtom: (require("./threadRolesAtom") as typeof import("./threadRolesAtom"))
        .isAssistantThreadAtom,
    }),
    UPSTREAM_LOOK,
    (cause) =>
      console.error("[fork assistant-look] could not load; showing upstream's look", { cause }),
  );
  return wiring;
}

export function useLook(environmentId: EnvironmentId, threadId: ThreadId): Look {
  const { store, isAssistantThreadAtom } = loadWiring();
  const enabled = useSyncExternalStore(store.subscribe, store.get);
  const isAssistant = useAtomValue(
    isAssistantThreadAtom(scopedThreadKey({ environmentId, threadId })),
  );
  return enabled && isAssistant ? ON_LOOK : OFF_LOOK;
}

const FACE = {
  position: "absolute",
  top: 0,
  left: -(FACE_SIZE + FACE_GAP),
  width: FACE_SIZE,
  height: FACE_SIZE,
  borderRadius: FACE_SIZE / 2,
  gap: FACE_SIZE * 0.2,
  paddingBottom: FACE_SIZE * 0.12,
} as const;
const EYE_SIZE = 4;
const EYE = { width: EYE_SIZE, height: EYE_SIZE, borderRadius: EYE_SIZE / 2 } as const;

/** The assistant's face: a circle with two eyes, no animation, in the margin left of its row. */
function FaceCircle() {
  return (
    <View
      pointerEvents="none"
      accessible={false}
      className="flex-row items-center justify-center bg-primary"
      style={FACE}
    >
      <View className="bg-primary-foreground" style={EYE} />
      <View className="bg-primary-foreground" style={EYE} />
    </View>
  );
}

/**
 * The bubble's backdrop (upstream's message-bubble shape and color, the corner by the face less
 * round, as on the web) and the assistant's face. As the row's first child it draws under the
 * reply's text.
 */
export function Face(props: { readonly look: Look }) {
  if (!props.look.on) return null;
  return (
    <>
      <View
        pointerEvents="none"
        accessible={false}
        className="absolute inset-0 rounded-2xl rounded-tl-md bg-user-bubble"
      />
      <FaceCircle />
    </>
  );
}

const BESIDE_FACE = { position: "relative", marginLeft: CARD_INDENT } as const;

/**
 * A card the assistant shows (drawn by upstream at the column's width, `cardBesideFace`) in the
 * assistant's column, its face beside the card's top, as its replies sit. No bubble: the card keeps
 * its own frame.
 */
export function BesideFace(props: { readonly row: ReactNode }) {
  return (
    <View style={BESIDE_FACE}>
      <FaceCircle />
      {props.row}
    </View>
  );
}

/**
 * A visual's fixed row height in the assistant's column: its frame height depends on its width,
 * so it is worked out at the column's narrower width. Off, or any other row: `undefined`, and the
 * size is upstream's.
 */
export function cardRowHeight(
  entry: ThreadFeedRow,
  look: Look,
  contentWidth: number,
): number | undefined {
  if (!look.on || entry.type !== "html-render") return undefined;
  return htmlRenderRowHeight(htmlRenderFrameHeight(entry.render, cardColumnWidth(contentWidth)));
}

/**
 * The list keeps measured sizes; a visual's height changes with the look (its width does), so a
 * flip while the feed holds a visual clears the size cache, as upstream's effect does for a width
 * change. Nothing on the first draw, and nothing without a visual.
 */
export function useClearSizesOnLookChange(
  look: Look,
  hasHtmlRenders: boolean,
  listRef: RefObject<LegendListRef | null>,
): void {
  const drawnOn = useRef(look.on);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- clears LegendList size caches after the commit that draws the rows in the other look
  useLayoutEffect(() => {
    if (drawnOn.current === look.on) return;
    drawnOn.current = look.on;
    if (hasHtmlRenders) listRef.current?.clearCaches({ mode: "sizes" });
  }, [look.on, hasHtmlRenders, listRef]);
}
