/**
 * Fork (assistant): the assistant's face, drawn in the app (no image file): a white ball
 * with two black oval eyes and soft shading. Still, so it costs nothing to paint.
 */
import { useId } from "react";

export function AssistantFace(props: { readonly className?: string }) {
  const id = useId();
  const shade = `${id}-shade`;
  return (
    <svg
      viewBox="0 0 24 24"
      aria-hidden="true"
      data-testid="fork-assistant-face"
      className={props.className ?? "size-4 shrink-0"}
    >
      <defs>
        <radialGradient id={shade} cx="38%" cy="32%" r="70%">
          <stop offset="0%" style={{ stopColor: "var(--color-white)" }} />
          <stop offset="70%" style={{ stopColor: "var(--color-zinc-100)" }} />
          <stop offset="100%" style={{ stopColor: "var(--color-zinc-300)" }} />
        </radialGradient>
      </defs>
      <circle
        cx="12"
        cy="12"
        r="11"
        fill={`url(#${shade})`}
        strokeWidth="0.6"
        style={{ stroke: "var(--color-zinc-400)" }}
      />
      <ellipse cx="9" cy="11" rx="1.5" ry="2.3" style={{ fill: "var(--color-zinc-950)" }} />
      <ellipse cx="15" cy="11" rx="1.5" ry="2.3" style={{ fill: "var(--color-zinc-950)" }} />
    </svg>
  );
}
