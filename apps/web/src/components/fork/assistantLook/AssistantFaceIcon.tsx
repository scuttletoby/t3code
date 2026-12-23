/**
 * Fork (assistant): the assistant's one face, wherever it shows: the corner button, the
 * thread's badge and its replies. White with two pill eyes in light and dark; flat eyes and a moving
 * arc while it works, a ring when it has something to say.
 */
import "./assistantFace.css";

import type { AssistantFaceMood } from "@t3tools/client-runtime/state/thread-roles";

import { cn } from "~/lib/utils";

export function AssistantFaceIcon(props: {
  readonly mood?: AssistantFaceMood;
  readonly className?: string;
  readonly testId?: string;
}) {
  const mood = props.mood ?? "quiet";
  return (
    <svg
      viewBox="0 0 48 48"
      aria-hidden="true"
      focusable="false"
      data-fork-assistant-face={mood}
      data-testid={props.testId}
      className={cn("block overflow-visible", props.className ?? "size-4 shrink-0")}
    >
      <circle cx="24" cy="24" r="23.5" data-face="skin" vectorEffect="non-scaling-stroke" />
      {mood === "quiet" ? null : (
        <circle
          data-fork-assistant-ring=""
          cx="24"
          cy="24"
          r="26"
          fill="none"
          strokeWidth="2.4"
          strokeLinecap="round"
          stroke={mood === "question" ? "var(--warning)" : "var(--primary)"}
          strokeDasharray={mood === "working" ? "46 118" : undefined}
        />
      )}
      {mood === "working" ? (
        <path data-face="eye" d="M15 24h5M28 24h5" strokeWidth="3.4" strokeLinecap="round" />
      ) : (
        <>
          <rect data-face="eye" x="15.2" y="17.4" width="5" height="13" rx="2.5" />
          <rect data-face="eye" x="27.8" y="17.4" width="5" height="13" rx="2.5" />
        </>
      )}
    </svg>
  );
}
