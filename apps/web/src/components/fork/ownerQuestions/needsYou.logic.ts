/**
 * Fork: what waits on the owner on a machine rather than in a repository. So far: an enabled,
 * installed provider that a connected machine reports as signed out. It reads the provider statuses the app already holds for each connected machine (no server change), so a
 * sign-in anywhere clears its row on the next status push. A machine that is not connected now is
 * named as not read: its last statuses may be stale, so none of them is listed.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the Waiting on you page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ProviderInstanceId, ServerProvider } from "@t3tools/contracts";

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
 * The page's first line when sign-ins wait too, so it never reads "nothing" beside them. When this
 * server cannot read issues, it gives only the sign-ins.
 */
export function needsYouCountText(
  questions: number,
  signIns: number,
  issuesSupported = true,
): string {
  if (!issuesSupported) {
    if (signIns === 0) return "No sign-in waits on your machines.";
    return signIns === 1
      ? "1 sign-in waits on your machines."
      : `${signIns} sign-ins wait on your machines.`;
  }
  const questionText =
    questions === 1 ? "1 open owner question" : `${questions} open owner questions`;
  if (signIns === 0) return `${questionText} across your projects.`;
  const signInText = signIns === 1 ? "1 sign-in" : `${signIns} sign-ins`;
  return `${questionText} across your projects, and ${signInText} on your machines.`;
}
