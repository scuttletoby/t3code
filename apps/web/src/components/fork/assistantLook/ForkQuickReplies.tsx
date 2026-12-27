/**
 * Fork (assistant look): the face beside the assistant's bubbles on its own page, the "New" line in
 * the corner panel, and in both the quick reply buttons for a finished reply's closing `replies`
 * fence, until the owner writes after it; off while a turn runs or waits on an approval or a
 * question; nothing outside the assistant look. The look's CSS hides the fence (assistantLook.css).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { parseScopedThreadKey } from "@t3tools/client-runtime/environment";
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import * as Atom from "effect/reactivity/Atom";
import { use } from "react";

import { useComposerHandleContext } from "../../../composerHandleContext";
import { environmentThreadShells } from "../../../state/threads";
import type { ChatMessage } from "../../../types";
import { TimelineRowCtx } from "../../chat/timelineRowContext";
import { Button } from "../../ui/button";
import { AssistantFaceIcon } from "./AssistantFaceIcon";
import { parseQuickReplies, pressQuickReply } from "./quickReplies";
import { AssistantPanelRowsContext, useForkAssistantLook } from "./useForkAssistantLook";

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
  const newFrom = use(AssistantPanelRowsContext)?.newFrom ?? null;
  if (look === undefined) return null;
  return (
    <>
      {look === "panel" ? (
        newFrom === message.id ? (
          <div data-fork-assistant-new="" role="separator" aria-label="New">
            New
          </div>
        ) : null
      ) : (
        <span data-fork-assistant-avatar="">
          <AssistantFaceIcon mood={message.streaming ? "working" : "quiet"} className="size-full" />
        </span>
      )}
      <MessageQuickReplies message={message} threadKey={threadKey} />
    </>
  );
}

function MessageQuickReplies(props: { readonly message: ChatMessage; readonly threadKey: string }) {
  const { message, threadKey } = props;
  const latestUserMessageAt = useAtomValue(latestUserMessageAtAtom(threadKey));
  const isLatestTurnReply =
    latestUserMessageAt === null || message.createdAt >= latestUserMessageAt;
  const replies = message.streaming ? null : parseQuickReplies(message.text);
  return replies !== null && isLatestTurnReply ? (
    <QuickReplyButtons threadKey={threadKey} replies={replies} />
  ) : null;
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
