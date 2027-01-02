/**
 * Fork: what waits on the owner on a machine rather than in a repository. So far: an enabled,
 * installed provider that a connected machine reports as signed out. It reads the provider statuses the app already holds for each connected machine (no server change), so a
 * sign-in anywhere clears its row on the next status push. A machine that is not connected now is
 * named as not read: its last statuses may be stale, so none of them is listed.
 */
import type {
  EnvironmentId,
  ProviderInstanceId,
  ServerProvider,
  PromptIndex,
} from "@t3tools/contracts";

export interface NeedsYouMachine {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly connected: boolean;
}

export interface SignedOutProvider {
  readonly environmentId: EnvironmentId;
  readonly machineLabel: string;
  readonly instanceId: ProviderInstanceId;
  readonly providerName: string;
}

export interface NeedsYouView {
  readonly signedOut: ReadonlyArray<SignedOutProvider>;
  /** Labels of the machines whose current provider statuses are unknown. */
  readonly unread: ReadonlyArray<string>;
}

function providerName(provider: ServerProvider): string {
  const name = provider.displayName?.trim();
  if (name) return name;
  return provider.driver
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .replace(/[_-]+/g, " ")
    .trim()
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

/** A provider the owner turned off, or one not installed there, is not waiting on a sign-in. */
export function isSignedOut(provider: ServerProvider): boolean {
  return (
    provider.enabled &&
    provider.status !== "disabled" &&
    provider.installed &&
    provider.auth.status === "unauthenticated"
  );
}

/**
 * The machines to read: only enabled, supported ones (upstream's enabledEnvironmentIds), so a
 * machine the owner turned off is not named as not connected.
 */
export function needsYouMachines(
  environments: ReadonlyArray<{
    readonly environmentId: EnvironmentId;
    readonly label: string;
    readonly connection: { readonly phase: string };
  }>,
  enabledIds: Iterable<EnvironmentId>,
): NeedsYouMachine[] {
  const enabled = new Set(enabledIds);
  return environments
    .filter((environment) => enabled.has(environment.environmentId))
    .map((environment) => ({
      environmentId: environment.environmentId,
      label: environment.label,
      connected: environment.connection.phase === "connected",
    }));
}

export function needsYou(
  machines: ReadonlyArray<NeedsYouMachine>,
  providersOf: (environmentId: EnvironmentId) => ReadonlyArray<ServerProvider> | undefined,
): NeedsYouView {
  const signedOut: SignedOutProvider[] = [];
  const unread: string[] = [];
  for (const machine of machines) {
    const providers = machine.connected ? providersOf(machine.environmentId) : undefined;
    if (!providers) {
      unread.push(machine.label);
      continue;
    }
    for (const provider of providers) {
      if (!isSignedOut(provider)) continue;
      signedOut.push({
        environmentId: machine.environmentId,
        machineLabel: machine.label,
        instanceId: provider.instanceId,
        providerName: providerName(provider),
      });
    }
  }
  const byText = (a: string, b: string) => a.localeCompare(b);
  signedOut.sort(
    (a, b) =>
      byText(a.machineLabel, b.machineLabel) ||
      byText(a.providerName, b.providerName) ||
      byText(a.instanceId, b.instanceId),
  );
  return { signedOut, unread: unread.toSorted(byText) };
}

/** Local steps have their own section and Done action. The index supplies linked steps only. */
export function pagePromptIndex(index: PromptIndex): PromptIndex {
  return {
    ...index,
    entries: index.entries.filter(({ entry }) => entry.kind !== "step" || entry.machine !== null),
  };
}

/** Prefer a machine's own answer to a linked server's cached view of the same request. */
export function combinePrompts(
  primary: EnvironmentId,
  reads: ReadonlyArray<{ id: EnvironmentId; label: string; index: PromptIndex | null }>,
): PromptIndex {
  const sources = new Set(reads.filter((r) => r.index !== null).map((r) => r.id));
  const rows = new Map<string, PromptIndex["entries"][number]>();
  let unavailable = false;
  for (const { id, label, index } of reads) {
    if (!index || index.unavailable) unavailable = true;
    for (const { reading, entry } of index?.entries ?? []) {
      const origin = entry.machine?.environmentId ?? id;
      if (origin !== id) {
        if (!sources.has(origin)) unavailable = true;
        continue;
      }
      if (entry.status !== "open") {
        unavailable = true;
        continue;
      }
      // Older indexes need not name their own machine. Use the connected source's label.
      const machine =
        id === primary
          ? null
          : { environmentId: id, label: label.trim() || entry.machine?.label || id };
      rows.set(JSON.stringify([origin, entry.childThreadId, entry.promptId]), {
        reading,
        entry: { ...entry, machine },
      });
    }
  }
  return { entries: [...rows.values()], unavailable };
}
