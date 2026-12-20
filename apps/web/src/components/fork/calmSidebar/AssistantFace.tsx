/**
 * Fork (assistant): the assistant's animated mascot in the sidebar heading.
 */
import { AssistantMascot, type AssistantMascotMood } from "../assistantLook/AssistantMascot";

export function AssistantFace(props: {
  readonly className?: string;
  readonly mood?: AssistantMascotMood;
}) {
  return (
    <AssistantMascot
      mood={props.mood ?? "idle"}
      className={props.className ?? "size-4 shrink-0"}
      testId="fork-assistant-face"
    />
  );
}
