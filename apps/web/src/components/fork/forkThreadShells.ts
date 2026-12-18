// Fork: every thread shell of every connected environment, for the fork's settings panels and
// fleet view. Upstream dropped its `useThreadShells` hook (its lists read the scoped atoms); this
// keeps the "all threads" meaning on the same atom upstream's `readThreadShells` reads.
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";

import { environmentThreadShells } from "../../state/threads";

export function useThreadShells(): ReadonlyArray<EnvironmentThreadShell> {
  return useAtomValue(environmentThreadShells.threadShellsAtom);
}
