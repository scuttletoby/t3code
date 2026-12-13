import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";
import { RunId } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import { expect, it } from "vite-plus/test";

import { heldQueueReason, queuedDelivery } from "./forkQueuedDelivery";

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
const thread = (turns: unknown, takesEarlierSteers = true) => ({
  activeRunId: active,
  turns: turns as never,
  takesEarlierSteers,
  heldWhy: "The last turn failed.",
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
  ["a run no longer queued", entry({ status: "running" }), null, null],
] as const)("%s", (_name, queued, context, kind) => {
  expect(queuedDelivery(queued, context)?.kind ?? null).toBe(kind);
});

it("a held row says why it is paused and what starts it", () => {
  expect(queuedDelivery(entry({ queueHeld: true }), thread(steering))?.why).toBe(
    "The last turn failed. Resume thread or Send now starts it.",
  );
});

const at = (seconds: number) => DateTime.makeUnsafe(seconds * 1000);
const ran = (status: string, extra: Record<string, unknown> = {}) => ({
  id: RunId.make(`run:${status}`),
  rootNodeId: "node:root",
  status,
  requestedAt: at(1),
  startedAt: at(2),
  completedAt: at(3),
  ordinal: 1,
  ...extra,
});
const failure = (cls: string) => ({
  type: "error",
  status: "failed",
  runId: RunId.make("run:failed"),
  nodeId: "node:root",
  updatedAt: at(3),
  ordinal: 1,
  id: "item:error",
  failure: { class: cls, message: "stopped" },
});

it.each([
  ["usage limit", [ran("failed")], [failure("usage_limit")], "/c/wt", "usage limit"],
  ["provider error", [ran("failed")], [failure("provider_error")], "/c/wt", "last turn failed"],
  [
    "worktree gone before the turn started",
    [ran("failed", { startedAt: null, workspacePreparation: { type: "worktree" } })],
    [],
    null,
    "worktree is missing",
  ],
  ["a Stop", [ran("interrupted")], [], "/c/wt", "was stopped"],
  ["a restart after a finished turn", [ran("completed")], [], "/c/wt", "server restart"],
  ["no turn ran yet", [ran("queued")], [], "/c/wt", "server restart"],
] as const)("held queue reason: %s", (_name, runs, turnItems, worktreePath, says) => {
  expect(heldQueueReason({ runs, turnItems, thread: { worktreePath } } as never)).toContain(says);
});
