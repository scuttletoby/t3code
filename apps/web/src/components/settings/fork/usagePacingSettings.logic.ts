/** Fork: the pure parts of the usage pacing panel (`usagePacing`, `usagePacingGate`, `usagePacingLowerEffort`). */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own settings are English only; upstream's translation catalogs hold no fork keys. */
import { type ProviderOptionDescriptor } from "@t3tools/contracts/model";
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import {
  burnFirstWindowKinds,
  DEFAULT_USAGE_PACING_INSTANCE_SETTINGS,
  type UsagePacingGateMode,
  type UsagePacingInstanceSettings,
  type UsagePacingLowerEffort,
  UsagePacingWindowKind,
} from "@t3tools/contracts/settings";

export interface UsagePacingAccountRow {
  readonly instanceId: ProviderInstanceId;
  readonly label: string;
  readonly settings: UsagePacingInstanceSettings;
  /** Stored in the settings file: a reset or a removal then has something to clear. */
  readonly stored: boolean;
  /** On this server now; an entry for an account that was removed is still listed, to clear it. */
  readonly known: boolean;
}

/** One row per provider account on the server, by its display name, then any stored entry left over. */
export function usagePacingAccountRows(
  providers: ReadonlyArray<{
    readonly instanceId: ProviderInstanceId;
    readonly displayName?: string | undefined;
  }>,
  usagePacing: Readonly<Record<string, UsagePacingInstanceSettings>>,
): ReadonlyArray<UsagePacingAccountRow> {
  const rows: Array<UsagePacingAccountRow> = [];
  const seen = new Set<string>();
  for (const provider of providers) {
    if (seen.has(provider.instanceId)) continue;
    seen.add(provider.instanceId);
    const stored = usagePacing[provider.instanceId];
    rows.push({
      instanceId: provider.instanceId,
      label: provider.displayName ?? provider.instanceId,
      settings: stored ?? DEFAULT_USAGE_PACING_INSTANCE_SETTINGS,
      stored: stored !== undefined,
      known: true,
    });
  }
  for (const [instanceId, settings] of Object.entries(usagePacing).toSorted(([a], [b]) =>
    a.localeCompare(b),
  )) {
    if (seen.has(instanceId)) continue;
    rows.push({
      instanceId: instanceId as ProviderInstanceId,
      label: instanceId,
      settings,
      stored: true,
      known: false,
    });
  }
  return rows;
}

/** Every window kind, in upstream's order, as the panel lists them. */
export const USAGE_PACING_WINDOW_KINDS: ReadonlyArray<UsagePacingWindowKind> =
  UsagePacingWindowKind.literals;

export const USAGE_PACING_WINDOW_LABELS: Readonly<Record<UsagePacingWindowKind, string>> = {
  session: "5-hour",
  weekly: "weekly",
  monthly: "monthly",
  other: "other",
};

const inKindOrder = (kinds: Iterable<UsagePacingWindowKind>): Array<UsagePacingWindowKind> => {
  const listed = new Set(kinds);
  return USAGE_PACING_WINDOW_KINDS.filter((kind) => listed.has(kind));
};

/** `a`, `a and b`, `a, b and c`. */
const listText = (items: ReadonlyArray<string>): string =>
  items.length <= 1 ? (items[0] ?? "") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;

export function usagePacingAccountSummary(settings: UsagePacingInstanceSettings): string {
  if (settings.noLimits) return "No usage limits";
  const reserve =
    settings.reservePercent > 0 ? `${settings.reservePercent}% kept free` : "No reserve";
  if (!settings.burnFirst) return reserve;
  // Only the listed window kinds burn first (all of them without a list).
  const kinds = inKindOrder(burnFirstWindowKinds(settings));
  if (kinds.length === USAGE_PACING_WINDOW_KINDS.length) return `${reserve}, spent first`;
  if (kinds.length === 0) return `${reserve}, no window spent first`;
  return `${reserve}, ${listText(kinds.map((kind) => USAGE_PACING_WINDOW_LABELS[kind]))} spent first`;
}

/**
 * The `burnFirstWindows` list a save writes when one window kind is ticked or unticked. No list
 * yet means every kind, so unticking one lists the others.
 */
export function burnFirstWindowsAfterToggle(
  settings: Pick<UsagePacingInstanceSettings, "burnFirstWindows">,
  kind: UsagePacingWindowKind,
  on: boolean,
): Array<UsagePacingWindowKind> {
  const kinds = new Set(settings.burnFirstWindows ?? USAGE_PACING_WINDOW_KINDS);
  if (on) kinds.add(kind);
  else kinds.delete(kind);
  return inKindOrder(kinds);
}

export const USAGE_PACING_GATE_OPTIONS: ReadonlyArray<{
  readonly value: UsagePacingGateMode;
  readonly label: string;
  readonly description: string;
}> = [
  {
    value: "off",
    label: "Off",
    description: "Off: tasks start as asked and usage is not checked.",
  },
  {
    value: "advise",
    label: "Advise",
    description:
      "Advise: tasks start as asked, and the agent is told when an account is ahead of its pace.",
  },
  {
    value: "enforce",
    label: "Enforce",
    description:
      "Enforce: a task on an account ahead of its pace moves to another account of the same provider, runs at a lower effort, or waits.",
  },
];

/** `usagePacingExempt.issueLabels` as the row shows it: comma-separated, in their order. */
export function formatExemptLabels(labels: ReadonlyArray<string>): string {
  return labels.join(", ");
}

