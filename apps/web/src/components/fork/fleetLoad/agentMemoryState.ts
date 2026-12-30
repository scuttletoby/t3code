import {
  createAgentMemoryQuery,
  summarizeAgentMemory,
} from "@t3tools/client-runtime/fork/agent-memory";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";
import { connectionAtomRuntime } from "../../../connection/runtime";
import { fleetSamplesAtom } from "./ForkFleetMachineLoad";

// Each machine's existing live host sample drives its own owner read. A render,
// another machine's reply or a refresh still in flight must not trigger one.
const read = createAgentMemoryQuery(connectionAtomRuntime, (id) =>
  Atom.make((get) => get(fleetSamplesAtom).snapshots.get(id)?.sampledAt),
);

export const agentMemoryAtom = Atom.make((get) =>
  summarizeAgentMemory(
    get(fleetSamplesAtom).machines.map(({ id, label, state }) => {
      if (state.kind !== "sample") return { id, label, reading: state.kind };
      const result = get(read({ environmentId: EnvironmentId.make(id), input: {} }));
      const answer = AsyncResult.isSuccess(result) ? result.value : null;
      return {
        id,
        label,
        reading:
          answer?.view === "agentMemory"
            ? { ...answer, availableBytes: state.availableMemoryBytes }
            : AsyncResult.isInitial(result)
              ? "waiting"
              : "noAnswer",
      };
    }),
  ),
).pipe(Atom.withLabel("fork:agent-memory"));
