/**
 * Fork (issue 3116): the note under the first queued message that waits for its account's usage: which
 * account, until when, and *Switch account*, *Send anyway*, *Cancel*. QueuedRunsControl shows it.
 */
import { errorDisplayMessage } from "@t3tools/client-runtime/errors";
import {
  usageHoldAccounts,
  usageHoldLabels,
  type UsageHoldNote,
  usageHoldSwitch,
  usageHoldText,
} from "@t3tools/client-runtime/fork/usage-hold";
import {
  isAtomCommandInterrupted,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import type { ProviderInstanceId, ScopedThreadRef } from "@t3tools/contracts";
import type { TimestampFormat } from "@t3tools/contracts/settings";
import { HourglassIcon } from "lucide-react";
import { useMessages } from "gt-react";
import { useState } from "react";

import { useComposerDraftStore } from "../../../composerDraftStore";
import { useEnvironmentProviders } from "../../../state/environments";
import { threadEnvironment } from "../../../state/threads";
import { useAtomCommand } from "../../../state/use-atom-command";
import { formatUpcomingTimestamp } from "../../../timestampFormat";
import { Button } from "../../ui/button";
import { Menu, MenuItem, MenuPopup, MenuTrigger } from "../../ui/menu";
import { toastManager } from "../../ui/toast";

export function ForkUsageHoldNote(props: {
  readonly note: UsageHoldNote;
  readonly threadRef: ScopedThreadRef;
  readonly timestampFormat: TimestampFormat;
  /** False for a person who only watches the thread. */
  readonly canAct: boolean;
  readonly canSend: boolean;
  readonly busy: boolean;
  readonly onSend: () => void;
  readonly onCancel: () => void;
}) {
  const { note, threadRef } = props;
  const messages = useMessages();
  const labels = usageHoldLabels(messages);
  const providers = useEnvironmentProviders().get(threadRef.environmentId);
  const edit = useAtomCommand(threadEnvironment.editQueuedRun, { reportFailure: false });
  const [switching, setSwitching] = useState(false);
  const busy = props.busy || switching;
  const accounts = usageHoldAccounts(note, providers);

  const switchTo = async (instanceId: ProviderInstanceId) => {
    setSwitching(true);
    const edits = usageHoldSwitch(note, instanceId);
    // The composer goes along, so what is typed next goes to the same account.
    useComposerDraftStore
      .getState()
      .setModelSelection(threadRef, edits[0]?.modelSelection, { explicit: true });
    for (const input of edits) {
      const result = await edit({
        environmentId: threadRef.environmentId,
        input: { threadId: threadRef.threadId, ...input },
      });
      if (result._tag === "Success") continue;
      if (!isAtomCommandInterrupted(result)) {
        toastManager.add({
          type: "error",
          title: labels.failed,
          description: errorDisplayMessage(squashAtomCommandFailure(result), messages) ?? undefined,
        });
      }
      break;
    }
    setSwitching(false);
  };

  return (
    <div
      role="status"
      data-usage-hold="true"
      className="flex max-w-[80%] flex-col gap-1.5 rounded-xl border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-foreground max-sm:max-w-full"
    >
      <p className="flex items-start gap-2">
        <HourglassIcon aria-hidden className="mt-0.5 size-3.5 shrink-0 text-warning-foreground" />
        {usageHoldText(
          note,
          formatUpcomingTimestamp(
            note.hold.resetsAt,
            props.timestampFormat,
            undefined,
            undefined,
            messages,
          ),
          messages,
        )}
      </p>
      {props.canAct ? (
        <div className="flex flex-wrap items-center gap-1 ps-4">
          {accounts.length > 0 ? (
            <Menu>
              <MenuTrigger render={<Button size="xs" variant="outline" disabled={busy} />}>
                {labels.switchAccount}
              </MenuTrigger>
              <MenuPopup align="start">
                {accounts.map(({ instanceId, name }) => (
                  <MenuItem key={instanceId} onClick={() => void switchTo(instanceId)}>
                    {name}
                  </MenuItem>
                ))}
              </MenuPopup>
            </Menu>
          ) : null}
          <Button
            size="xs"
            variant="ghost"
            disabled={busy || !props.canSend}
            onClick={props.onSend}
          >
            {labels.sendAnyway}
          </Button>
          <Button size="xs" variant="ghost" disabled={busy} onClick={props.onCancel}>
            {labels.cancel}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
