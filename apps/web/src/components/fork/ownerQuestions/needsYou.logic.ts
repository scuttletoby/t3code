/**
 * Fork: what waits on the owner on a machine rather than in a repository. So far: an enabled,
 * installed provider that a connected machine reports as signed out. It reads the provider statuses the app already holds for each connected machine (no server change), so a
 * sign-in anywhere clears its row on the next status push. A machine that is not connected now is
 * named as not read: its last statuses may be stale, so none of them is listed.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the Waiting on you page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ProviderInstanceId, ServerProvider } from "@t3tools/contracts";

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
  /** The machine's own words about it, when it gave some. */
  readonly detail: string | null;
}

export interface NeedsYouView {
  readonly signedOut: ReadonlyArray<SignedOutProvider>;
  /** Labels of the machines whose providers were not read because they are not connected. */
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

function signInStep(provider: ServerProvider, machineLabel: string): string {
  return provider.setup?.canAuthenticate === true || provider.driver === "antigravity"
    ? `Sign in to it from its provider settings on ${machineLabel}.`
    : `Sign in with its CLI on ${machineLabel}, then refresh it in its provider settings.`;
}

export function needsYou(
  machines: ReadonlyArray<NeedsYouMachine>,
  providersOf: (environmentId: EnvironmentId) => ReadonlyArray<ServerProvider> | undefined,
): NeedsYouView {
  const signedOut: SignedOutProvider[] = [];
  const unread: string[] = [];
  for (const machine of machines) {
    if (!machine.connected) {
      unread.push(machine.label);
      continue;
    }
    for (const provider of providersOf(machine.environmentId) ?? []) {
      if (!isSignedOut(provider)) continue;
      signedOut.push({
        environmentId: machine.environmentId,
        machineLabel: machine.label,
        instanceId: provider.instanceId,
        providerName: providerName(provider),
        step: signInStep(provider, machine.label),
        detail: provider.message?.trim() || null,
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

/**
 * The page's first line: owner questions, and the sign-ins and steps that wait on a machine, in one
 * line, so it never reads "nothing" beside either of them.
 */
export function needsYouCountText(questions: number, signIns: number, steps: number): string {
  const questionText =
    questions === 1 ? "1 open owner question" : `${questions} open owner questions`;
  const onMachines = [
    signIns === 0 ? null : signIns === 1 ? "1 sign-in" : `${signIns} sign-ins`,
    steps === 0 ? null : steps === 1 ? "1 step" : `${steps} steps`,
  ].filter((part): part is string => part !== null);
  if (onMachines.length === 0) return `${questionText} across your projects.`;
  return `${questionText} across your projects, and ${onMachines.join(" and ")} on your machines.`;
}

/**
 * The empty state's title when no owner question waits: "Nothing is waiting on you" only when no
 * sign-in waits and the machine steps were read as none (not while they load or cannot be read).
 */
export function waitingEmptyTitle(signIns: number, steps: NeedsYouStepsView): string {
  return signIns === 0 && steps.nothingWaits
    ? "Nothing is waiting on you"
    : "No owner question is waiting";
}
