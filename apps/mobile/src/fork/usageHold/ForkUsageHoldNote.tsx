/**
 * Fork (issue 3116): above the composer, the message that waits for its account's usage: which account,
 * until when, and *Switch account*, *Send anyway*, *Cancel*.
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
  isAtomCommandInterrupted,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import type { ThreadQueueWorkflowState } from "@t3tools/client-runtime/state/thread-workflows";
import {
  AuthOrchestrationOperateScope,
  type ProviderInstanceId,
  type ScopedThreadRef,
  type ServerConfig,
} from "@t3tools/contracts";
import { useMessages } from "gt-react-native";
import { useState } from "react";
import { Pressable, View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { Menu } from "../../components/ui/Menu";
import { useEnvironmentScope } from "../../state/session";
import { selectThreadModel } from "../../state/thread-model-selection";
import { environmentThreadDetails, threadEnvironment } from "../../state/threads";
import { useAtomCommand } from "../../state/use-atom-command";

export function ForkUsageHoldNote({
  screen,
}: {
  readonly screen: {
    readonly selectedThreadDetailRef: ScopedThreadRef | null;
    readonly serverConfig: Pick<ServerConfig, "providers"> | null;
  };
}) {
  const threadRef = screen.selectedThreadDetailRef;
  return threadRef === null ? null : (
    <ThreadNote threadRef={threadRef} providers={screen.serverConfig?.providers} />
  );
}

function ThreadNote(props: {
  readonly threadRef: ScopedThreadRef;
  readonly providers: ServerConfig["providers"] | undefined;
}) {
  const workflow = useAtomValue(environmentThreadDetails.queueWorkflowAtom(props.threadRef));
  const note = usageHoldNote(workflow?.queuedRuns ?? []);
  return workflow == null || note === null || workflow.handoffWait ? null : (
    <Note {...props} workflow={workflow} note={note} />
  );
}

function Note({
  threadRef,
  providers,
  workflow,
  note,
}: {
  readonly threadRef: ScopedThreadRef;
  readonly providers: ServerConfig["providers"] | undefined;
  readonly workflow: ThreadQueueWorkflowState;
  readonly note: UsageHoldNote;
}) {
  const m = useMessages();
  const labels = usageHoldLabels(m);
  const canOperate = useEnvironmentScope(threadRef.environmentId, AuthOrchestrationOperateScope);
  const silent = { reportFailure: false };
  const edit = useAtomCommand(threadEnvironment.editQueuedRun, silent);
  const start = useAtomCommand(threadEnvironment.resumeThreadQueue, silent);
  const promote = useAtomCommand(threadEnvironment.promoteQueuedRun, silent);
  const cancel = useAtomCommand(threadEnvironment.cancelQueuedRun, silent);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const accounts = usageHoldAccounts(note, providers);
  const { environmentId, threadId } = threadRef;
  const runId = note.first.run.id;
  const { activeRun } = workflow;
  const canSend = workflow.canSendNow || (activeRun !== null && workflow.canPromoteToSteer);

  const act = async (
    run: () => Promise<Awaited<ReturnType<typeof edit | typeof start>> | undefined>,
  ) => {
    setBusy(true);
    setError(null);
    const result = await run();
    setBusy(false);
    if (result?._tag === "Failure" && !isAtomCommandInterrupted(result))
      setError(errorDisplayMessage(squashAtomCommandFailure(result), m) ?? labels.failed);
  };
  const switchTo = (instanceId: ProviderInstanceId) =>
    act(async () => {
      const edits = usageHoldSwitch(note, instanceId);
      // The composer goes along, so what is typed next goes to the same account.
      if (edits[0]) selectThreadModel(threadRef, edits[0].modelSelection, m);
      for (const input of edits) {
        const result = await edit({ environmentId, input: { threadId, ...input } });
        if (result._tag === "Failure") return result;
      }
      return undefined;
    });
  const send = () =>
    act(() =>
      workflow.canSendNow || activeRun === null
        ? start({ environmentId, input: { threadId, runId } })
        : promote({
            environmentId,
            input: { threadId, queuedRunId: runId, targetRunId: activeRun.id },
          }),
    );
  const time = new Date(note.hold.resetsAt).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });

  return (
    <View
      accessibilityRole="alert"
      className="mx-3 mb-2 gap-1 rounded-xl border border-warning-foreground/25 bg-screen p-3"
    >
      <Text className="text-sm text-warning-foreground">{usageHoldText(note, time, m)}</Text>
      <Text numberOfLines={1} className="text-sm text-foreground-muted">
        {note.first.text}
      </Text>
      {canOperate ? (
        // As in the usage limit card: the margins cancel the 44pt touch height.
        <View className="-mb-3 -mt-2 flex-row flex-wrap gap-x-4">
          {accounts.length > 0 && !busy ? (
            <Menu
              accessibilityLabel={labels.switchAccount}
              title={labels.switchAccount}
              actions={accounts.map(({ instanceId, name }) => ({ id: instanceId, title: name }))}
              onPressAction={({ nativeEvent }) =>
                void switchTo(nativeEvent.event as ProviderInstanceId)
              }
            >
              <Action label={labels.switchAccount} disabled={false} />
            </Menu>
          ) : null}
          <Action label={labels.sendAnyway} disabled={busy || !canSend} onPress={send} />
          <Action
            label={labels.cancel}
            disabled={busy}
            onPress={() => act(() => cancel({ environmentId, input: { threadId, runId } }))}
          />
        </View>
      ) : null}
      {error === null ? null : (
        <Text accessibilityRole="alert" className="text-sm text-danger-foreground">
          {error}
        </Text>
      )}
    </View>
  );
}

function Action(props: {
  readonly label: string;
  readonly disabled: boolean;
  readonly onPress?: () => Promise<void>;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: props.disabled }}
      disabled={props.disabled}
      hitSlop={{ left: 8, right: 8 }}
      onPress={() => void props.onPress?.()}
      className="min-h-11 justify-center active:opacity-70"
    >
      <Text
        className={
          props.disabled
            ? "text-sm font-t3-medium text-foreground-muted"
            : "text-sm font-t3-medium text-primary"
        }
      >
        {props.label}
      </Text>
    </Pressable>
  );
}
