/**
 * Fork (assistant): the assistant's one face on the phone, as the web draws it (AssistantFaceIcon):
 * white with two pill eyes in light and dark; flat eyes and a moving arc while it works, a ring when
 * it has something to say.
 */
import type { AssistantFaceMood } from "@t3tools/client-runtime/state/thread-roles";
import { useEffect } from "react";
import { View } from "react-native";
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
} from "react-native-reanimated";
import Svg, { Circle, Path, Rect } from "react-native-svg";

import { useControlTheme } from "../../components/ui/useControlTheme";

const EYE = "#18181b";
/** The ring lies outside the face: the drawing is this much wider than the face's own size. */
const RING_ROOM = 56 / 48;

export function AssistantFace(props: { readonly size: number; readonly mood?: AssistantFaceMood }) {
  const { size, mood = "quiet" } = props;
  const { colors } = useControlTheme();
  const drawn = size * RING_ROOM;
  const inset = (size - drawn) / 2;
  const place = { position: "absolute", left: inset, top: inset } as const;
  return (
    <View
      pointerEvents="none"
      accessible={false}
      importantForAccessibility="no-hide-descendants"
      style={{ width: size, height: size }}
    >
      <Svg width={drawn} height={drawn} viewBox="-4 -4 56 56" style={place}>
        <Circle cx={24} cy={24} r={23.5} fill="#fff" stroke="rgb(0,0,0)" strokeOpacity={0.16} />
        {mood === "working" ? (
          <Path d="M15 24h5M28 24h5" stroke={EYE} strokeWidth={3.4} strokeLinecap="round" />
        ) : (
          <>
            <Rect x={15.2} y={17.4} width={5} height={13} rx={2.5} fill={EYE} />
            <Rect x={27.8} y={17.4} width={5} height={13} rx={2.5} fill={EYE} />
          </>
        )}
        {mood === "new" || mood === "question" ? (
          <Circle
            cx={24}
            cy={24}
            r={26}
            fill="none"
            strokeWidth={2.4}
            stroke={
              mood === "question" ? colors["--color-warning-foreground"] : colors["--color-primary"]
            }
          />
        ) : null}
      </Svg>
      {mood === "working" ? (
        <WorkingArc drawn={drawn} place={place} color={colors["--color-primary"]} />
      ) : null}
    </View>
  );
}

function WorkingArc(props: {
  readonly drawn: number;
  readonly place: { readonly position: "absolute"; readonly left: number; readonly top: number };
  readonly color: string;
}) {
  const reducedMotion = useReducedMotion();
  const turn = useSharedValue(0);
  // Twelve steps a turn, as on the web: a phone that only waits redraws little.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- starts and stops a native animation, which runs outside React
  useEffect(() => {
    if (reducedMotion) return;
    turn.set(withRepeat(withTiming(1, { duration: 2_000, easing: Easing.steps(12) }), -1));
    return () => cancelAnimation(turn);
  }, [reducedMotion, turn]);
  const style = useAnimatedStyle(() => ({ transform: [{ rotate: `${turn.get() * 360}deg` }] }));
  return (
    <Animated.View style={[props.place, { width: props.drawn, height: props.drawn }, style]}>
      <Svg width={props.drawn} height={props.drawn} viewBox="-4 -4 56 56">
        <Circle
          cx={24}
          cy={24}
          r={26}
          fill="none"
          stroke={props.color}
          strokeWidth={2.4}
          strokeLinecap="round"
          strokeDasharray="46 118"
        />
      </Svg>
    </Animated.View>
  );
}
