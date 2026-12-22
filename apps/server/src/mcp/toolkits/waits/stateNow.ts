/**
 * Fork (issue 851): the `state_now` tool. The calling thread's live state from T3 itself, in the
 * lines of the handoff message's part 1 (`fork/orchestratorState.ts`), plus the linked pull
 * requests it does not watch, then each `orchestratorState` source's lines. Read only: a second
 * call reads (and runs the sources) again. The thread is the caller's own, from its MCP credential.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import {
  readStateLists,
  stateLines,
  unwatchedPullRequestsLine,
} from "../../../fork/orchestratorState.ts";
import { OrchestratorStateSources } from "../../../fork/orchestratorStateSources.ts";
import { ScheduledTaskService } from "../../../scheduledTasks/ScheduledTaskService.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import { unavailable } from "../../threadAccess.ts";
import { callingThread as threadOfCaller } from "./callingThread.ts";

export const StateNowToolResult = Schema.Struct({ state: Schema.String });
export type StateNowToolResult = typeof StateNowToolResult.Type;

const callingThread = () =>
  threadOfCaller("State belongs to a thread. This MCP client is not running inside a T3 thread.");

export const stateNowCall = Effect.fn("stateNow.call")(function* () {
  const { caller, threads } = yield* callingThread();
  const records = yield* threads
    .getThreadRecords(caller.id, ["subagents"], { omitSettledSubagents: true })
    .pipe(Effect.mapError(unavailable));
  const ids = { threadId: caller.id, projectId: caller.projectId };
  const sources = yield* Effect.serviceOption(OrchestratorStateSources);
  const [lists, sourceLines] = yield* Effect.all(
    [
      readStateLists({
        waits: yield* Effect.serviceOption(Waits),
        scheduled: yield* Effect.serviceOption(ScheduledTaskService),
        ...ids,
      }),
      sources._tag === "None" ? Effect.succeed([]) : sources.value.lines(ids),
    ],
    { concurrency: "unbounded" },
  );
  const state = [
    ...stateLines({ subagents: records.subagents, pullRequests: caller.pullRequests, ...lists }),
    unwatchedPullRequestsLine(caller.pullRequests),
    ...sourceLines,
  ].join("\n");
  return { state } satisfies StateNowToolResult;
});
