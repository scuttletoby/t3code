/**
 * Fork: a model a provider moved a thread to by itself is saved only when the model policy allows it
 * (`modelSwitchRefusal`). Every adapter's `thread_model_selection.updated` passes the ingestor, so
 * one check there covers them all. A refused switch keeps the thread's model and its options, and
 * the thread shows an error row: the turn already ran, so this cannot fail it.
 */
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type {
  OrchestrationV2DomainEvent,
  OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import { makeProviderFailure } from "@t3tools/provider-core/server/failure";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import type { ProviderEventIngestInput } from "../orchestration-v2/ProviderEventIngestor.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import { modelSwitchRefusal } from "./modelPolicyPick.ts";

export const make = Effect.fnUntraced(function* <E>(
  makeDomainEvent: (
    input: ProviderEventIngestInput,
    row: {
      readonly type: "turn-item.updated";
      readonly occurredAt: DateTime.Utc;
      readonly payload: OrchestrationV2TurnItem;
    },
  ) => Effect.Effect<OrchestrationV2DomainEvent, E>,
) {
  const settings = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  const instances = yield* ProviderInstanceRegistry.ProviderInstanceRegistry;
  const ids = yield* IdAllocator.IdAllocatorV2;

  /** The error row to write in place of the switch, or `undefined` to follow it. */
  return Effect.fn("ProviderModelSwitch.refused")(function* (
    input: ProviderEventIngestInput,
    current: ModelSelection,
    change: { readonly from: string; readonly to: string } | undefined,
  ) {
    if (change === undefined || change.from !== current.model || change.to === change.from) return;
    const provider = Effect.flatMap(
      instances.getInstance(current.instanceId),
      (instance) => instance?.snapshot.getSnapshot ?? Effect.undefined,
    );
    const refusal = yield* modelSwitchRefusal(settings, input.event.driver, provider, {
      ...current,
      model: change.to,
    });
    if (refusal === undefined) return;
    const now = yield* DateTime.now;
    const nativeItemId = `model-switch-refused:${input.runId ?? input.threadId}:${change.to}`;
    const event = yield* makeDomainEvent(input, {
      type: "turn-item.updated",
      occurredAt: now,
      payload: {
        // The same switch in the same run is one row, also when its event is read again.
        id: ids.derive.turnItemFromProviderItem({ driver: input.event.driver, nativeItemId }),
        threadId: input.threadId,
        runId: input.runId ?? null,
        nodeId: null,
        providerThreadId: null,
        providerTurnId: null,
        nativeItemRef: null,
        parentItemId: null,
        // EventSink allocates the real position, after the run's existing items.
        ordinal: 0,
        status: "failed",
        title: "Model change refused",
        startedAt: now,
        completedAt: now,
        updatedAt: now,
        type: "error",
        failure: makeProviderFailure({
          class: "provider_error",
          code: "model_switch_refused",
          retryable: false,
          message:
            `Refused: the provider ran ${change.to} instead of ${change.from}. ` +
            `The thread keeps ${change.from}. ${refusal}`,
        }),
      } satisfies OrchestrationV2TurnItem,
    });
    return [event];
  });
});
