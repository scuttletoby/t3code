/**
 * Fork (issue 3116): the note under the first queued message that waits for its account's usage: which
 * account, until when, and *Switch account*, *Send anyway*, *Cancel*. As in the phone apps.
 */
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { errorDisplayMessage } from "@t3tools/client-runtime/errors";
import {
  usageHoldAccounts,
  usageHoldLabels,
  type UsageHoldNote,
  usageHoldSwitch,
  usageHoldText,
} from "@t3tools/client-runtime/fork/usage-hold";
import {
  type AtomCommandResult,
  isAtomCommandInterrupted,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import type { EnvironmentId, ProviderInstanceId, RunId } from "@t3tools/contracts";
import { AsyncResult } from "effect/reactivity";
import { HourglassIcon } from "lucide-react";
import { msg, useMessages } from "gt-react";
import { useState } from "react";

import { useComposerDraftStore } from "../../../composerDraftStore";
import { useClientSettings } from "../../../hooks/useSettings";
import { useEnvironmentProviders } from "../../../state/environments";
import { threadEnvironment } from "../../../state/threads";
import { useAtomCommand } from "../../../state/use-atom-command";
import { formatUpcomingTimestamp } from "../../../timestampFormat";
import { Button } from "../../ui/button";
import { Menu, MenuItem, MenuPopup, MenuTrigger } from "../../ui/menu";
import { toastManager } from "../../ui/toast";

export interface ForkUsageHold {
  readonly note: UsageHoldNote | null;
  readonly activeRunId: RunId | null;
  /** False for a person who only watches the thread, and while the message is being edited. */
  readonly canAct: boolean;
  readonly canSend: boolean;
}

export function ForkUsageHoldNote({
  note,
  environmentId,
  activeRunId,
  canAct,
  canSend,
}: ForkUsageHold & {
  readonly note: UsageHoldNote;
  readonly environmentId: EnvironmentId;
}) {
  const messages = useMessages();
  const labels = usageHoldLabels(messages);
  const timestampFormat = useClientSettings((settings) => settings.timestampFormat);
  const providers = useEnvironmentProviders().get(environmentId);
  const silent = { reportFailure: false };
  const edit = useAtomCommand(threadEnvironment.editQueuedRun, silent);
  const start = useAtomCommand(threadEnvironment.resumeThreadQueue, silent);
  const promote = useAtomCommand(threadEnvironment.promoteQueuedRun, silent);
  const cancel = useAtomCommand(threadEnvironment.cancelQueuedRun, silent);
  const [busy, setBusy] = useState(false);
  const accounts = usageHoldAccounts(note, providers);
  const { id: runId, threadId } = note.first.run;

  const act = async (title: string, run: () => Promise<AtomCommandResult<unknown, unknown>>) => {
    setBusy(true);
    const result = await run();
    setBusy(false);
    if (result._tag === "Success" || isAtomCommandInterrupted(result)) return;
    toastManager.add({
      type: "error",
      title,
      description: errorDisplayMessage(squashAtomCommandFailure(result), messages) ?? undefined,
    });
  };
  const switchTo = async (instanceId: ProviderInstanceId) => {
    const edits = usageHoldSwitch(note, instanceId);
    // The composer goes along, so what is typed next goes to the same account.
    useComposerDraftStore
      .getState()
      .setModelSelection(scopeThreadRef(environmentId, threadId), edits[0]?.modelSelection, {
        explicit: true,
      });
    await act(labels.failed, async () => {
      let result: AtomCommandResult<unknown, unknown> = AsyncResult.success(undefined);
      for (const input of edits) {
        result = await edit({ environmentId, input: { threadId, ...input } });
        if (result._tag === "Failure") break;
      }
      return result;
    });
  };
  const send = () =>
    act(messages(msg("Could not send queued message")), () =>
      activeRunId === null
        ? start({ environmentId, input: { threadId, runId } })
        : promote({
            environmentId,
            input: { threadId, queuedRunId: runId, targetRunId: activeRunId },
          }),
    );
  const remove = () =>
    act(messages(msg("An error occurred.")), () =>
      cancel({ environmentId, input: { threadId, runId } }),
    );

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
            timestampFormat,
            undefined,
            undefined,
            messages,
          ),
          messages,
        )}
      </p>
      {canAct ? (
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
          <Button size="xs" variant="ghost" disabled={busy || !canSend} onClick={() => void send()}>
            {labels.sendAnyway}
          </Button>
          <Button size="xs" variant="ghost" disabled={busy} onClick={() => void remove()}>
            {labels.cancel}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
