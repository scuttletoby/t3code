import { ORCHESTRATION_PROTOCOL_VERSION } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import { Command } from "effect/cli";

/**
 * Fork: prints the protocol this build's server speaks. An app that sets up a computer with another
 * build than its own asks before it starts that build (packages/ssh/src/fork/missingBuild.ts).
 */
export const orchestrationProtocol = Command.make("orchestration-protocol").pipe(
  Command.withHandler(() =>
    Effect.sync(() => {
      process.stdout.write(String(ORCHESTRATION_PROTOCOL_VERSION));
    }),
  ),
);
