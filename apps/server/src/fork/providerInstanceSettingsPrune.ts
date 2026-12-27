/**
 * Fork (issue 2752): removing a provider instance (or adding a built-in id to
 * `removedBuiltInProviderInstances`) also clears stale top-level settings references to that
 * instance id, while keeping any explicit replacement the caller's patch already provides.
 */
import { isManagedSettingPath, type ManagedPolicySummary } from "@t3tools/contracts/managedPolicy";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import {
  type ProviderInstanceId,
  type ProviderInstanceMutation,
} from "@t3tools/contracts/providerInstance";
import {
  DEFAULT_SERVER_SETTINGS,
  type ServerSettings,
  type ServerSettingsError,
  type ServerSettingsPatch,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";

type PrunableProviderSettings = Pick<
  ServerSettings,
  | "usagePacing"
  | "usagePlanLabels"
  | "accountOrder"
  | "agentSlots"
  | "defaultModelSelection"
  | "fallbackModelSelection"
  | "sourceControlWriterModelSelection"
  | "reviewGuideModelSelection"
  | "speechPostProcessingModelSelection"
  | "textGenerationModelSelection"
  | "removedBuiltInProviderInstances"
>;

const isSameModelSelection = (left: ModelSelection, right: ModelSelection): boolean => {
  if (left.instanceId !== right.instanceId || left.model !== right.model) return false;
  const leftOptions = left.options ?? [];
  const rightOptions = right.options ?? [];
  return (
    leftOptions.length === rightOptions.length &&
    leftOptions.every(
      (option, index) =>
        option.id === rightOptions[index]?.id && option.value === rightOptions[index]?.value,
    )
  );
};

function pruneRemovedProviderInstancePatch(
  current: PrunableProviderSettings,
  removedIds: ReadonlyArray<ProviderInstanceId>,
  patch?: ServerSettingsPatch,
  managedPolicy?: Pick<ManagedPolicySummary, "lockedSettings"> | undefined,
): ServerSettingsPatch | undefined {
  if (removedIds.length === 0) return patch;
  const removed = new Set<string>(removedIds);
  const locked = (path: string) => isManagedSettingPath(managedPolicy, path);
  const additions: {
    usagePacing?: Exclude<ServerSettingsPatch["usagePacing"], undefined>;
    usagePlanLabels?: Exclude<ServerSettingsPatch["usagePlanLabels"], undefined>;
    accountOrder?: Exclude<ServerSettingsPatch["accountOrder"], undefined>;
    agentSlots?: Exclude<ServerSettingsPatch["agentSlots"], undefined>;
    defaultModelSelection?: null;
    fallbackModelSelection?: null;
    sourceControlWriterModelSelection?: null;
    reviewGuideModelSelection?: null;
    speechPostProcessingModelSelection?: null;
    textGenerationModelSelection?: Exclude<
      ServerSettingsPatch["textGenerationModelSelection"],
      undefined
    >;
  } = {};

  const callerUsagePacing = patch?.usagePacing;
  if (!locked("usagePacing")) {
    const usagePacingRemovals: Record<ProviderInstanceId, null> = {};
    for (const id of removedIds) {
      if (
        Object.hasOwn(current.usagePacing, id) &&
        !(callerUsagePacing !== undefined && Object.hasOwn(callerUsagePacing, id))
      ) {
        usagePacingRemovals[id] = null;
      }
    }
    if (Object.keys(usagePacingRemovals).length > 0) {
      additions.usagePacing = { ...usagePacingRemovals, ...callerUsagePacing };
    }
  }

  const callerUsagePlanLabels = patch?.usagePlanLabels;
  // `usagePlanLabels` has `emptyClears: true`, so `{}` already clears every entry.
  const callerClearsAllPlanLabels =
    callerUsagePlanLabels !== undefined && Object.keys(callerUsagePlanLabels).length === 0;
  if (!locked("usagePlanLabels") && !callerClearsAllPlanLabels) {
    const usagePlanLabelsRemovals: Record<ProviderInstanceId, null> = {};
    for (const id of removedIds) {
      if (
        Object.hasOwn(current.usagePlanLabels, id) &&
        !(callerUsagePlanLabels !== undefined && Object.hasOwn(callerUsagePlanLabels, id))
      ) {
        usagePlanLabelsRemovals[id] = null;
      }
    }
    if (Object.keys(usagePlanLabelsRemovals).length > 0) {
      additions.usagePlanLabels = { ...usagePlanLabelsRemovals, ...callerUsagePlanLabels };
    }
  }

  if (
    !locked("accountOrder") &&
    patch?.accountOrder === undefined &&
    current.accountOrder.some((id) => removed.has(id))
  ) {
    additions.accountOrder = current.accountOrder.filter((id) => !removed.has(id));
  }

  if (
    !locked("agentSlots.maxPerAccount") &&
    patch?.agentSlots?.maxPerAccount === undefined &&
    removedIds.some((id) => Object.hasOwn(current.agentSlots.maxPerAccount, id))
  ) {
    additions.agentSlots = {
      ...patch?.agentSlots,
      maxPerAccount: Object.fromEntries(
        Object.entries(current.agentSlots.maxPerAccount).filter(([id]) => !removed.has(id)),
      ) as ServerSettings["agentSlots"]["maxPerAccount"],
    };
  }

  if (
    !locked("defaultModelSelection") &&
    patch?.defaultModelSelection === undefined &&
    current.defaultModelSelection !== null &&
    removed.has(current.defaultModelSelection.instanceId)
  ) {
    additions.defaultModelSelection = null;
  }

  if (
    !locked("fallbackModelSelection") &&
    patch?.fallbackModelSelection === undefined &&
    current.fallbackModelSelection !== null &&
    removed.has(current.fallbackModelSelection.instanceId)
  ) {
    additions.fallbackModelSelection = null;
  }

  if (
    !locked("sourceControlWriterModelSelection") &&
    patch?.sourceControlWriterModelSelection === undefined &&
    current.sourceControlWriterModelSelection !== null &&
    removed.has(current.sourceControlWriterModelSelection.instanceId)
  ) {
    additions.sourceControlWriterModelSelection = null;
  }

  if (
    !locked("reviewGuideModelSelection") &&
    patch?.reviewGuideModelSelection === undefined &&
    current.reviewGuideModelSelection !== null &&
    removed.has(current.reviewGuideModelSelection.instanceId)
  ) {
    additions.reviewGuideModelSelection = null;
  }

  if (
    !locked("speechPostProcessingModelSelection") &&
    patch?.speechPostProcessingModelSelection === undefined &&
    current.speechPostProcessingModelSelection !== null &&
    removed.has(current.speechPostProcessingModelSelection.instanceId)
  ) {
    additions.speechPostProcessingModelSelection = null;
  }

  // `textGenerationModelSelection` is non-nullable in `ServerSettingsPatch`; resetting to the
  // compiled default lets sparse persistence omit it from settings.json.
  if (
    !locked("textGenerationModelSelection") &&
    patch?.textGenerationModelSelection === undefined &&
    removed.has(current.textGenerationModelSelection.instanceId) &&
    !isSameModelSelection(
      current.textGenerationModelSelection,
      DEFAULT_SERVER_SETTINGS.textGenerationModelSelection,
    )
  ) {
    additions.textGenerationModelSelection = DEFAULT_SERVER_SETTINGS.textGenerationModelSelection;
  }

  if (Object.keys(additions).length === 0) return patch;
  return { ...patch, ...additions };
}

/**
 * `patch` with stale references to removed provider instance ids cleared. The patch's own entries
 * always win. When reading current settings fails, fails open and returns `patch` unchanged.
 */
export const withRemovedProviderSettingsPruned = Effect.fn(
  "providerInstanceSettingsPrune.withRemovedPruned",
)(function* (
  mutation: ProviderInstanceMutation | undefined,
  patch: ServerSettingsPatch | undefined,
  currentSettings: Effect.Effect<PrunableProviderSettings, ServerSettingsError>,
  managedPolicy?: Pick<ManagedPolicySummary, "lockedSettings"> | undefined,
): Effect.fn.Return<ServerSettingsPatch | undefined> {
  const isRemoveMutation = mutation?.operation === "remove";
  const patchedRemovedBuiltIns = patch?.removedBuiltInProviderInstances;
  if (!isRemoveMutation && patchedRemovedBuiltIns === undefined) return patch;
  const current = yield* currentSettings.pipe(Effect.option);
  if (current._tag === "None") return patch;
  const removedIds: Array<ProviderInstanceId> = [];
  if (isRemoveMutation) removedIds.push(mutation.instanceId);
  if (patchedRemovedBuiltIns !== undefined) {
    const alreadyRemoved = new Set(current.value.removedBuiltInProviderInstances);
    for (const id of patchedRemovedBuiltIns) {
      if (!alreadyRemoved.has(id) && !removedIds.includes(id)) removedIds.push(id);
    }
  }
  return pruneRemovedProviderInstancePatch(current.value, removedIds, patch, managedPolicy);
});
