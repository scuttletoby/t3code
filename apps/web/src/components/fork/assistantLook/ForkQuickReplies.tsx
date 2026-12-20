/**
 * Fork (assistant look): renders the animated mascot avatar beside assistant bubbles and quick
 * reply buttons for a finished assistant reply's closing `replies` fence, until the owner writes
 * after it; off while a turn runs or waits on an approval or a question; nothing outside the
 * assistant look. The look's CSS hides the fence (assistantLook.css).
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
import { AssistantMascot, useMascotMood } from "./AssistantMascot";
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
  if (message.role !== "assistant") return null;
  return <AssistantMessageExtras message={message} />;
}

function AssistantMessageExtras({ message }: { readonly message: ChatMessage }) {
  const threadKey = use(TimelineRowCtx).routeThreadKey;
  const look = useForkAssistantLook(threadKey);
  if (look !== "assistant") return null;
  return <AssistantLookRowContent message={message} threadKey={threadKey} />;
}

function AssistantLookRowContent(props: {
  readonly message: ChatMessage;
  readonly threadKey: string;
}) {
  const { message, threadKey } = props;
  const latestUserMessageAt = useAtomValue(latestUserMessageAtAtom(threadKey));
  const isLatestTurnReply =
    latestUserMessageAt === null || message.createdAt >= latestUserMessageAt;
  const mood = useMascotMood(message.streaming, isLatestTurnReply ? "idle" : "still");
  const replies = message.streaming ? null : parseQuickReplies(message.text);
  const showReplies = replies !== null && isLatestTurnReply;

  return (
    <>
      <span data-fork-assistant-avatar="">
        <AssistantMascot mood={mood} className="size-full" />
      </span>
      {showReplies ? <QuickReplyButtons threadKey={threadKey} replies={replies} /> : null}
    </>
  );
}

function QuickReplyButtons(props: {
  readonly threadKey: string;
  readonly replies: ReadonlyArray<string>;
}) {
  const composerRef = useComposerHandleContext();
  const busy = useAtomValue(threadBusyAtom(props.threadKey));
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
            onClick={() => pressQuickReply(props.threadKey, composerRef?.current, reply)}
          >
            {reply}
          </Button>
        </li>
      ))}
    </ul>
  );
}