/** The row's text as a label list: split on commas, trimmed, empty and repeated (any case) ones dropped. */
export function parseExemptLabels(text: string): ReadonlyArray<string> {
  const seen = new Set<string>();
  return text
    .split(",")
    .map((label) => label.trim())
    .filter((label) => {
      const key = label.toLowerCase();
      if (label === "" || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

/** `high=medium, medium=low`, sorted by level, as the effort field shows a map. */
export function formatLowerEffort(map: UsagePacingLowerEffort): string {
  return Object.entries(map)
    .toSorted(([a], [b]) => a.localeCompare(b))
    .map(([from, to]) => `${from}=${to}`)
    .join(", ");
}

/** The option ids the pacing gate reads as a model's effort (apps/server/src/usage/UsagePacingGate.ts). */
const EFFORT_OPTION_IDS: ReadonlySet<string> = new Set([
  "effort",
  "reasoningEffort",
  "reasoning_effort",
  "reasoning",
  "thinking_level",
]);

/** The usual effort levels, known before any provider has listed its models. */
const COMMON_EFFORT_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

/** Every effort level a model on the selected servers offers, and the usual ones. */
export function knownEffortLevels(
  providers: ReadonlyArray<{
    readonly models?:
      | ReadonlyArray<{
          readonly capabilities: {
            readonly optionDescriptors?: ReadonlyArray<ProviderOptionDescriptor> | undefined;
          } | null;
        }>
      | undefined;
  }>,
): ReadonlySet<string> {
  const levels = new Set(COMMON_EFFORT_LEVELS);
  for (const provider of providers) {
    for (const model of provider.models ?? []) {
      for (const descriptor of model.capabilities?.optionDescriptors ?? []) {
        if (descriptor.type !== "select") continue;
        if (descriptor.role !== "reasoning" && !EFFORT_OPTION_IDS.has(descriptor.id)) continue;
        for (const choice of descriptor.options) levels.add(choice.id);
      }
    }
  }
  return levels;
}

/**
 * The map typed in the effort field, or why it cannot be read. Empty clears it. A level no model
 * offers (a typo such as `hgih`) is refused: the gate would never match it, so the task would wait.
 */
export function parseLowerEffort(
  text: string,
  known: ReadonlySet<string>,
): { readonly value: UsagePacingLowerEffort } | { readonly error: string } {
  const value: Record<string, string> = {};
  for (const part of text.split(/[,\n]/)) {
    const pair = part.trim();
    if (pair === "") continue;
    const match = /^([^=\s]+)\s*=\s*([^=\s]+)$/.exec(pair);
    if (match === null) {
      return { error: `"${pair}" is not a pair like high=medium.` };
    }
    const [, from, to] = match as unknown as [string, string, string];
    const unknown = [from, to].find((level) => !known.has(level));
    if (unknown !== undefined) {
      return {
        error: `${unknown} is not an effort level any model here offers (${[...known].join(", ")}).`,
      };
    }
    if (Object.hasOwn(value, from)) return { error: `${from} is listed twice.` };
    value[from] = to;
  }
  return { value };
}

export interface AccountOrderRow {
  readonly instanceId: ProviderInstanceId;
  readonly label: string;
  /** On this server now; an id left in the order for a removed account is still listed, to clear it. */
  readonly known: boolean;
}

/** The order's accounts as rows, by display name where the server has the account. */
export function accountOrderRows(
  providers: ReadonlyArray<{
    readonly instanceId: ProviderInstanceId;
    readonly displayName?: string | undefined;
  }>,
  order: ReadonlyArray<ProviderInstanceId>,
): ReadonlyArray<AccountOrderRow> {
  return order.map((instanceId) => {
    const provider = providers.find((candidate) => candidate.instanceId === instanceId);
    return {
      instanceId,
      label: provider?.displayName ?? instanceId,
      known: provider !== undefined,
    };
  });
}

/** The server's accounts not in the order yet, once each, to add at its end. */
export function accountOrderAddable(
  providers: ReadonlyArray<{
    readonly instanceId: ProviderInstanceId;
    readonly displayName?: string | undefined;
  }>,
  order: ReadonlyArray<ProviderInstanceId>,
): ReadonlyArray<{ readonly instanceId: ProviderInstanceId; readonly label: string }> {
  const seen = new Set<string>(order);
  return providers.flatMap((provider) => {
    if (seen.has(provider.instanceId)) return [];
    seen.add(provider.instanceId);
    return [
      { instanceId: provider.instanceId, label: provider.displayName ?? provider.instanceId },
    ];
  });
}

/** The order with the entry at `index` moved one place up (-1) or down (+1); unchanged at an end. */
export function moveInAccountOrder(
  order: ReadonlyArray<ProviderInstanceId>,
  index: number,
  delta: -1 | 1,
): ReadonlyArray<ProviderInstanceId> {
  const to = index + delta;
  if (index < 0 || index >= order.length || to < 0 || to >= order.length) return order;
  const next = [...order];
  [next[index], next[to]] = [next[to]!, next[index]!];
  return next;
}

/** "First claude_a, then claude_b", or "Off" for an empty order. */
export function accountOrderSummary(rows: ReadonlyArray<AccountOrderRow>): string {
  if (rows.length === 0) return "Off";
  return rows.map((row, index) => `${index === 0 ? "First" : "then"} ${row.label}`).join(", ");
}
