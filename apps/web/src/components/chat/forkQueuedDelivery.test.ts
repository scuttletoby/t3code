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

it.each([
  [
    "a steer parked for the next step",
    entry({ steerWhenReadyRunId: RunId.make("run:1") }),
    "steering_in",
  ],
  ["a message sent as Queue", entry({}), "queued"],
  ["a command", entry({}, {}, "/review"), "queued"],
  ["a fresh session", entry({ freshContext: true }), "queued"],
  ["a held queue (it shows its own Resume)", entry({ queueHeld: true }), null],
] as const)("%s", (_name, queued, kind) => {
  expect(queuedDelivery(queued)?.kind ?? null).toBe(kind);
});
