/**
 * Fork (assistant texting look): what ThreadFeed.tsx's eight seam lines call. While the thread
 * does not hold the assistant role now, or this device's switch is off, `useLook` gives the off
 * look: no bubble style, no face, the `send_to_user` row stays upstream's.
 */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { View } from "react-native";

import { FACE_GAP, FACE_SIZE, type Look, OFF_LOOK, ON_LOOK } from "./assistantLook.logic";
import { useAssistantChatView } from "./assistantLookDeviceStore";
import { isAssistantThreadAtom } from "./threadRolesAtom";

export { type Look, rowProps, sentAsReply } from "./assistantLook.logic";

export function useLook(environmentId: EnvironmentId, threadId: ThreadId): Look {
  const [enabled] = useAssistantChatView();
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

/**
 * The bubble's backdrop (upstream's message-bubble shape and color, the corner by the face less
 * round, as on the web) and the assistant's face: a circle with two eyes, no animation. As the
 * row's first child it draws under the reply's text.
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
      <View
        pointerEvents="none"
        accessible={false}
        className="flex-row items-center justify-center bg-primary"
        style={FACE}
      >
        <View className="bg-primary-foreground" style={EYE} />
        <View className="bg-primary-foreground" style={EYE} />
      </View>
    </>
  );
}
