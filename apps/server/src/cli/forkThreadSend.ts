/**
 * Fork: `t3 thread send` when no agent slot is free: the server holds the message and sends it
 * itself (`fork/heldMessages.ts`), so there is no run.
 */
import { OrchestratorMcpThreadSendHeld } from "@t3tools/contracts";
import * as Console from "effect/Console";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { printJson, ThreadUsageError } from "./thread.ts";

// A hoisted function: thread.ts, which this file reads, calls it while it loads.
export function orHeld<S extends Schema.Top>(sent: S) {
  return Schema.Union([sent, OrchestratorMcpThreadSendHeld]);
}

export const tellHeld = Effect.fn("cli.thread.tellHeld")(function* (
  held: OrchestratorMcpThreadSendHeld,
  flags: { readonly json: boolean; readonly wait: boolean },
) {
  yield* flags.json
    ? printJson(held)
    : Console.log("Held. T3 sends it by itself when an agent slot is free.");
  // It is not lost, so a second send would be a second copy.
  if (flags.wait)
    return yield* new ThreadUsageError({
      detail: "There is no turn to wait for yet. Do not send the message again.",
    });
});
