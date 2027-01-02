/**
 * Fork (issue 3116): above the composer, the message that waits for its account's usage: which account,
 * until when, and *Switch account*, *Send anyway*, *Cancel*. As in apps/mobile.
 */
import { useAtomValue } from "@effect/atom-react";
import { errorDisplayMessage } from "@t3tools/client-runtime/errors";
import {
  usageHoldAccounts,
  usageHoldLabels,
  usageHoldNote,
  type UsageHoldNote,
  usageHoldSwitch,
  usageHoldText,
} from "@t3tools/client-runtime/fork/usage-hold";
import {
  type AtomCommandResult,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  AuthOrchestrationOperateScope,
  type ProviderInstanceId,
  type ScopedThreadRef,
} from "@t3tools/contracts";
import { Text, View } from "nitro-ui-renderer";
import { useState } from "react";

import { useMessages } from "../../i18n/messages.ts";
import { appAtomRegistry } from "../../state/registry.ts";
import { serverEnvironment, useEnvironmentScope } from "../../state/server.ts";
import { removeQueuedRun, sendQueuedRunNow } from "../../state/threadRun.ts";
import {
  environmentThreadDetails,
  selectThreadModel,
  threadEnvironment,
} from "../../state/threads.ts";
import { MenuOverlay } from "../../ui/MenuButton.tsx";
import { Pressable } from "../../ui/Pressable.tsx";
import { useTheme } from "../../ui/theme.ts";

export function ForkUsageHoldNote({ threadRef }: { readonly threadRef: ScopedThreadRef }) {
  const workflow = useAtomValue(environmentThreadDetails.queueWorkflowAtom(threadRef));
  const note = usageHoldNote(workflow?.queuedRuns ?? []);
  return workflow == null || note === null || workflow.handoffWait ? null : (
    <Note
      threadRef={threadRef}
      note={note}
      canSend={workflow.canSendNow || (workflow.activeRun !== null && workflow.canPromoteToSteer)}
    />
  );
}

function Note({
  threadRef,
  note,
  canSend,
}: {
  readonly threadRef: ScopedThreadRef;
  readonly note: UsageHoldNote;
  readonly canSend: boolean;
}) {
  const theme = useTheme();
  const m = useMessages();
  const labels = usageHoldLabels(m);
  const providers = useAtomValue(serverEnvironment.providersValueAtom(threadRef.environmentId));
  const canOperate = useEnvironmentScope(threadRef.environmentId, AuthOrchestrationOperateScope);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const accounts = usageHoldAccounts(note, providers);
  const runId = note.first.run.id;

  const act = async (run: () => Promise<AtomCommandResult<unknown, unknown> | null>) => {
    setBusy(true);
    setError(null);
    const result = await run();
    setBusy(false);
    if (result?._tag === "Failure")
      setError(errorDisplayMessage(squashAtomCommandFailure(result), m) ?? labels.failed);
  };
  const switchTo = (instanceId: ProviderInstanceId) =>
    act(async () => {
      const edits = usageHoldSwitch(note, instanceId);
      // The composer goes along, so what is typed next goes to the same account.
      if (edits[0]) selectThreadModel(threadRef, edits[0].modelSelection);
      for (const input of edits) {
        const result = await runAtomCommand(appAtomRegistry, threadEnvironment.editQueuedRun, {
          environmentId: threadRef.environmentId,
          input: { threadId: threadRef.threadId, ...input },
        });
        if (result._tag === "Failure") return result;
      }
      return null;
    });
  const time = new Date(note.hold.resetsAt).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
  const action = (label: string, disabled: boolean, onPress: () => void) => (
    <Pressable
      disabled={disabled}
      layout={{ minHeight: 44, justifyContent: "center" }}
      onPress={onPress}
    >
      <Text fontSize={14} fontWeight="medium" color={disabled ? theme.muted : theme.primary}>
        {label}
      </Text>
    </Pressable>
  );

  return (
    <View
      layout={{ marginLeft: 12, marginRight: 12, marginBottom: 8, padding: 12, gap: 4 }}
      style={{ background: theme.screen, cornerRadius: 12 }}
    >
      <Text fontSize={14} color={theme.foreground}>
        {usageHoldText(note, time, m)}
      </Text>
      <Text fontSize={14} color={theme.muted} numberOfLines={1}>
        {note.first.text}
      </Text>
      {canOperate ? (
        <View layout={{ flexDirection: "row", flexWrap: "wrap", columnGap: 16 }}>
          {accounts.length > 0 ? (
            <View>
              {/* The menu over it takes the tap. */}
              {action(labels.switchAccount, busy, () => {})}
              {busy ? null : (
                <MenuOverlay
                  accessibilityTitle={labels.switchAccount}
                  items={accounts.map(({ instanceId, name }) => ({
                    id: instanceId,
                    title: name,
                    systemImage: "",
                    group: "",
                    on: false,
                  }))}
                  onSelect={(id) => void switchTo(id as ProviderInstanceId)}
                />
              )}
            </View>
          ) : null}
          {action(
            labels.sendAnyway,
            busy || !canSend,
            () => void act(() => sendQueuedRunNow(threadRef, runId)),
          )}
          {action(labels.cancel, busy, () => void act(() => removeQueuedRun(threadRef, runId)))}
        </View>
      ) : null}
      {error === null ? null : (
        <Text fontSize={14} color={theme.danger}>
          {error}
        </Text>
      )}
    </View>
  );
}
