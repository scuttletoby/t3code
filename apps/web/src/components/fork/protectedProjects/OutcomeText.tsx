import type { ProtectedOutcome } from "@t3tools/contracts";
import { protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { useMessages } from "gt-react";

import { RefusedText } from "./ProtectedLineText";

/** How a setup, repair or undo ended. It never says "Protected": only a machine's line does. */
export function OutcomeText({
  outcome,
  now,
}: {
  readonly outcome: ProtectedOutcome | undefined;
  readonly now: number;
}) {
  const m = useMessages();
  switch (outcome?.result) {
    case undefined:
      return protectedWordCopy("no-result", m);
    case "declined":
      return protectedWordCopy("declined", m);
    case "refused":
      return <RefusedText {...outcome} now={now} />;
    case "undone":
      return [
        protectedWordCopy("undone", m),
        ...outcome.left.map((file) => protectedWordCopy("undone-left", m, { file })),
        ...(outcome.atNextStart ? [protectedWordCopy("undone-next-start", m)] : []),
      ].join(" ");
    case "undo-questions":
      return protectedWordCopy("undo-files", m, {
        count: String(outcome.freeTimeFiles),
        folder: outcome.folder,
      });
    case "questions":
      return protectedWordCopy("answer-missing", m);
    case "done":
      return null;
  }
}
