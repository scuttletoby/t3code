import type { ServerProvider } from "@t3tools/contracts";
import { mSource } from "gt-i18n";
import { describe, expect, it } from "vite-plus/test";

import type { QueuedThreadRun } from "../state/threadWorkflows.ts";
import { usageHoldAccounts, usageHoldNote, usageHoldSwitch, usageHoldText } from "./usageHold.ts";

const NOW = Date.parse("2027-01-01T12:00:00.000Z");
const resetsAt = "2027-01-01T14:30:00.000Z";
const codex = { instanceId: "codex", model: "gpt-5", name: "Codex 1", resetsAt };

const queued = (id: string, run: object = {}, rest: object = {}) =>
  ({
    run: {
      id,
      status: "queued",
      modelSelection: { instanceId: "codex", model: "gpt-5", options: [{ id: "effort" }] },
      ...run,
    },
    text: id,
    message: { text: `${id} for the agent` },
    ...rest,
  }) as unknown as QueuedThreadRun;

describe("the note of a message that waits for usage", () => {
  it("is about the first waiting message, and moves all that wait for its account", () => {
    const note = usageHoldNote([
      queued("plain"),
      queued("first", { usageHold: codex }),
      queued("other", { usageHold: { ...codex, instanceId: "codex_2" } }),
      queued("guest", { usageHold: codex }, { context: { guest: { name: "Sam" } } }),
      queued("second", { usageHold: codex }),
    ])!;
    expect(note.first.run.id).toBe("first");
    expect(usageHoldSwitch(note, "codex_3" as never)).toEqual(
      ["first", "second"].map((id) => ({
        runId: id,
        text: `${id} for the agent`,
        modelSelection: { instanceId: "codex_3", model: "gpt-5", options: [{ id: "effort" }] },
      })),
    );
    expect(usageHoldText(note, "14:30", mSource)).toBe(
      "Codex 1 is out of usage until 14:30. These messages are not sent yet. They will be sent then.",
    );
  });

  it("is not there for a paused queue or one an older server holds without a reason", () => {
    expect(
      usageHoldNote([queued("plain"), queued("paused", { usageHold: codex, queueHeld: true })]),
    ).toBeNull();
  });

  it("offers only accounts of that provider with the model and no known limit", () => {
    const account = (instanceId: string, more: object = {}) =>
      ({
        instanceId,
        driver: "codex",
        displayName: instanceId,
        enabled: true,
        installed: true,
        auth: { status: "authenticated" },
        models: [{ slug: "gpt-5" }],
        ...more,
      }) as unknown as ServerProvider;
    const window = { id: "five_hour", label: "5h", usedPercent: 100, resetsAt };
    const note = usageHoldNote([queued("first", { usageHold: codex })]);
    expect(
      usageHoldAccounts(
        note,
        [
          account("codex"),
          account("spent", { usageLimits: { windows: [window] } }),
          account("off", { enabled: false }),
          account("signed-out", { auth: { status: "unauthenticated" } }),
          account("old", { models: [{ slug: "gpt-4" }] }),
          account("claude", { driver: "claudeAgent" }),
          account("free"),
        ],
        NOW,
      ),
    ).toEqual([{ instanceId: "free", name: "free" }]);
  });
});
