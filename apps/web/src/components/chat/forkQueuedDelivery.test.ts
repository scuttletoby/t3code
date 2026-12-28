import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";
import { RunId } from "@t3tools/contracts/baseSchemas";
import * as DateTime from "effect/DateTime";
import { expect, it } from "vite-plus/test";

import { queuedDelivery, queuedStartFailure, queuePauseReason } from "./forkQueuedDelivery";

const entry = (
  run: Partial<QueuedThreadRun["run"]>,
  message: Partial<NonNullable<QueuedThreadRun["message"]>> = {},
  text = "use the other branch",
) =>
  ({
    run: { status: "queued", ...run },
    text,
    attachments: [],
    message: { createdBy: "user", text, attachments: [], ...message },
  }) as unknown as QueuedThreadRun;

const active = RunId.make("run:active");
const earlierRun = RunId.make("run:earlier");
const steering = { supportsActiveSteering: true } as never;
const noSteering = { supportsActiveSteering: false } as never;
const thread = (turns: unknown, takesEarlierSteers = true, pausedWhy: string | null = null) => ({
  activeRunId: active,
  turns: turns as never,
  takesEarlierSteers,
  pausedWhy,
});

it.each([
  [
    "a steer parked for an earlier run, with the thread not at hand, is not promised",
    entry({ steerWhenReadyRunId: earlierRun }),
    null,
    "queued",
  ],
  [
    "a steer parked for an earlier run, with the provider not seen, is not promised",
    entry({ steerWhenReadyRunId: earlierRun }),
    thread(null),
    "queued",
  ],
  [
    "a steer parked for an earlier run waits out a compaction, sign-out or no active run",
    entry({ steerWhenReadyRunId: earlierRun }),
    thread(steering, false),
    "queued",
  ],
  [
    "an agent's message parked for the running run (upstream delivers it)",
    entry({ steerWhenReadyRunId: active }, { createdBy: "agent" }),
    thread(steering),
    "steering_in",
  ],
  [
    "any row while the machine pauses its agents for an update",
    entry({ steerWhenReadyRunId: active }),
    { ...thread(steering), updatePaused: true },
    "after_update",
  ],
  [
    "a person's steer parked for an earlier run joins a turn that steers",
    entry({ steerWhenReadyRunId: earlierRun }),
    thread(steering),
    "steering_in",
  ],
  [
    "an agent's message parked for an earlier run waits for the turn's end",
    entry({ steerWhenReadyRunId: earlierRun }, { createdBy: "agent" }),
    thread(steering),
    "queued",
  ],
  [
    "a scheduled task's message is not a person's steer",
    entry({ steerWhenReadyRunId: earlierRun }, { scheduledTaskId: "scheduled:daily" } as never),
    thread(steering),
    "queued",
  ],
  [
    "a steer parked for an earlier run, into a provider that cannot steer",
    entry({ steerWhenReadyRunId: earlierRun }),
    thread(noSteering),
    "queued",
  ],
  ["a message sent as Queue", entry({}), null, "queued"],
  ["a command", entry({}, {}, "/review"), null, "queued"],
  ["a fresh session", entry({ freshContext: true }), null, "queued"],
  [
    "a held queue, even a parked steer",
    entry({ queueHeld: true, steerWhenReadyRunId: active }),
    thread(steering),
    "paused",
  ],
  ["a held queue, with the thread not at hand", entry({ queueHeld: true }), null, "paused"],
  [
    "a queue that waits without a hold",
    entry({}),
    thread(steering, true, "The last turn hit the provider's usage limit."),
    "paused",
  ],
  ["a run no longer queued", entry({ status: "running" }), null, null],
] as const)("%s", (_name, queued, context, kind) => {
  expect(queuedDelivery(queued, context)?.kind ?? null).toBe(kind);
});

const at = (seconds: number) => DateTime.makeUnsafe(seconds * 1000);
const ran = (status: string, extra: Record<string, unknown> = {}) => ({
  id: RunId.make(`run:${status}`),
  rootNodeId: "node:root",
  providerInstanceId: "codex",
  status,
  requestedAt: at(1),
  startedAt: at(2),
  completedAt: at(3),
  ordinal: 1,
  ...extra,
});
const failure = (cls: string, extra: Record<string, unknown> = {}) => ({
  type: "error",
  status: "failed",
  runId: RunId.make("run:failed"),
  nodeId: "node:root",
  updatedAt: at(3),
  ordinal: 1,
  id: "item:error",
  failure: { class: cls, message: "stopped", ...extra },
});
const restartNotice = {
  type: "system_notice",
  runId: RunId.make("run:cancelled"),
  title: "Server restarted",
};
const unfinishedSetup = { startedAt: null, workspacePreparation: { type: "worktree" } };
const laterTurn = { providerInstanceId: "claude", completedAt: at(9), ordinal: 2 };
const held = { queueHeld: true };
const limited = { runs: [ran("failed")], turnItems: [failure("usage_limit")] };
const startFailure = failure("unknown", { code: "queued_start_failed", message: "no instance" });
const worktreeFix = "Retry the worktree setup or choose a workspace";
const starts = "Resume thread or Send now starts it";

