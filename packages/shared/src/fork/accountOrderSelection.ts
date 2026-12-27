/**
 * Fork (issue 881): a draft's default pick on a spent account moves to the first account in the
 * order with room and the same model, in upstream's fallback shape; null leaves it to upstream.
 * Rules: docs/fork/settings/server.accountOrder.md (the whole reserve counts; no reading is no room).
 */
import { type ProjectId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { isProviderAvailable, type ServerProvider } from "@t3tools/contracts/server";
import {
  resolveProjectProviderInstanceEnabled,
  type ServerSettings,
} from "@t3tools/contracts/settings";

/** The server's stale floor (UsagePacer STALE_FLOOR_MS). */
const STALE_MS = 30 * 60_000;
/** A reading stamped this far ahead of the clock is not trusted (UsagePacer FUTURE_TOLERANCE_MS). */
const AHEAD_MS = 5 * 60_000;

type AccountIdentity = (
  provider: ServerProvider,
) => { readonly base: string; readonly workspaceId: string | undefined } | null;

interface DraftSelectionInput {
  readonly defaultSelection: ModelSelection | null;
  readonly explicitSelection?: ModelSelection | null;
  readonly providers: readonly ServerProvider[];
  readonly now: number;
  readonly settings?: ServerSettings;
  readonly projectId?: ProjectId | null;
}

function orderThatApplies(
  settings: ServerSettings,
  projectId: ProjectId | null,
): ReadonlyArray<ProviderInstanceId> {
  // Partial settings (an older server, a test) read as no order.
  const own =
    projectId === null ? undefined : settings.projectSettingsOverrides?.[projectId]?.accountOrder;
  return own ?? settings.accountOrder ?? [];
}

function sameLogin(identity: AccountIdentity, left: ServerProvider, right: ServerProvider) {
  const a = identity(left);
  const b = identity(right);
  if (a === null || b === null || a.base !== b.base) return false;
  return (
    a.workspaceId === undefined || b.workspaceId === undefined || a.workspaceId === b.workspaceId
  );
}

const appliesTo = (window: ServerProviderUsageWindow, model: string) =>
  (window.modelIds === undefined || window.modelIds.includes(model)) &&
  (window.providerIds === undefined || window.providerIds.includes(model.split("/")[0] ?? ""));

type Standing =
  | { readonly kind: "open" }
  | { readonly kind: "spent"; readonly window: ServerProviderUsageWindow }
  | { readonly kind: "unknown" };

function standingOf(
  provider: ServerProvider,
  settings: ServerSettings,
  model: string,
  now: number,
): Standing {
  const pacing = settings.usagePacing?.[provider.instanceId];
  if (pacing?.noLimits === true) return { kind: "open" };
  const limits = provider.usageLimits;
  const checkedAt = limits === undefined ? Number.NaN : Date.parse(limits.checkedAt);
  if (
    limits === undefined ||
    limits.unavailable !== undefined ||
    !Number.isFinite(checkedAt) ||
    now - checkedAt > STALE_MS ||
    checkedAt - now > AHEAD_MS
  )
    return { kind: "unknown" };
  const current = limits.windows.filter((window) => {
    if (!appliesTo(window, model)) return false;
    const resetsAt = window.resetsAt === undefined ? Number.NaN : Date.parse(window.resetsAt);
    return !Number.isFinite(resetsAt) || resetsAt > now;
  });
  const reserve = pacing?.reservePercent ?? 0;
  const spent = current.find((window) => window.usedPercent >= 100 - reserve);
  if (spent !== undefined) return { kind: "spent", window: spent };
  return current.length === 0 ? { kind: "unknown" } : { kind: "open" };
}

const listsModel = (provider: ServerProvider, model: string) =>
  provider.models.some(
    (candidate) =>
      candidate.slug === model ||
      candidate.aliases?.some((alias) => alias.toLowerCase() === model.toLowerCase()) === true,
  );

export function forkAccountOrderSelection(input: DraftSelectionInput, identity: AccountIdentity) {
  const selection = input.defaultSelection;
  const settings = input.settings;
  if (input.explicitSelection || !selection || !settings) return null;
  const projectId = input.projectId ?? null;
  const order = orderThatApplies(settings, projectId);
  const current = input.providers.find((entry) => entry.instanceId === selection.instanceId);
  if (current === undefined || order.length === 0) return null;
  const standing = standingOf(current, settings, selection.model, input.now);
  if (standing.kind !== "spent") return null;
  for (const instanceId of order) {
    const target = input.providers.find((entry) => entry.instanceId === instanceId);
    if (
      target === undefined ||
      target.instanceId === current.instanceId ||
      target.driver !== current.driver ||
      sameLogin(identity, target, current) ||
      !target.enabled ||
      !target.installed ||
      target.auth.status === "unauthenticated" ||
      !isProviderAvailable(target) ||
      !resolveProjectProviderInstanceEnabled(settings, projectId, target.instanceId) ||
      !listsModel(target, selection.model) ||
      standingOf(target, settings, selection.model, input.now).kind !== "open"
    )
      continue;
    return {
      selection: { ...selection, instanceId: target.instanceId },
      fallback: { provider: current, resetsAt: standing.window.resetsAt ?? null },
    };
  }
  return null;
}
