/** Fork (issue 3377): which thread asks for a step and since when, also while its card is folded. */
import type { MirrorEntry } from "@t3tools/contracts";
import { useGT } from "gt-react";

import { useWaitingAge } from "../ownerQuestions/WaitingRow";

export function StepFrom({
  entry: { machine, since, task },
}: {
  readonly entry: Pick<MirrorEntry, "task" | "machine" | "since">;
}) {
  const gt = useGT();
  const age = useWaitingAge(since ?? null);
  const who =
    task === null
      ? machine?.label
      : machine === null
        ? gt`Asked by ${{ thread: task }}`
        : gt`Asked by ${{ thread: task }} on ${{ machine: machine.label }}`;
  // The age first: a long thread title is cut at the end of a folded card.
  return [age, who].filter(Boolean).join(" · ");
}
