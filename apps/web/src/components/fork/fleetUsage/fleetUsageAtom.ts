/**
 * Fork (fleet usage, fork issue 1146): the `fork.fleetUsage` read of the server this client is
 * connected to, refreshed once a minute while something shows it. The server answers every reader
 * from one round, so a second reader asks no machine again.
 */
import { useAtomValue } from "@effect/atom-react";
import { createEnvironmentRpcQueryAtomFamily } from "@t3tools/client-runtime/state/runtime";
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { FORK_FLEET_USAGE_METHOD } from "@t3tools/contracts/settings";
import * as Option from "effect/Option";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";

import { connectionAtomRuntime } from "../../../connection/runtime";
import { primaryEnvironmentIdAtom } from "../../../state/primaryEnvironment";
import { receiveFleetUsage, type ReceivedFleetUsage } from "./fleetUsage.logic";

const FLEET_USAGE_REFRESH_MS = 60_000;

export const forkFleetUsageQueryAtom = createEnvironmentRpcQueryAtomFamily(connectionAtomRuntime, {
  label: "environment-data:fork:fleet-usage",
  tag: FORK_FLEET_USAGE_METHOD,
  staleTimeMs: FLEET_USAGE_REFRESH_MS / 2,
  refreshIntervalMs: FLEET_USAGE_REFRESH_MS,
  idleTtlMs: 0,
});

const lastReceivedByEnvironment = new Map<EnvironmentId, ReceivedFleetUsage>();

/**
 * The last answer and when this client received it (`null`: none yet, no server, or a version
 * without it). A failed refresh keeps the last answer with its own time, and rereading a server's
 * cached round keeps the first arrival time for that `answeredAt`, so it ages and goes stale
 * (`mergeFleetPresentations` with `useFleetUsageNow`) instead of resetting.
 */
export const forkFleetUsageAtom = Atom.make((get): ReceivedFleetUsage | null => {
  const environmentId = get(primaryEnvironmentIdAtom);
  if (environmentId === null) return null;
  const result = get(forkFleetUsageQueryAtom({ environmentId, input: {} }));
  const success = AsyncResult.isFailure(result)
    ? Option.getOrUndefined(result.previousSuccess)
    : AsyncResult.isSuccess(result)
      ? result
      : undefined;
  if (success === undefined) return null;
  const received = receiveFleetUsage(
    lastReceivedByEnvironment.get(environmentId) ?? null,
    success.value,
    success.timestamp,
  );
  lastReceivedByEnvironment.set(environmentId, received);
  return received;
}).pipe(Atom.withLabel("web-fork-fleet-usage"));

export function useForkFleetUsage(): ReceivedFleetUsage | null {
  return useAtomValue(forkFleetUsageAtom);
}
