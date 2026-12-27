/**
 * Fork (assistant): what Settings shows of the assistant's thread. T3 makes and keeps the thread
 * itself while `assistant.enabled` is on (apps/server/src/fork/assistantKeep.ts).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own settings are English only; upstream's translation catalogs hold no fork keys. */
/**
 * The thread `threadRoles.assistant` names, as Settings shows it. The client's thread list holds
 * active threads only, so an archived one reads as not active, like a deleted one.
 */
export type AssistantThreadState =
  | { readonly kind: "none" }
  | { readonly kind: "inactive"; readonly threadId: string }
  | { readonly kind: "ok"; readonly threadId: string; readonly title: string };

/** Readers treat a deleted or archived assistant thread as no assistant (threadRoles docs). */
export function assistantThreadState(
  assistant: string | null,
  activeThreads: ReadonlyArray<{ readonly id: string; readonly title: string }>,
): AssistantThreadState {
  if (assistant === null) return { kind: "none" };
  const thread = activeThreads.find((candidate) => candidate.id === assistant);
  return thread === undefined
    ? { kind: "inactive", threadId: assistant }
    : { kind: "ok", threadId: assistant, title: thread.title };
}

export function assistantThreadText(state: AssistantThreadState): string {
  switch (state.kind) {
    case "none":
      return "The Assistant needs Claude or Codex. Set up and sign in to one of them in Settings → Providers.";
    case "inactive":
      return `The assistant is thread ${state.threadId}, which this app does not show yet: T3 unarchives it, or makes a new one if it is gone.`;
    case "ok":
      return `The assistant is "${state.title}", kept by T3.`;
  }
}
