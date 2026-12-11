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
 * The driver for a remote child: the machine there's own provider while known, else the record's
 * instance id when it names a driver (a default instance). The id names an instance there, so it
 * is never looked up here, where the same id can run another driver. `undefined`: the robot.
 */
export function remoteChildDriver(input: {
  readonly remoteProvider: ProviderLike | undefined;
  readonly providerInstanceId: ProviderInstanceId;
  readonly isDriver: (kind: string) => boolean;
}): ProviderDriverKind | undefined {
  if (input.remoteProvider !== undefined) return input.remoteProvider.driver;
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