it.each([
  ["a usage limit, which stops the queue without a hold", {}, limited, "hit the provider's usage"],
  ["a usage limit in a queue held since", held, limited, "Resume thread continues that turn"],
  [
    "a usage limit on a provider that cannot resume its turn",
    {},
    {
      ...limited,
      attempts: [{ id: "attempt:1", runId: RunId.make("run:failed"), attemptOrdinal: 1 }],
      providerTurns: [{ runAttemptId: "attempt:1", status: "failed", startedAt: at(2) }],
      providerSessions: [
        {
          providerInstanceId: "codex",
          updatedAt: at(3),
          lastError: null,
          capabilities: { turns: { supportsNativeResume: false } },
        },
      ],
    },
    "Send a new message to go on",
  ],
  [
    "a usage limit on the row's provider before a turn elsewhere",
    {},
    {
      runs: [ran("failed"), ran("completed", laterTurn)],
      turnItems: [failure("usage_limit", { resetAt: "2026-01-01T00:00:00.000Z" })],
    },
    "Send now starts it without waiting",
  ],
  ["a turn that still runs", {}, { runs: [ran("running", { completedAt: null })] }, null],
  ["a provider error", held, { ...limited, turnItems: [failure("provider_error")] }, "turn failed"],
  [
    "a failure on another provider",
    held,
    { runs: [ran("failed", laterTurn)], turnItems: [failure("provider_error")] },
    "paused before this could start",
  ],
  [
    "a failure a later turn ran past",
    held,
    { runs: [ran("failed"), ran("completed", laterTurn)], turnItems: [failure("provider_error")] },
    "paused before this could start",
  ],
  ["a failed worktree setup", held, { runs: [ran("failed", unfinishedSetup)] }, worktreeFix],
  ["a stopped worktree setup", held, { runs: [ran("interrupted", unfinishedSetup)] }, worktreeFix],
  [
    "a failed worktree setup a later turn ran past",
    held,
    { runs: [ran("failed", unfinishedSetup), ran("completed", laterTurn)] },
    worktreeFix,
  ],
  [
    "a failed worktree setup with a worktree chosen since",
    held,
    { runs: [ran("interrupted", unfinishedSetup)], thread: { worktreePath: "/c/wt" } },
    starts,
  ],
  [
    "a queued message before it that could not start",
    held,
    { runs: [ran("failed")], turnItems: [startFailure] },
    "The queued message before this could not start",
  ],
  ["a Stop", held, { runs: [ran("interrupted")] }, "The last turn was stopped."],
  [
    "a turn a restart cut off",
    held,
    { runs: [ran("cancelled")], turnItems: [restartNotice] },
    "A server restart cut off the last turn.",
  ],
  ["no turn yet", held, {}, "unless its provider is turned off"],
] as const)("why a queued row waits: %s", (_name, run, projection, says) => {
  const why = queuePauseReason(
    {
      runs: [],
      turnItems: [],
      attempts: [],
      providerTurns: [],
      providerThreads: [],
      providerSessions: [],
      thread: { worktreePath: null },
      ...projection,
    } as never,
    { status: "queued", providerInstanceId: "codex", ...run } as never,
  );
  if (says === null) expect(why).toBeNull();
  else expect(why).toContain(says);
});

const failedMessage = {
  id: "message:failed",
  createdBy: "user",
  text: "run the tests",
  attachments: [],
};
const failedStart = { ...ran("failed", { startedAt: null }), userMessageId: "message:failed" };
it.each([
  [
    "a queued message the server could not start",
    { runs: [failedStart], turnItems: [startFailure], messages: [failedMessage] },
    "no instance",
  ],
  [
    "with only held messages queued after it",
    {
      runs: [failedStart, { ...ran("queued", { completedAt: null }), ordinal: 2 }],
      turnItems: [startFailure],
      messages: [failedMessage],
    },
    "no instance",
  ],
  [
    "a turn that failed once it ran",
    { runs: [failedStart], turnItems: [failure("unknown")], messages: [failedMessage] },
    null,
  ],
  [
    "a turn that ran since",
    {
      runs: [failedStart, ran("completed", laterTurn)],
      turnItems: [startFailure],
      messages: [failedMessage],
    },
    null,
  ],
  [
    "an agent's message, which is not the person's to send again",
    {
      runs: [failedStart],
      turnItems: [startFailure],
      messages: [{ ...failedMessage, createdBy: "agent" }],
    },
    null,
  ],
  [
    "its message not at hand",
    { runs: [failedStart], turnItems: [startFailure], messages: [] },
    null,
  ],
] as const)("a queued start to retry: %s", (_name, projection, reason) => {
  expect(queuedStartFailure(projection as never)?.reason ?? null).toBe(reason);
});
