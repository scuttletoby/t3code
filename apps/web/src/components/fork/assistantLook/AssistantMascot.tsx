/**
 * Fork (assistant mascot): reusable inline-SVG mascot with idle bob/blink/glance, thinking
 * sway/up-left glance, and brief happy reply squish. Motion only transforms inner SVG groups,
 * pauses while the tab is hidden, and stays still under prefers-reduced-motion.
 */
import "./assistantMascot.css";

import { useEffect, useState, useSyncExternalStore } from "react";

import { cn } from "~/lib/utils";

export type AssistantMascotMood = "idle" | "thinking" | "happy" | "still";

const HAPPY_DURATION_MS = 850;

function subscribeVisibility(onStoreChange: () => void): () => void {
  if (typeof document === "undefined") return () => {};
  document.addEventListener("visibilitychange", onStoreChange);
  return () => document.removeEventListener("visibilitychange", onStoreChange);
}

function getDocumentPaused(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function useDocumentPaused(): boolean {
  return useSyncExternalStore(subscribeVisibility, getDocumentPaused, () => false);
}

/**
 * Maps an active/working boolean to mascot mood: `"thinking"` while active, a brief `"happy"`
 * squish right as work finishes, then `idleMood` (`"idle"` by default).
 */
export function useMascotMood(
  active: boolean,
  idleMood: "idle" | "still" = "idle",
): AssistantMascotMood {
  const [prevActive, setPrevActive] = useState(active);
  const [happy, setHappy] = useState(false);

  if (prevActive !== active) {
    setPrevActive(active);
    setHappy(prevActive && !active);
  }

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- holds the window timer that returns the mascot to idle after the brief happy squish
  useEffect(() => {
    if (!happy) return;
    const timer = window.setTimeout(() => setHappy(false), HAPPY_DURATION_MS);
    return () => window.clearTimeout(timer);
  }, [happy]);

  if (active) return "thinking";
  if (happy) return "happy";
  return idleMood;
}

export function AssistantMascot(props: {
  readonly mood?: AssistantMascotMood;
  readonly className?: string;
  readonly testId?: string;
}) {
  const mood = props.mood ?? "idle";
  const paused = useDocumentPaused();
  return (
    <span
      aria-hidden="true"
      data-fork-mascot=""
      data-mood={mood}
      data-paused={paused ? "true" : undefined}
      data-testid={props.testId}
      className={cn(props.className ?? "size-7 shrink-0")}
    >
      <svg
        viewBox="0 0 48 48"
        width="48"
        height="48"
        preserveAspectRatio="xMidYMid meet"
        focusable="false"
      >
        <g data-fork-mascot-part="motion">
          <circle data-fork-mascot-part="body" cx="24" cy="24" r="23.75" />
          <ellipse data-fork-mascot-part="cheek" cx="8.9" cy="31.2" rx="3.5" ry="2.1" />
          <ellipse data-fork-mascot-part="cheek" cx="39.1" cy="31.2" rx="3.5" ry="2.1" />
          <g data-fork-mascot-part="eye-direction">
            <g data-fork-mascot-part="eyes">
              <rect x="13.15" y="16.25" width="6.8" height="15.5" rx="3.4" />
              <rect x="28.05" y="16.25" width="6.8" height="15.5" rx="3.4" />
            </g>
            <g data-fork-mascot-part="happy">
              <path d="M12.65 25.75 Q16.55 18.75 20.45 25.75" />
              <path d="M27.55 25.75 Q31.45 18.75 35.35 25.75" />
            </g>
          </g>
        </g>
      </svg>
    </span>
  );
}
