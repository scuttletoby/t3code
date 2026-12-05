/**
 * Fork (remote child look, fork issue 1599): a task delegated to a linked machine keeps its
 * provider icon and shows when that machine cannot be reached. The icon comes from the parent's
 * task record, not from the machine there, whose provider list is gone while it is offline.
 */
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import type { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts";

interface ProviderLike {
  readonly instanceId: ProviderInstanceId;
  readonly driver: ProviderDriverKind;
}

/**
 * The driver to draw for a remote child: the machine there's own provider while it is known,
 * else the parent machine's provider with the task record's instance id (a remote task inherits
 * the parent's instance unless the caller named another), else that id itself when it names a
 * driver (a driver's default instance has the driver's name). `undefined`: none is known.
 */
export function remoteChildDriver(input: {
  readonly remoteProvider: ProviderLike | undefined;
  readonly providerInstanceId: ProviderInstanceId;
  readonly parentProviders: ReadonlyArray<ProviderLike> | undefined;
  readonly isDriver: (kind: string) => boolean;
}): ProviderDriverKind | undefined {
  if (input.remoteProvider !== undefined) return input.remoteProvider.driver;
  const parent = input.parentProviders?.find(
    (provider) => provider.instanceId === input.providerInstanceId,
  );
  if (parent !== undefined) return parent.driver;
  return input.isDriver(input.providerInstanceId)
    ? (input.providerInstanceId as string as ProviderDriverKind)
    : undefined;
}

/**
 * Whether the child's machine is unreachable now: this client knows it and its connection is down
 * or failing. A machine still on its first connect, not asked yet, or unknown here is not marked.
 */
export function machineUnreachable(phase: EnvironmentConnectionPhase | undefined): boolean {
  return (
    phase === "offline" || phase === "reconnecting" || phase === "error" || phase === "unsupported"
  );
}
