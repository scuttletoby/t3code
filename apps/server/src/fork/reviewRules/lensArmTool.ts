/**
 * Fork: the `lens_arm` tool's schemas and handler (registered in the waits toolkit, group `orchestration` as
 * lens_start's, hidden while review rules are off: fork/mcpT3ToolRule.ts). It runs lensArmRun.ts with the reads and
 * writes of the lens_start server (`Waits.lensStart`): plan, post T3's override once, plan again, turn auto-merge on.
 */
import { PositiveInt } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { assertFullAccessNamingLink, assertNotLinked } from "../../mcp/linkOrigin.ts";
import { callingThread } from "../../mcp/toolkits/waits/callingThread.ts";
import { Waits } from "../../waits/WaitWorker.ts";
import { LENS_ARM_WHY_MAX } from "./lensArm.ts";

export { LENS_ARM_TOOL } from "./lensArmRun.ts";
export const LENS_ARM_OFF =
  'T3 refused "lens_arm": review rules are off for this thread\'s project (Settings: review rules). Arm nothing; say so in your answer.';

export const LensArmToolInput = Schema.Struct({
  pr: PositiveInt.annotate({ description: "PR number." }),
  head: Schema.optionalKey(
    Schema.String.check(Schema.isPattern(/^[0-9a-fA-F]{40}$/u)).annotate({
      description: "Expected head sha; another is refused.",
    }),
  ),
  why: Schema.optionalKey(
    Schema.String.annotate({
      description: `Nit-only fix: one line (max ${LENS_ARM_WHY_MAX} chars) for the override.`,
    }),
  ),
});
export type LensArmToolInput = typeof LensArmToolInput.Type;

export const LensArmToolResult = Schema.Struct({
  pr: Schema.Number,
  head: Schema.NullOr(Schema.String),
  state: Schema.Literals(["armed", "refused", "failed"]),
  code: Schema.NullOr(Schema.String),
  override: Schema.NullOr(
    Schema.Struct({ url: Schema.NullOr(Schema.String), postedNow: Schema.Boolean }),
  ),
  mergeMethod: Schema.NullOr(Schema.String),
  round: Schema.NullOr(Schema.Number),
  notes: Schema.Array(Schema.String),
  next: Schema.String,
});
export type LensArmToolResult = typeof LensArmToolResult.Type;

/** `lens_arm` for the calling thread. */
export const lensArmCall = Effect.fn("lensArm.call")(function* (input: LensArmToolInput) {
  const calling = yield* callingThread(
    "lens_arm arms a pull request for a thread. This MCP client is not running inside a T3 thread.",
  );
  // It posts as this environment's gh login and can merge: never for a link's fenced work, never below full access
  // (a plan-mode or approval-required thread would arm with no approval).
  yield* assertNotLinked(calling, "post review overrides or arm auto-merge as this environment");
  yield* assertFullAccessNamingLink(
    calling,
    "lens_arm posts to GitHub and turns on auto-merge, which needs a thread in full access and default mode.",
    "arm a pull request",
  );
  const { caller } = calling;
  const server = (yield* Waits).lensStart;
  if (server === undefined) {
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message: "This server cannot arm pull requests (no lens_start service).",
    });
  }
  const result = yield* server.arm({
    threadId: caller.id,
    projectId: caller.projectId,
    pr: input.pr,
    ...(input.head === undefined ? {} : { head: input.head.toLowerCase() }),
    ...(input.why === undefined ? {} : { why: input.why }),
  });
  return result satisfies LensArmToolResult;
});
