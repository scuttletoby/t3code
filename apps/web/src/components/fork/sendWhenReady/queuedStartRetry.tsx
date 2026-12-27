/** Fork (issue 1499 S5): a queued message the server could not start stays above the composer with Retry. */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { thrownErrorMessage } from "@t3tools/client-runtime/errors";
import {
  isAtomCommandInterrupted,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import type { ThreadStructure } from "@t3tools/client-runtime/state/shell";
import type { RunId } from "@t3tools/contracts/baseSchemas";
import { useMessages } from "gt-react";
import { RotateCcwIcon } from "lucide-react";
import { useState } from "react";

import { newMessageId } from "~/lib/utils";
import { useThreadStructureValue } from "~/state/entities";
import { threadEnvironment } from "~/state/threads";
import { useOrchestrationCommand } from "~/state/use-orchestration-command";
import type { ComposerThreadTarget } from "../../../composerDraftStore";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { queuedStartFailure } from "../../chat/forkQueuedDelivery";
import { Button } from "../../ui/button";
import { stackedThreadToast, toastManager } from "../../ui/toast";

const EXCERPT_LENGTH = 60;

// Held while equal, so a tool's start and finish do not render the screen that shows the banner.
const selectQueuedStartRetry = (structure: ThreadStructure | null) => {
  const failed = structure === null ? null : queuedStartFailure(structure);
  return failed === null || structure === null
    ? null
    : {
        ...failed,
        runtimeMode: structure.thread.runtimeMode,
        interactionMode: structure.thread.interactionMode,
      };
};

/** The banner for the composer thread's queued message that could not start, or `null`. */
export function useForkQueuedStartRetry(
  target: ComposerThreadTarget,
): ComposerBannerStackItem | null {
  const m = useMessages();
  const ref = typeof target === "string" ? null : target;
  const failed = useThreadStructureValue(ref, selectQueuedStartRetry);
  const startTurn = useOrchestrationCommand(threadEnvironment.startTurn, { reportFailure: false });
  const [sentFor, setSentFor] = useState<RunId | null>(null);
  const [dismissedFor, setDismissedFor] = useState<RunId | null>(null);
  if (ref === null || failed === null) return null;
  const { run, message, reason, runtimeMode, interactionMode } = failed;
  if (dismissedFor === run.id) return null;

  // A new message, as a person's send: the failed run stays failed, and the held queue follows it.
  const retry = async () => {
    setSentFor(run.id);
    const result = await startTurn({
      environmentId: ref.environmentId,
      input: {
        threadId: ref.threadId,
        message: {
          messageId: newMessageId(),
          role: "user",
          text: message.text,
          attachments: message.attachments,
          ...(message.context ? { context: message.context } : {}),
        },
        runtimeMode,
        interactionMode,
        dispatchMode: "queue",
      },
    });
    if (result._tag !== "Failure") return;
    setSentFor(null);
    if (isAtomCommandInterrupted(result)) return;
    toastManager.add(
      stackedThreadToast({
        type: "error",
        title: "Retry not sent",
        description:
          thrownErrorMessage(squashAtomCommandFailure(result), m) ?? "The thread refused it.",
      }),
    );
  };

  const text = message.text.trim();
  const excerpt = text.length > EXCERPT_LENGTH ? `${text.slice(0, EXCERPT_LENGTH)}…` : text;
  return {
    id: "fork-queued-start-retry",
    variant: "warning",
    icon: <RotateCcwIcon />,
    title: "A queued message could not start",
    description: `${excerpt === "" ? "It" : `"${excerpt}"`} did not start: ${reason.replace(/\.$/, "")}. Retry sends it again on the thread's model, and the messages queued after it follow.`,
    actions: (
      <>
        <Button
          size="xs"
          variant="ghost"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => setDismissedFor(run.id)}
        >
          Dismiss
        </Button>
        <Button
          size="xs"
          variant="outline"
          disabled={sentFor === run.id}
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => void retry()}
        >
          Retry
        </Button>
      </>
    ),
  };
}
