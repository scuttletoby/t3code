import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { FORK_OWNER_READ_METHOD } from "@t3tools/contracts/rpc";
import * as Effect from "effect/Effect";
import type * as Atom from "effect/reactivity/Atom";

import type * as EnvironmentRegistry from "../connection/registry.ts";
import { request } from "../rpc/client.ts";
import { createEnvironmentQueryAtomFamily } from "../state/runtime.ts";

export function createAgentMemoryQuery<R, E>(
  runtime: Atom.AtomRuntime<EnvironmentRegistry.EnvironmentRegistry | R, E>,
  hostSample: (id: EnvironmentId) => Atom.Atom<unknown>,
) {
  return createEnvironmentQueryAtomFamily(runtime, {
    label: "environment-data:fork:agent-memory",
    idleTtlMs: 0,
    staleTimeMs: 15_000,
    refreshTrigger: ({ environmentId }) => hostSample(environmentId),
    execute: (_input: Record<string, never>) =>
      request(FORK_OWNER_READ_METHOD, { view: "agentMemory" }).pipe(Effect.timeout("5 seconds")),
  });
}

interface Machine {
  readonly id: string;
  readonly label: string;
  readonly reading:
    | "offline"
    | "waiting"
    | "noAnswer"
    | {
        readonly takenBytes: number;
        readonly availableBytes: number;
        readonly floorBytes: number;
      };
}

export function summarizeAgentMemory(machines: readonly Machine[]) {
  let taken = 0;
  let whole = 0;
  let counted = 0;
  const rows = machines.map(({ id, label, reading }) => {
    if (typeof reading === "string") return { id, label, status: reading };
    const { takenBytes, availableBytes, floorBytes } = reading;
    const total = takenBytes + Math.max(0, availableBytes - floorBytes);
    taken += takenBytes;
    whole += total;
    counted++;
    return { id, label, status: "sample" as const, taken: takenBytes, whole: total };
  });
  return { rows, taken, whole, counted };
}
