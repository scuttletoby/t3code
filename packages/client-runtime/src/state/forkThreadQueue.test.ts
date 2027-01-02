import { describe, expect, it } from "vite-plus/test";

import { deriveThreadQueueWorkflowState } from "./threadWorkflows.ts";

// Fork: the queued list shows only what a person typed (threadWorkflows.ts, getUserQueuedThreadRuns).
describe("fork: queued list", () => {
  it("lists only what a person typed, in queue order", () => {
    const state = deriveThreadQueueWorkflowState({
      thread: { id: "thread", activeProviderThreadId: null },
      turnItems: [],
      runs: [
        {
          id: "provider-wake",
          status: "queued",
          userMessageId: "provider-wake",
          ordinal: 4,
          queuePosition: 3,
        },
        {
          id: "automatic",
          status: "queued",
          userMessageId: "message-automatic",
          ordinal: 2,
          queuePosition: 1,
        },
        {
          id: "visible",
          status: "queued",
          userMessageId: "message-visible",
          ordinal: 3,
          queuePosition: 2,
        },
        ...["server-alert", "agent-send", "system", "scheduled", "guest", "typed-later"].map(
          (id, index) => ({
            id,
            status: "queued",
            userMessageId: `message-${id}`,
            ordinal: 5 + index,
          }),
        ),
      ],
      messages: [
        {
          id: "provider-wake",
          text: "Model-facing text",
          notification: {
            source: { kind: "monitor" },
            outcome: "updated",
            summary: "Monitor updated",
          },
        },
        {
          id: "message-automatic",
          text: "A delegated task reached a terminal state.",
          delegatedCompletion: {
            generation: 1,
            parentRunId: "run:parent",
            taskIds: ["task:child"],
          },
        },
        { id: "message-visible", text: "Visible queued message", createdBy: "user" },
        {
          id: "message-server-alert",
          text: "A unit failed",
          createdBy: "agent",
          creationSource: "server",
        },
        { id: "message-agent-send", text: "From another thread", createdBy: "agent" },
        { id: "message-system", text: "System note", createdBy: "system" },
        {
          id: "message-scheduled",
          text: "Scheduled wake",
          createdBy: "user",
          scheduledTaskId: "task",
        },
        {
          id: "message-guest",
          text: "[guest] Hello",
          createdBy: "user",
          context: { guest: { name: "Guest", text: "Hello" } },
        },
        { id: "message-typed-later", text: "Typed later", createdBy: "user" },
      ],
      providerTurns: [],
      providerThreads: [],
      providerSessions: [],
    } as never);

    expect(state.queuedRuns.map(({ run, text }) => [run.id, text])).toEqual([
      ["visible", "Visible queued message"],
      ["guest", "Hello"],
      ["typed-later", "Typed later"],
    ]);
  });

  it("explains the wait through notes, the gap and startup, then restores Send now", () => {
    const queue = (status: string, userMessageId: string, queueHeld = false) =>
      deriveThreadQueueWorkflowState({
        thread: { id: "thread", activeProviderThreadId: null },
        turnItems: [],
        providerTurns: [],
        providerThreads: [],
        providerSessions: [],
        attempts: [],
        runs: [
          { id: "handoff", status, userMessageId, queueHeld },
          { id: "typed", status: "queued", userMessageId: "typed" },
        ],
        messages: [
          { id: userMessageId, createdBy: "agent" },
          { id: "typed", createdBy: "user" },
        ],
      } as never);
    const fresh = "handoff:thread:source";
    for (const state of [
      queue("running", "handoff-write:thread:source"),
      queue("queued", fresh),
      queue("starting", fresh + ":retry1"),
    ]) {
      expect(state.handoffWait).toBe("Starting a fresh session. Your message goes in next.");
      expect(state.canSendNow || state.canPromoteToSteer).toBe(false);
    }
    for (const state of [
      queue("failed", fresh),
      queue("queued", fresh, true),
      queue("completed", fresh),
      queue("queued", "handoff:thread:"),
    ]) {
      expect(state.handoffWait).toBeUndefined();
      expect(state.canSendNow).toBe(true);
    }
  });
});
