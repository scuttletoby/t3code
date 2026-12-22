/**
 * Fork (issue 851): the `orchestratorState.sources` commands. Each read of a thread's state
 * (`state_now`, part 1 of the handoff) runs them all again on the handoff command's runner (project
 * folder, the thread's id, a small environment, an output cap), each with its own time limit. A
 * source's output goes under its name; one that fails or is too slow is a `failed` line, and the
 * others still show. No sources set: no lines.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ProcessRunner from "../processRunner.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as HandoffCommand from "./handoff/handoffCommand.ts";

const STATE_SOURCE_TIMEOUT_SECONDS = 10;

export class OrchestratorStateSources extends Context.Service<
  OrchestratorStateSources,
  {
    /** One entry per source, in the settings' order; none when no source is set. */
    readonly lines: (input: {
      readonly threadId: ThreadId;
      readonly projectId: ProjectId;
    }) => Effect.Effect<ReadonlyArray<string>>;
  }
>()("t3/fork/orchestratorStateSources") {}

export const make = Effect.fn("OrchestratorStateSources.make")(function* (
  options: { readonly timeoutSeconds?: number } = {},
) {
  const settings = yield* ServerSettingsService;
  const command = yield* HandoffCommand.make({
    timeoutSeconds: options.timeoutSeconds ?? STATE_SOURCE_TIMEOUT_SECONDS,
  });
  const lines = Effect.fn("OrchestratorStateSources.lines")(function* (input: {
    readonly threadId: ThreadId;
    readonly projectId: ProjectId;
  }) {
    const read = yield* settings.getSettings.pipe(Effect.option);
    if (read._tag === "None")
      return ["State sources: unread; the server's settings cannot be read."];
    return yield* Effect.forEach(
      read.value.orchestratorState.sources,
      (source) =>
        command
          .run({ command: source.command, threadId: input.threadId, projectId: input.projectId })
          .pipe(
            Effect.map((result) =>
              result.ok
                ? `${source.name}:\n${result.text}`
                : `${source.name}: failed (${result.reason}).`,
            ),
          ),
      { concurrency: "unbounded" },
    );
  });
  return OrchestratorStateSources.of({ lines });
});

export const layer = Layer.effect(OrchestratorStateSources, make()).pipe(
  Layer.provide(ProcessRunner.layer),
);
