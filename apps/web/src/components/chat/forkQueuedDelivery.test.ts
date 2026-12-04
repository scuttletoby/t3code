import type { QueuedThreadRun } from "@t3tools/client-runtime/state/thread-workflows";
import { RunId } from "@t3tools/contracts";
import { expect, it } from "vite-plus/test";

import { queuedDelivery } from "./forkQueuedDelivery";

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
  ["a held queue (it shows its own Resume)", entry({ queueHeld: true }), null, null],
] as const)("%s", (_name, queued, context, kind) => {
  expect(queuedDelivery(queued, context)?.kind ?? null).toBe(kind);
});
