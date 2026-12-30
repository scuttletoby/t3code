/**
 * Fork: what waits on the owner on a machine rather than in a repository. So far: an enabled,
 * installed provider that a connected machine reports as signed out. It reads the provider statuses the app already holds for each connected machine (no server change), so a
 * sign-in anywhere clears its row on the next status push. A machine that is not connected now is
 * named as not read: its last statuses may be stale, so none of them is listed.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the Waiting on you page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  EnvironmentId,
  ProviderInstanceId,
  ServerProvider,
  PromptIndex,
} from "@t3tools/contracts";

import type { NeedsYouStepsView } from "./needsYouSteps.logic";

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
  /** What the owner does, in one sentence. */
  readonly step: string;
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

function signInStep(provider: ServerProvider): string {
  return provider.setup?.canAuthenticate === true || provider.driver === "antigravity"
    ? "Open provider settings to sign in."
    : "Sign in from a terminal on that machine, then refresh provider status in settings.";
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
        step: signInStep(provider),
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

/** The sidebar counts indexed requests plus guards. The page substitutes its live local steps. */
export function waitingRequestCount(index: PromptIndex, guards: number, localSteps = 0): number {
  return index.entries.length + guards + localSteps;
}

const countText = (count: number, noun: string) =>
  count ? `${count} ${noun}${count === 1 ? "" : "s"}` : null;

/** Keep the sidebar subtotal distinct from the other rows that only the page lists. */
export function needsYouCountText(input: {
  readonly prompts: PromptIndex;
  readonly guards: number;
  readonly localSteps: number;
  readonly questions: number;
  readonly signIns: number;
  readonly updates: number;
  readonly pairings: number;
}): string {
  const { prompts, guards, localSteps } = input;
  const requests = waitingRequestCount(prompts, guards, localSteps);
  const approvals =
    guards + prompts.entries.filter(({ entry }) => entry.kind === "approval").length;
  const steps = localSteps + prompts.entries.filter(({ entry }) => entry.kind === "step").length;
  const kinds = [
    countText(approvals, "approval"),
    countText(steps, "step"),
    countText(requests - approvals - steps, approvals || steps ? "other request" : "request"),
  ].filter(Boolean);
  return [
    kinds.length > 1 ? `${requests} requests (${kinds.join(", ")})` : kinds[0],
    countText(input.questions, "open question"),
    countText(input.signIns, "sign-in"),
    countText(input.updates, "update"),
    countText(input.pairings, "pairing"),
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * The empty state's title when no owner question waits: "Nothing is waiting on you" only when no
 * other row waits (sign-ins, updates, pairing) and the machine steps were read as none (not while
 * they load or cannot be read).
 */
export function waitingEmptyTitle(otherWaits: number, steps: NeedsYouStepsView): string {
  return otherWaits === 0 && steps.nothingWaits
    ? "Nothing is waiting on you"
    : "No question is waiting";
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
