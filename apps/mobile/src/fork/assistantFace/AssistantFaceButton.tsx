/** Fork (assistant): the face you press to open the assistant, with the number of what it has for you. */
import { Pressable, View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { useControlTheme } from "../../components/ui/useControlTheme";
import { AssistantFace } from "./AssistantFace";
import type { ShownAssistant } from "./useAssistantFace";

/** On the assistant's own page there is nothing to open: `onPress` left out, the face only shows its state. */
export function AssistantFaceButton(props: {
  readonly assistant: ShownAssistant;
  readonly size: number;
  readonly onPress?: (() => void) | undefined;
}) {
  const { assistant, onPress, size } = props;
  const { colors } = useControlTheme();
  const question = assistant.mood === "question";
  return (
    <Pressable
      accessible
      accessibilityRole={onPress === undefined ? "image" : "button"}
      accessibilityLabel={assistant.label}
      disabled={onPress === undefined}
      hitSlop={Math.max(0, (48 - size) / 2)}
      {...(onPress === undefined ? {} : { onPress })}
      style={({ pressed }) => ({ width: size, height: size, opacity: pressed ? 0.7 : 1 })}
    >
      <AssistantFace size={size} mood={assistant.mood} />
      {assistant.news > 0 ? (
        <View
          pointerEvents="none"
          className="absolute items-center justify-center rounded-full"
          style={{
            top: -5,
            right: -5,
            minWidth: 20,
            height: 20,
            paddingHorizontal: 5,
            backgroundColor: question
              ? colors["--color-warning-foreground"]
              : colors["--color-primary"],
          }}
        >
          <Text
            allowFontScaling={false}
            className="text-xs font-t3-bold"
            style={{
              color: question ? colors["--color-warning"] : colors["--color-primary-foreground"],
            }}
          >
            {assistant.news > 9 ? "9+" : assistant.news}
          </Text>
        </View>
      ) : null}
    </Pressable>
  );
}
