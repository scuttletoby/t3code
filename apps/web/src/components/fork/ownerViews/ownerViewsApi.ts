/**
 * Fork (fork issue 2269): the owner views of any machine this app is connected to, over that
 * machine's WebSocket RPC (`fork.ownerRead` / `fork.ownerAct`), so a card is read from and answered
 * on the machine that holds it, not only on this app's own server.
 */
import {
  createEnvironmentRpcCommand,
  isAtomCommandOutcomeUnknown,
  runAtomCommand,
  squashAtomCommandFailure,
} from "@t3tools/client-runtime/state/runtime";
import {
  type EnvironmentId,
  FORK_OWNER_ACT_METHOD,
  FORK_OWNER_READ_METHOD,
  type ForkOwnerActAnswer,
  type ForkOwnerActInput,
  type ForkOwnerReadAnswer,
  type ForkOwnerReadInput,
} from "@t3tools/contracts";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { environmentSummaries } from "../../../state/presentation";
import { primaryEnvironmentIdAtom } from "../../../state/primaryEnvironment";

/** Keep watching while cached rows outlive the page. A machine can disconnect and
 * reconnect, or the primary can change, while nobody has the inbox open. */
export function watchOwnerMachines(retain: (ids: ReadonlyArray<EnvironmentId>) => void) {
  return appAtomRegistry.subscribe(environmentSummaries.connectedEnvironmentIdsAtom, retain);
}

export function watchStepSource(retain: (ids: ReadonlyArray<EnvironmentId>) => void) {
  const update = () => {
    const primary = appAtomRegistry.get(primaryEnvironmentIdAtom);
    const connected = appAtomRegistry.get(environmentSummaries.connectedEnvironmentIdsAtom);
    retain(primary && connected.includes(primary) ? [primary] : []);
  };
  const disconnect = watchOwnerMachines(update);
  const changePrimary = appAtomRegistry.subscribe(primaryEnvironmentIdAtom, update);
  return () => {
    disconnect();
    changePrimary();
  };
}

const ownerRead = createEnvironmentRpcCommand(connectionAtomRuntime, {
  label: "environment-data:fork:owner-read",
  tag: FORK_OWNER_READ_METHOD,
});

const ownerAct = createEnvironmentRpcCommand(connectionAtomRuntime, {
  label: "environment-data:fork:owner-act",
  tag: FORK_OWNER_ACT_METHOD,
});

/**
 * One view of one machine. `"not_run"`: that machine does not run the view. `null`: not read (not
 * connected or offline, an older server, refused, the thread not there, or the read failed there);
 * never "nothing waits".
 */
export async function readOwnerView<V extends ForkOwnerReadInput["view"]>(
  environmentId: EnvironmentId,
  input: Extract<ForkOwnerReadInput, { readonly view: V }>,
  options: { readonly signal?: AbortSignal } = {},
): Promise<Extract<ForkOwnerReadAnswer, { readonly view: V }> | "not_run" | null> {
  try {
    const result = await runAtomCommand(
      appAtomRegistry,
      ownerRead,
      { environmentId, input },
      { reportFailure: false, ...(options.signal ? { signal: options.signal } : {}) },
    );
    if (result._tag !== "Success") return null;
    if (result.value.view === "unavailable" && result.value.why === "not_run") return "not_run";
    if (result.value.view !== input.view) return null;
    return result.value as Extract<ForkOwnerReadAnswer, { readonly view: V }>;
  } catch {
    return null;
  }
}

/**
 * A press on a card, sent to the machine that holds it. Rejects with what to show when it was not
 * done there (not connected, an older server, a part that does not run there), or may have been
 * (the socket closed before the answer came).
 */
export async function actOwnerView<A extends ForkOwnerActInput["act"]>(
  environmentId: EnvironmentId,
  input: Extract<ForkOwnerActInput, { readonly act: A }>,
): Promise<Exclude<ForkOwnerActAnswer, { readonly act: "unavailable" }>> {
  const result = await runAtomCommand(
    appAtomRegistry,
    ownerAct,
    { environmentId, input },
    { reportFailure: false },
  );
  if (result._tag !== "Success") {
    if (isAtomCommandOutcomeUnknown(result)) {
      throw new Error("The connection closed before the machine answered; read again to see.");
    }
    const cause = squashAtomCommandFailure(result);
    throw new Error(
      cause instanceof Error && cause.message !== ""
        ? cause.message
        : "That machine did not take it (it may run an older T3).",
    );
  }
  if (result.value.act === "unavailable") throw new Error("That machine does not run this.");
  return result.value;
}
