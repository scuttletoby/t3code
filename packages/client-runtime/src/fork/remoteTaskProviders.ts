import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";
import type { EnvironmentRegistry } from "../connection/registry.ts";
import { createEnvironmentRpcQueryAtomFamily } from "../state/runtime.ts";

// One read per parent/peer pair, shared across tasks. Older servers can lack this RPC.
export function createRemoteProviders<R, E>(runtime: Atom.AtomRuntime<EnvironmentRegistry | R, E>) {
  const query = createEnvironmentRpcQueryAtomFamily(runtime, {
    tag: "fork.remoteTaskProviders",
    label: "fork:remote-task-providers",
    staleTimeMs: 30_000,
  });
  const empty = Atom.make(undefined);
  const providers = Atom.family((atom: ReturnType<typeof query>) =>
    Atom.make((get) => {
      const result = get(atom);
      return AsyncResult.isSuccess(result) ? result.value.providers : undefined;
    }),
  );
  return (parentId: EnvironmentId, remoteId: EnvironmentId | undefined) =>
    remoteId
      ? providers(query({ environmentId: parentId, input: { environmentId: remoteId } }))
      : empty;
}
