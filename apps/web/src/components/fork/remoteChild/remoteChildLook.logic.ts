import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";

/** What the offline rule reads of a machine this client knows (an `EnvironmentPresentation`). */
export interface MachineConnectionLike {
  /** Whether the machine is switched on for this device. */
  readonly entry: { readonly enabled: boolean };
  readonly connection: { readonly phase: EnvironmentConnectionPhase };
}

/**
 * Whether the child's machine is unreachable now: this client knows it and it is switched off on
 * this device (it never connects, so its phase stays "available"), or its connection is down or
 * failing. A machine switched on and still on its first connect, or unknown here, is not marked.
 */
export function machineUnreachable(machine: MachineConnectionLike | null | undefined): boolean {
  if (machine === null || machine === undefined) return false;
  if (!machine.entry.enabled) return true;
  const { phase } = machine.connection;
  return (
    phase === "offline" || phase === "reconnecting" || phase === "error" || phase === "unsupported"
  );
}
