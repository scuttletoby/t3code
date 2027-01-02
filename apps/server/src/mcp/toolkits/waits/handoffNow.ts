/**
 * Fork (handoff, issue 877): the `handoff_now` tool. An agent asks T3 to hand its own thread off to
 * a fresh session (docs/fork/handoff.md, "An agent's own handoff"). Thin: the handoff service holds
 * every rule; this file only says the answer in plain words. The thread is the caller's own, from
 * its MCP credential; the tool takes no thread, so an agent never hands off another thread.
 */
import type { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { HandoffService, type HandoffRequestAnswer } from "../../../fork/handoff/HandoffService.ts";
import type { HandoffSkipReason } from "../../../fork/handoff/handoffDecision.ts";
import { unavailable } from "../../threadAccess.ts";
import { callingThread as threadOfCaller } from "./callingThread.ts";

export const HandoffNowToolResult = Schema.Struct({
  outcome: Schema.Literals(["queued", "started", "already", "off", "skipped"]),
  /** Why nothing starts, for `skipped` (the service's skip reason). */
  reason: Schema.optionalKey(Schema.String),
  message: Schema.String,
});
export type HandoffNowToolResult = typeof HandoffNowToolResult.Type;

/** Who calls: the server's record of the thread the credential names, never tool input. */
const callingThread = () =>
  threadOfCaller(
    "A handoff belongs to a thread. This MCP client is not running inside a T3 thread.",
  );

const OFF_MESSAGE =
  "Handoff is off for this thread, or its handoff model cannot run here; nothing happens. Only a person can turn handoff on (Settings → How agents work → Hand off instead of compacting).";

const skipText = (reason: HandoffSkipReason): string => {
  switch (reason) {
    case "too-small":
      return "This thread is under 20,000 tokens; it is not handed off.";
    case "last-run-handoff":
      return "This thread is in a handoff now, or has just handed off; nothing more starts.";
    case "last-run-compact":
      return "This thread has just been compacted; nothing starts.";
    case "thread-unavailable":
      return "This thread is archived or deleted; nothing starts.";
    default:
      return `Nothing starts now (${reason}).`;
  }
};

/** What happens, for the agent. */
function handoffNowResult(answer: HandoffRequestAnswer): HandoffNowToolResult {
  switch (answer.kind) {
    case "queued":
      return {
        outcome: "queued",
        message:
          "This thread hands off to a fresh session once this turn ends and the thread is quiet. Finish this turn as usual. A message that comes first (from the person or a child) wins and drops the request.",
      };
    case "started":
      return {
        outcome: "started",
        message: "This thread hands off to a fresh session once it is quiet.",
      };
    case "already":
      return {
        outcome: "already",
        message:
          "A handoff of this thread is already under way (a person pressed Hand off now, or it was asked for before); nothing more starts. It goes ahead once the thread is quiet.",
      };
    case "off":
      return { outcome: "off", message: OFF_MESSAGE };
    case "skip":
      return { outcome: "skipped", reason: answer.reason, message: skipText(answer.reason) };
  }
}

/**
 * The calling thread's request; a server without the handoff service answers off. A store or
 * settings read that fails is the tool's usual "could not be completed": nothing was asked for.
 */
export const handoffNowCall = Effect.fn("handoffNow.call")(function* () {
  const { caller } = yield* callingThread();
  const service = yield* Effect.serviceOption(HandoffService);
  if (Option.isNone(service)) return handoffNowResult({ kind: "off" });
  const answer = yield* service.value
    .request(caller.id as ThreadId)
    .pipe(Effect.mapError(unavailable));
  return handoffNowResult(answer);
});
