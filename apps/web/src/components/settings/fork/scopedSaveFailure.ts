import { getMessages, type M, msg } from "gt-react";
import { toastManager } from "../../ui/toast";
import type { EnvironmentId } from "@t3tools/contracts";
import type { planScopedSettingsPatch } from "../scopedSettings";
import { readEnvironment } from "../../../state/environments";

/** Fork: where a save failed and where it saved; absent when nothing was sent. */
export interface ScopedSaveFailure {
  readonly failed: readonly string[];
  readonly saved: readonly string[];
}

/**
 * Fork: runs when a scoped save fails: where it failed and saved (absent when nothing was sent),
 * then the reason each failed server gave, in `failed`'s order.
 */
export type OnScopedSaveFailed = (failure?: ScopedSaveFailure, reasons?: readonly string[]) => void;

/** The arguments `OnScopedSaveFailed` gets for a save that reached the servers. */
export function scopedSaveFailureArgs(
  failedEnvironments: readonly { readonly label: string; readonly message: string }[],
  savedEnvironments: readonly { readonly label: string }[],
): [ScopedSaveFailure, readonly string[]] {
  return [
    {
      failed: failedEnvironments.map(({ label }) => label),
      saved: savedEnvironments.map(({ label }) => label),
    },
    failedEnvironments.map(({ message }) => message),
  ];
}
type Environments = Parameters<typeof planScopedSettingsPatch>[1];
type Plan = (environments: Environments) => ReturnType<typeof planScopedSettingsPatch>;
export type ScopedSaveOptions = {
  readonly onFailed?: OnScopedSaveFailed;
  readonly onSaved?: () => void;
};
export type RetryScopedSave = (
  environments: Environments,
  plan: Plan,
  failed?: OnScopedSaveFailed,
  saved?: () => void,
  retry?: RetryScopedSave,
) => void;

export function failedTargetsOnly(plan: Plan, ids: ReadonlySet<EnvironmentId>): Plan {
  return (environments) => {
    const next = plan(environments);
    return {
      ...next,
      hasClientWrite: false,
      clientPatch: {},
      serverWrites: next.serverWrites.filter((write) => ids.has(write.environmentId)),
    };
  };
}

export function retryAction(
  m: M,
  run: RetryScopedSave | undefined,
  plan: Plan,
  failures: ReturnType<typeof planScopedSettingsPatch>["serverWrites"],
) {
  if (!run) return {};
  const ids = new Set(failures.map((failure) => failure.environmentId));
  return {
    actionProps: {
      children: m(msg("Try again")),
      onClick: () => {
        const environments = [...ids].flatMap((id) => readEnvironment(id) ?? []);
        if (
          environments.length !== ids.size ||
          environments.some((item) => item.connection.phase !== "connected" || !item.serverConfig)
        ) {
          toastManager.add({
            type: "warning",
            title: m(msg("Connect an environment to save this setting.")),
          });
          return;
        }
        run(environments, failedTargetsOnly(plan, ids), undefined, undefined, run);
      },
    },
  };
}

export async function deviceSaveFailed(retry: () => void) {
  const m = await getMessages();
  toastManager.add({
    id: "client-settings-save",
    type: "error",
    title: m(msg("Setting not saved")),
    actionProps: { children: m(msg("Try again")), onClick: retry },
  });
}
