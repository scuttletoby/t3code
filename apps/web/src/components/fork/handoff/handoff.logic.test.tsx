import { MessageId, RunId, type HandoffRouteState } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  deriveTimelineMinimapItems,
  resolveTimelineMinimapPreview,
} from "../../chat/timelineMinimapItems";
import type { TimelineRow } from "../../chat/timelineRowContext";
import {
  buildThreadActionMenuItems,
  threadActionRequiresOperate,
  type ThreadActionMenuState,
} from "../../threadActionMenu.logic";
import { handoffLineSummary } from "./handoffDivider";
import { answerToast, HAND_OFF_NOW, handOffNowItems } from "./handoffMenu";
import { handoffWaitingItem } from "./useForkHandoffWaitingItems";

const menuState: ThreadActionMenuState = {
  canOperate: true,
  branch: null,
  projectFilter: null,
  isPinned: false,
  isSettled: false,
  autoSettleEnabled: true,
  isSnoozed: false,
  canSnoozeNow: true,
  isRegeneratingTitle: false,
  isRunning: false,
  hasCompletedRun: false,
  supports: {
    settlement: true,
    autoSettleOptOut: true,
    snooze: true,
    pinning: true,
    titleRegeneration: true,
  },
  snoozePresets: [],
};

const handoffState = (ask: HandoffRouteState["ask"]): HandoffRouteState => ({
  on: true,
  usedTokens: 120_000,
  ask,
  waitingOn: [],
});

describe("Hand off now in the thread menu (HO5)", () => {
  it("shows an enabled item when a press would hand off", () => {
    const items = buildThreadActionMenuItems({
      ...menuState,
      forkHandoff: handoffState({ kind: "started" }),
    });
    const item = items.find((one) => one.id === HAND_OFF_NOW);
    expect(item).toMatchObject({ label: "Hand off now" });
    expect(item?.disabled).toBeFalsy();
  });

  it("shows a disabled item naming what a busy thread waits on", () => {
    const items = handOffNowItems(
      handoffState({
        kind: "wait",
        blockers: [{ kind: "request-pending" }, { kind: "background-work", detail: "2 shells" }],
      }),
    );
    expect(items).toEqual([
      expect.objectContaining({
        id: HAND_OFF_NOW,
        disabled: true,
        detail: "Waits on an approval or question for you, background work (2 shells)",
      }),
    ]);
  });

  it("shows no item when off, unread, or when a press would skip", () => {
    expect(handOffNowItems(undefined)).toEqual([]);
    expect(handOffNowItems(null)).toEqual([]);
    expect(handOffNowItems({ ...handoffState({ kind: "started" }), on: false })).toEqual([]);
    expect(handOffNowItems(handoffState({ kind: "skip", reason: "too-small" }))).toEqual([]);
    expect(buildThreadActionMenuItems(menuState).some((one) => one.id === HAND_OFF_NOW)).toBe(
      false,
    );
  });

  it("needs the operate right, like the server's route", () => {
    expect(threadActionRequiresOperate(HAND_OFF_NOW)).toBe(true);
  });

  it("says after a press what happens, or why nothing does", () => {
    expect(answerToast({ kind: "started" })).toMatchObject({ type: "success" });
    expect(answerToast({ kind: "skip", reason: "too-small" }).description).toBe(
      "The thread is under 20K tokens.",
    );
    expect(answerToast({ kind: "skip", reason: "some-new-reason" }).description).toBe(
      "The server said no (some-new-reason).",
    );
    expect(answerToast({ kind: "wait", blockers: [{ kind: "run-active" }] }).description).toBe(
      "It waits on a turn still running. Try again once that is done.",
    );
    expect(answerToast({ kind: "off" }).description).toBe("Handoff is not on for this thread.");
  });
});

describe("the handoff waiting chip (HO5)", () => {
  it("names what the due handoff waits on, and is gone with nothing to wait on", () => {
    expect(handoffWaitingItem([])).toBeNull();
    expect(
      handoffWaitingItem([{ kind: "child-result-waiting" }, { kind: "goal-active" }]),
    ).toMatchObject({
      id: "fork-handoff-waiting",
      title: "Handoff waiting on a child's result not read yet, an active goal",
    });
  });
});

describe("handoff minimap preview (HO5)", () => {
  const createdAt = "2026-11-28T12:00:00.000Z";
  const threadId = "thread-1";
  const writeText =
    "T3 is about to move this thread to a fresh session.\n\nStart your reply with this line, alone: [T3 handoff notes]\n\nKeep the reply under 32 KB.";
  const notesText = "[T3 handoff notes]\nGoal: finish handoff fold.";
  const handoffText =
    "[T3 handoff 3] Thread thread-1, made from run run-7 at 2026-11-28T12:00:00.000Z.\n\nRecent conversation:\n…";

  type MessageRow = Extract<TimelineRow, { kind: "message" }>;

  function minimapRow(input: {
    readonly id: string;
    readonly text: string;
    readonly role?: "user" | "assistant";
    readonly runId: string;
    readonly freshContext?: boolean;
  }): MessageRow {
    const role = input.role ?? "user";
    const item =
      role === "user"
        ? {
            type: "user_message",
            id: `item:${input.id}`,
            threadId,
            runId: input.runId,
            messageId: input.id,
            text: input.text,
            attachments: [],
            freshContext: input.freshContext ?? false,
            createdAt,
          }
        : {
            type: "assistant_message",
            id: `item:${input.id}`,
            threadId,
            runId: input.runId,
            messageId: input.id,
            text: input.text,
            streaming: false,
            status: "completed",
            createdAt,
          };
    return {
      kind: "message",
      id: input.id,
      createdAt,
      message: {
        id: MessageId.make(input.id),
        role,
        text: input.text,
        runId: RunId.make(input.runId),
        streaming: false,
        createdAt,
        updatedAt: createdAt,
      },
      projectedItem: { item },
      showAssistantMeta: false,
      showAssistantCopyButton: false,
      assistantCopyStreaming: false,
    } as never;
  }

  it("shows one short handoff label in the minimap preview, drops the write turn, and collapses a retry", () => {
    const userBefore = minimapRow({ id: "user-1", text: "Check status", runId: "run-7" });
    const assistantBefore = minimapRow({
      id: "asst-1",
      role: "assistant",
      text: "All good.",
      runId: "run-7",
    });
    const request = minimapRow({
      id: `handoff-write:${threadId}:run-7:account`,
      text: writeText,
      runId: "run-write-7",
    });
    const notes = minimapRow({
      id: "notes:run-write-7",
      role: "assistant",
      text: notesText,
      runId: "run-write-7",
    });
    const handoff = minimapRow({
      id: `handoff:${threadId}:run-7`,
      text: handoffText,
      runId: "run-8",
      freshContext: true,
    });
    const retry = minimapRow({
      id: `handoff:${threadId}:run-7:retry1`,
      text: handoffText,
      runId: "run-9",
      freshContext: true,
    });
    const ack = minimapRow({
      id: "asst-handoff",
      role: "assistant",
      text: "Ready.",
      runId: "run-9",
    });

    const items = deriveTimelineMinimapItems([
      userBefore,
      assistantBefore,
      request,
      notes,
      handoff,
      retry,
      ack,
    ]);
    expect(items.map((item) => item.id)).toEqual(["user-1", handoff.id]);
    const handoffPreview = resolveTimelineMinimapPreview(items[1]!);
    expect(handoffPreview?.userText).toBe(handoffLineSummary(handoffText));
    expect(handoffPreview?.userText).not.toContain("Recent conversation");
    expect(handoffPreview?.assistantText).toBe("Ready.");
  });
});
