/**
 * Fork: the account order for `t3_thread_launch`. An agent's launch here that names no model, on a
 * spent account, starts on the first account in the order with room that runs the same model,
 * options and started runtime mode (`usage/accountOrder.ts`). Rules: docs/fork/README.md.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { RuntimeMode } from "@t3tools/contracts/providerPolicy";
import type { ServerProvider } from "@t3tools/contracts/server";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import * as AccountOrder from "../usage/accountOrder.ts";
import * as UsagePacer from "../usage/UsagePacer.ts";
import type { TargetOn } from "../usage/UsagePacingGate.ts";

/** What the launch handler hands the fork once the launch's project and runtime mode are final. */
export interface ForkLaunch {
  readonly projectId: ProjectId;
  /** The mode the thread starts at (`startedRuntimeMode`), not the one asked for. */
  readonly runtimeMode: RuntimeMode;
  readonly attachments: ReadonlyArray<unknown>;
}

const listedModel = (provider: ServerProvider, model: string) =>
  provider.models.find((candidate) => candidate.slug === model) ??
  provider.models.find((candidate) =>
    candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()),
  );

/** The descriptor of each option the selection names, on one instance's listing of its model. */
const namedDescriptors = (provider: ServerProvider, selection: ModelSelection) => {
  const descriptors = listedModel(provider, selection.model)?.capabilities?.optionDescriptors;
  return (selection.options ?? []).map((option) =>
    JSON.stringify(descriptors?.find((descriptor) => descriptor.id === option.id) ?? null),
  );
};

/**
 * The launch on `candidate`, or why not. The options are the caller's, which its own account
 * takes: a candidate takes them unchanged when it describes each one the same way.
 */
const launchOn = (
  selection: ModelSelection,
  launch: ForkLaunch,
  providers: ReadonlyArray<ServerProvider>,
  threads: ThreadManagementService.ThreadManagementService["Service"],
) => {
  const current = providers.find((provider) => provider.instanceId === selection.instanceId);
  const asked = current === undefined ? [] : namedDescriptors(current, selection);
  return (
    candidate: ProviderInstanceId,
  ): Effect.Effect<TargetOn<ModelSelection>, AccountOrder.SettingsUnreadable> =>
    Effect.gen(function* () {
      const enabled = yield* AccountOrder.projectAllows(
        threads.isProviderInstanceEnabledForProject({
          projectId: launch.projectId,
          instanceId: candidate,
        }),
      );
      if (!enabled) return { cannot: "this project turned it off" };
      const provider = providers.find((entry) => entry.instanceId === candidate);
      if (provider === undefined || listedModel(provider, selection.model) === undefined) {
        return { cannot: `it does not list ${selection.model}` };
      }
      const offered = namedDescriptors(provider, selection);
      if (
        offered.some((descriptor, index) => descriptor === "null" || descriptor !== asked[index])
      ) {
        return { cannot: "it does not take the same options" };
      }
      const modes = provider.supportedRuntimeModes;
      if (modes !== undefined && modes.length > 0 && !modes.includes(launch.runtimeMode)) {
        return { cannot: `it cannot run ${launch.runtimeMode}` };
      }
      return { target: { ...selection, instanceId: candidate } };
    });
};

/**
 * The moved selection, or undefined when the launch stays. Under `enforce` the model policy refused
 * a launch naming no model before this; the move keeps driver, model and options, so it is not
 * asked again. A service, a setting or a pace that cannot be read moves nothing: settings that a
 * candidate's project check cannot read stop the move, and the launch stays where it was asked.
 */
export const orderLaunch = Effect.fn("LaunchAccountOrder.orderLaunch")(function* (
  caller: { readonly id: ThreadId } | undefined,
  threadId: ThreadId,
  selection: ModelSelection,
  input: { readonly modelSelection?: unknown },
  launch: ForkLaunch,
): Effect.fn.Return<ModelSelection | undefined> {
  if (caller === undefined || input.modelSelection !== undefined) return undefined;
  const settingsService = yield* Effect.serviceOption(ServerSettingsService.ServerSettingsService);
  const registry = yield* Effect.serviceOption(ProviderRegistry.ProviderRegistry);
  const threads = yield* Effect.serviceOption(ThreadManagementService.ThreadManagementService);
  if (Option.isNone(settingsService) || Option.isNone(registry) || Option.isNone(threads)) {
    return undefined;
  }
  const settings = yield* settingsService.value.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) return undefined;
  const order = AccountOrder.orderThatApplies(settings.value, launch.projectId) ?? [];
  if (order.length === 0) return undefined;
  const pacer = yield* Effect.serviceOption(UsagePacer.UsagePacer);
  const providers = yield* registry.value.getProviders;
  const moved = yield* AccountOrder.moveByOrder({
    order,
    from: selection.instanceId,
    providers,
    paceOf: (id) =>
      Option.match(pacer, {
        onNone: () => Effect.undefined,
        onSome: (usage) => usage.paceOf(id).pipe(Effect.orElseSucceed(() => undefined)),
      }),
    targetOn: launchOn(selection, launch, providers, threads.value),
    work: "this thread",
  }).pipe(Effect.catchTags({ SettingsUnreadable: () => Effect.undefined }));
  if (moved === undefined) return undefined;
  yield* Effect.logInfo("t3_thread_launch: account order").pipe(
    Effect.annotateLogs({ threadId, note: moved.note }),
  );
  return moved.target;
});
