/* oxlint-disable t3code/no-untranslated-copy -- Simulated machine names in the thread panel test. */
import { summarizeAgentMemory } from "@t3tools/client-runtime/fork/agent-memory";
import * as Atom from "effect/reactivity/Atom";

const GB = 1024 ** 3;
const reading = (taken: number, available: number, floor: number) => ({
  takenBytes: taken * GB,
  availableBytes: available * GB,
  floorBytes: floor * GB,
});

export const agentMemoryAtom = Atom.make(
  summarizeAgentMemory([
    { id: "a", label: "Build workstation", reading: reading(12, 15, 4) },
    { id: "b", label: "Test server", reading: reading(9, 8, 2) },
    { id: "c", label: "Offline laptop", reading: "offline" },
  ]),
);
