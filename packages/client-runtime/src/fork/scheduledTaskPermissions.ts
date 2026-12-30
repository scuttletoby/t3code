import type { ProjectId } from "@t3tools/contracts/baseSchemas";
import {
  clampManagedRuntimeMode,
  type ManagedPolicySummary,
} from "@t3tools/contracts/managedPolicy";
import { RuntimeMode } from "@t3tools/contracts/providerPolicy";
import type { ServerSettings } from "@t3tools/contracts/settings";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import { msg } from "gt-i18n";

type Source = {
  readonly settings: ServerSettings;
  readonly managedPolicy?: ManagedPolicySummary | undefined;
} | null;

export const SUPERVISED_TASK_HINT = msg("A supervised task may pause until you answer a question.");

/** New tasks follow the destination until a permission is picked, including when using a template. */
export function scheduledTaskRuntimeMode(
  source: Source,
  projectId: ProjectId | null,
  choice: RuntimeMode | null,
): RuntimeMode {
  const settings = source?.settings;
  const mode =
    choice ??
    (settings?.projectSettingsOverrides
      ? resolveProjectSettings(settings, projectId).settings.defaultRuntimeMode
      : settings?.defaultRuntimeMode);
  if (!mode || !RuntimeMode.literals.includes(mode)) return "approval-required";
  return clampManagedRuntimeMode(source?.managedPolicy, mode) ?? "approval-required";
}

/** The original editors already clamp saved tasks and explicit picks on save. */
export function taskDefault(source: Source, projectId: ProjectId | null, follows: boolean) {
  return follows ? { runtimeMode: scheduledTaskRuntimeMode(source, projectId, null) } : {};
}

export function defaultDraft<T extends { readonly projectId: ProjectId | null }>(
  source: Source,
  draft: T | undefined,
  follows: boolean,
) {
  return follows && draft ? { ...draft, ...taskDefault(source, draft.projectId, true) } : null;
}
