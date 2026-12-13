/**
 * Fork (assistant look, quick replies): buttons for a finished assistant reply's closing `replies`
 * fence, until the owner writes after it; off while a turn runs or waits on an approval or a
 * question; nothing outside the assistant look. The look's CSS hides the fence (assistantLook.css).
 */
import { useAtomValue } from "@effect/atom-react";
import { parseScopedThreadKey } from "@t3tools/client-runtime/environment";
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import { Atom } from "effect/reactivity";
import { use } from "react";

import { useComposerHandleContext } from "../../../composerHandleContext";
import { environmentThreadShells } from "../../../state/threads";
import type { ChatMessage } from "../../../types";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import { Button } from "../../ui/button";
import { parseQuickReplies, pressQuickReply } from "./quickReplies";
import { useForkAssistantLook } from "./useForkAssistantLook";

/** Whether a press could not be a plain next message now: a turn runs, or one waits on the owner. */
const threadBusyAtom = Atom.family((threadKey: string) =>
  Atom.make((get) => {
    const ref = parseScopedThreadKey(threadKey);
    if (ref === null) return true;
    const thread = get(environmentThreadShells.threadShellAtom(ref));
    if (thread === null) return true;
    return (
      threadRuntimeIsActive(thread.runtime) ||
      thread.hasPendingApprovals ||
      thread.hasPendingUserInput
    );
  }),
);

/** When the owner last wrote in the thread (ISO), or null. */
const latestUserMessageAtAtom = Atom.family((threadKey: string) =>
  Atom.make((get) => {
    const ref = parseScopedThreadKey(threadKey);
    if (ref === null) return null;
    return get(environmentThreadShells.threadShellAtom(ref))?.latestUserMessageAt ?? null;
  }),
);

export function ForkQuickReplies({ message }: { readonly message: ChatMessage }) {
  if (message.role !== "assistant" || message.streaming) return null;
  const replies = parseQuickReplies(message.text);
  if (replies === null) return null;
  return <QuickReplyButtons createdAt={message.createdAt} replies={replies} />;
}

function QuickReplyButtons(props: {
  readonly createdAt: string;
  readonly replies: ReadonlyArray<string>;
}) {
  const threadKey = use(TimelineRowCtx).routeThreadKey;
  const composerRef = useComposerHandleContext();
  const look = useForkAssistantLook(threadKey);
  const busy = useAtomValue(threadBusyAtom(threadKey));
  const latestUserMessageAt = useAtomValue(latestUserMessageAtAtom(threadKey));
  if (look !== "assistant") return null;
  if (latestUserMessageAt !== null && latestUserMessageAt > props.createdAt) return null;
  return (
    <ul data-fork-quick-replies="" className="mt-1.5 flex flex-wrap gap-1.5">
      {props.replies.map((reply) => (
        // parseQuickReplies offers each reply once, so it is its own key.
        <li key={reply}>
          <Button
            type="button"
            variant="outline"
            size="compact"
            className="h-auto min-h-7 whitespace-normal text-start"
            disabled={busy}
            onClick={() => pressQuickReply(threadKey, composerRef?.current, reply)}
          >
            {reply}
          </Button>
        </li>
      ))}
    </ul>
  );
}
