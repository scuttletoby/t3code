/**
 * Fork (issue 3116): a message that waits for its account's usage, as every client shows it. The
 * server marks its run (`usageHold`); docs/fork/usage-hold.md.
 */
import {
  isProviderAvailable,
  type ModelSelection,
  type OrchestrationV2Run,
  type ProviderInstanceId,
  type RunId,
  type ServerProvider,
} from "@t3tools/contracts";
import { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
import * as DateTime from "effect/DateTime";
import { msg, type mSource } from "gt-i18n";

import type { QueuedThreadRun } from "../state/threadWorkflows.ts";

type Resolve = typeof mSource;
type Entry = Pick<QueuedThreadRun, "run" | "text" | "message" | "context">;

/** The queue's waiting messages behind one note; a paused queue has its own words. */
export interface UsageHoldNote<Queued extends Entry = QueuedThreadRun> {
  readonly hold: NonNullable<OrchestrationV2Run["usageHold"]>;
  /** The next one to go, which *Send anyway* and *Cancel* are about. */
  readonly first: Queued;
  /** Every message that waits for the same account, in order: *Switch account* moves them all. */
  readonly waiting: ReadonlyArray<Queued>;
}

export const waitsForUsage = ({ run }: Pick<Entry, "run">) =>
  run.status === "queued" && run.queueHeld !== true && run.usageHold !== undefined;

export function usageHoldNote<Queued extends Entry>(
  queued: ReadonlyArray<Queued>,
): UsageHoldNote<Queued> | null {
  const first = queued.find(waitsForUsage);
  const hold = first?.run.usageHold;
  if (first === undefined || hold === undefined) return null;
  return {
    hold,
    first,
    waiting: queued.filter(
      (entry) => waitsForUsage(entry) && entry.run.usageHold?.instanceId === hold.instanceId,
    ),
  };
}

/** `time` is the reset as the app writes times. */
export const usageHoldText = (
  { hold, waiting }: Pick<UsageHoldNote<Entry>, "hold" | "waiting">,
  time: string,
  resolve: Resolve,
) =>
  waiting.length > 1
    ? resolve(
        msg`${{ count: waiting.length }} messages not sent yet. ${{ account: hold.name }} is out of usage until ${{ time }}. They will be sent then.`,
      )
    : resolve(
        msg`Not sent yet. ${{ account: hold.name }} is out of usage until ${{ time }}. It will be sent then.`,
      );

export const usageHoldLabels = (resolve: Resolve) => ({
  switchAccount: resolve(msg("Switch account")),
  sendAnyway: resolve(msg("Send anyway")),
  cancel: resolve(msg("Cancel")),
  /** On the rows below the one that carries the note. */
  waits: resolve(msg("Waits for the same account")),
  failed: resolve(msg("Could not switch the account")),
});

/** The accounts of the same provider that list the model and are not known to be out of usage. */
export function usageHoldAccounts(
  note: UsageHoldNote<Entry> | null,
  providers: ReadonlyArray<ServerProvider> | null | undefined,
  nowMs = DateTime.toEpochMillis(DateTime.nowUnsafe()),
): ReadonlyArray<{ readonly instanceId: ProviderInstanceId; readonly name: string }> {
  if (note === null || note.first.context?.guest !== undefined) return [];
  const { instanceId, model } = note.hold;
  const driver = providers?.find((provider) => provider.instanceId === instanceId)?.driver;
  return (providers ?? [])
    .filter(
      (provider) =>
        provider.instanceId !== instanceId &&
        provider.driver === driver &&
        provider.enabled &&
        provider.installed &&
        isProviderAvailable(provider) &&
        provider.auth.status !== "unauthenticated" &&
        provider.models.some(
          ({ slug, aliases }) => slug === model || aliases?.includes(model) === true,
        ) &&
        exhaustedUsageWindow(provider, nowMs, model) === undefined,
    )
    .map((provider) => ({
      instanceId: provider.instanceId,
      name: provider.displayName ?? provider.instanceId,
    }));
}

/**
 * The edits that move the waiting messages, words and files unchanged, to another account. A guest's
 * message is not the owner's to edit, so it stays where it is.
 */
export const usageHoldSwitch = (
  note: UsageHoldNote<Entry>,
  instanceId: ProviderInstanceId,
): ReadonlyArray<{
  readonly runId: RunId;
  readonly text: string;
  readonly modelSelection: ModelSelection;
}> =>
  note.waiting
    .filter(({ context }) => context?.guest === undefined)
    .map(({ run, text, message }) => ({
      runId: run.id,
      text: message?.text ?? text,
      modelSelection: { ...run.modelSelection, instanceId },
    }));
