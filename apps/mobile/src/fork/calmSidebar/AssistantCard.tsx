/**
 * Fork (assistant card): the calm view draws the assistant's role row as a card. The
 * row inside is upstream's own, so tap, swipe and the row menu work as on any row; above it sit the
 * assistant's face (as in its texting look), its name and a badge (calmHome.logic.ts, assistantCardBadge).
 * While upstream swipes the row away the frame is not drawn, so no empty card stays behind it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useLayoutEffect, useState, type ReactNode } from "react";
import { View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { registerAssistantCardDismissal, type AssistantCard as Card } from "./calmHome.logic";

const FACE_SIZE = 22;
const EYE_SIZE = 3;
const FACE = {
  width: FACE_SIZE,
  height: FACE_SIZE,
  borderRadius: FACE_SIZE / 2,
  gap: FACE_SIZE * 0.2,
  paddingBottom: FACE_SIZE * 0.12,
} as const;
const EYE = { width: EYE_SIZE, height: EYE_SIZE, borderRadius: EYE_SIZE / 2 } as const;

export function AssistantCard(props: { readonly card: Card; readonly children: ReactNode }) {
  const { badge, threadKey } = props.card;
  const [hidden, setHidden] = useState<{ readonly key: string } | null>(null);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- registers the card in upstream's module-level thread dismissal registry, as ThreadSwipeable does
  useLayoutEffect(
    () =>
      registerAssistantCardDismissal(threadKey, (value) =>
        setHidden(value ? { key: threadKey } : null),
      ),
    [threadKey],
  );
  // A recycled card for another thread draws its frame again. The tree stays the same while hidden,
  // so upstream's swipe row inside is not remounted mid-animation.
  const framed = hidden?.key !== threadKey;
  return (
    <View
      className={
        framed ? "mx-3 mb-2 mt-1 overflow-hidden rounded-2xl border border-border bg-card" : ""
      }
    >
      {framed ? (
        <View
          accessible
          accessibilityRole="header"
          accessibilityLabel={badge === null ? "Assistant" : `Assistant, ${badge}`}
          className="flex-row items-center gap-2 px-4 pt-3"
        >
          <View className="flex-row items-center justify-center bg-primary" style={FACE}>
            <View className="bg-primary-foreground" style={EYE} />
            <View className="bg-primary-foreground" style={EYE} />
          </View>
          <Text className="text-xs font-t3-medium text-foreground-secondary">Assistant</Text>
          <View className="flex-1" />
          {badge === null ? null : (
            <View className="rounded-full bg-primary px-2 py-0.5">
              <Text className="text-xs font-t3-medium text-primary-foreground">{badge}</Text>
            </View>
          )}
        </View>
      ) : null}
      {props.children}
    </View>
  );
}
