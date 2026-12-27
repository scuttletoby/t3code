/**
 * Fork (assistant): the face at the end of a thread's top bar, which opens the assistant. On the
 * assistant's own page it only shows its state, and the line under the title says when it waits.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { ReactNode } from "react";
import { Platform, View } from "react-native";

import type { AppBarProps } from "../../components/ui/AppBar.types";
import { Toolbar } from "../../components/ui/Toolbar";
import { useOpenWorkspaceDetail } from "../../features/layout/useOpenWorkspaceDetail";
import { forkShownAssistantAtom } from "../calmSidebar/threadRolesAtom";
import { AssistantFaceButton } from "./AssistantFaceButton";
import { useAssistantFace } from "./useAssistantFace";

const HEADER_FACE_SIZE = 32;
/** What upstream counts for one button beside the title (client-runtime's mobileThreadTitle.ts). */
const HEADER_BUTTON_ROOM = 56;

type TitleMenu = NonNullable<AppBarProps["titleMenu"]>;

interface HeaderThread {
  readonly environmentId: string;
  readonly id: string;
}

const isThread = (ref: ScopedThreadRef, thread: HeaderThread | undefined) =>
  thread !== undefined && ref.environmentId === thread.environmentId && ref.threadId === thread.id;

/** Spread last into a thread's top bar; `{}` without an assistant leaves it upstream's. */
export function useForkHeaderFace(
  thread: HeaderThread | undefined,
  items: TitleMenu["items"],
  paneWidth: TitleMenu["paneWidth"],
): { readonly trailing?: ReactNode; readonly titleMenu?: AppBarProps["titleMenu"] } {
  const threadRef = useAtomValue(forkShownAssistantAtom);
  if (threadRef === null) return {};
  const face = <HeaderFace own={isThread(threadRef, thread)} />;
  return {
    // The iOS bar takes its items by element type, so the native item is made here.
    trailing: Platform.OS === "ios" ? <Toolbar.Custom>{face}</Toolbar.Custom> : face,
    titleMenu: { items, paneWidth: paneWidth - HEADER_BUTTON_ROOM },
  };
}

/** Reads the state itself: the iOS bar keeps the element it was given. */
function HeaderFace(props: { readonly own: boolean }) {
  const assistant = useAssistantFace();
  const openDetail = useOpenWorkspaceDetail();
  if (assistant === null) return null;
  const { environmentId, threadId } = assistant.threadRef;
  return (
    <View className="size-11 items-center justify-center">
      <AssistantFaceButton
        assistant={assistant}
        size={HEADER_FACE_SIZE}
        onPress={
          props.own
            ? undefined
            : () =>
                openDetail({
                  name: "Thread",
                  params: { environmentId: String(environmentId), threadId: String(threadId) },
                })
        }
      />
    </View>
  );
}

/** The line under the assistant's title while it waits, unless the connection has something to say. */
export function useForkAssistantSubtitle(header: {
  readonly thread?: HeaderThread;
  readonly statusLabel: string | null;
}): { readonly subtitle?: string; readonly subtitleAccent?: boolean } {
  const assistant = useAssistantFace();
  return assistant !== null &&
    assistant.mood === "question" &&
    header.statusLabel === null &&
    isThread(assistant.threadRef, header.thread)
    ? { subtitle: "Waiting for you", subtitleAccent: true }
    : {};
}
