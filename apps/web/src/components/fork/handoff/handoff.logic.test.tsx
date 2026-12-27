import { MessageId, RunId } from "@t3tools/contracts/baseSchemas";
import { type HandoffRouteState } from "@t3tools/contracts/settings";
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
import { slotFillerLine, slotFillerLineText } from "../slotFiller/slotFillerLine";
import { handoffLineSummary } from "./handoffDivider";
import { answerToast, HAND_OFF_NOW, handOffNowItems } from "./handoffMenu";
import { handoffWaitingItem } from "./useForkHandoffWaitingItems";

const menuState: ThreadActionMenuState = {
  canOperate: true,
  branch: null,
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
    expect(
      handoffWaitingItem([{ kind: "slot-waiting", detail: "3 of 3 slots in use" }]),
    ).toMatchObject({
      id: "fork-handoff-waiting",
      title: "Handoff waiting on an agent slot (3 of 3 slots in use)",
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

describe("slot filler messages as one gray line (#1614)", () => {
  const createdAt = "2026-12-04T09:00:00.000Z";
  const threadId = "thread-orch";
  type MessageRow = Extract<TimelineRow, { kind: "message" }>;

  /** A user message row as the timeline holds it; the id is the server's `fillerDelegate.ts` wake id. */
  function row(text: string, id = `message:slot-filler:${threadId}:req-1:4242`): MessageRow {
    const item = {
      type: "user_message",
      id: `item:${id}`,
      threadId,
      runId: "run-1",
      messageId: id,
      text,
      attachments: [],
      freshContext: false,
      createdAt,
    };
    return {
      kind: "message",
      id,
      createdAt,
      message: {
        id: MessageId.make(id),
        role: "user",
        text,
        runId: RunId.make("run-1"),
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

  const startText =
    '[slot filler] About to start "#1578 code lens round 2" (w-1578-lens) on mac as your child; its result will follow. Nothing to do now.';
  const idleText =
    "[slot filler] slots idle: mac 4/4 agents (2/2 writers) free since 2026-12-04T08:00:00Z; " +
    "pc-a-wsl room for 3 agents (1 writers) by memory free since 2026-12-04T08:10:00Z" +
    "; queue+backlog empty for those machines. Queue work (queue/ or backlog/ of the slot filler) or lower their caps.";

  it("shows a start's wake as one line naming the task and machine, the full text kept for the fold", () => {
    const line = slotFillerLine(row(startText));
    expect(line).toEqual({
      kind: "start",
      summary: 'starting "#1578 code lens round 2" on mac',
      failure: false,
      text: startText,
    });
    // The server's own default wake (no item id, no machine) and a stored older one read the same way.
    for (const text of [
      '[slot filler] About to start "Fix the "quoted" title" as your child; its result will follow. Nothing to do now.',
      '[slot filler] Starting "Fix the "quoted" title" as your child; no action needed unless it fails.',
    ]) {
      expect(slotFillerLine(row(text))?.summary).toBe('starting "Fix the "quoted" title"');
    }
  });

  it("shows the idle alarm as one line listing each idle machine's free slots", () => {
    const line = slotFillerLine(
      row(idleText, `message:slot-filler:${threadId}:idle-alarm:1764838800:4242`),
    );
    expect(line?.kind).toBe("idle");
    expect(line?.summary).toBe("idle: mac 4/4, pc-a-wsl room for 3");
    expect(line?.failure).toBe(false);
    expect(line?.text).toBe(idleText);
  });

  it("keeps a failure visibly marked: stopped markers in an idle alarm, and a refusal", () => {
    const stopped = slotFillerLine(
      row(
        `${idleText} 2 stopped (a person looks): w-1 on mac, retry refused slots_full; delete /q/w-1.stopped; w-2 on mac, retry refused bad_request; delete /q/w-2.stopped.`,
      ),
    );
    expect(stopped?.failure).toBe(true);
    expect(stopped?.summary).toBe("idle: mac 4/4, pc-a-wsl room for 3 · 2 stopped");
    const refusal = slotFillerLine(
      row("[slot filler] w-1600 refused on pc-a-wsl: slots_full; nothing started\nDetails follow."),
    );
    expect(refusal).toMatchObject({
      kind: "other",
      summary: "w-1600 refused on pc-a-wsl: slots_full; nothing started",
      failure: true,
    });
    expect(slotFillerLineText(refusal!)).toBe(
      "Slot filler · w-1600 refused on pc-a-wsl: slots_full; nothing started",
    );
  });

  it("falls back to a plain line with the first line for an unknown kind, and to the bare name when empty", () => {
    const unknownText = "[slot filler] queue reordered by the owner\nmac: 3 items";
    const unknown = slotFillerLine(row(unknownText));
    expect(unknown).toMatchObject({
      kind: "other",
      summary: "queue reordered by the owner",
      failure: false,
    });
    expect(unknown?.text).toBe(unknownText);
    const empty = slotFillerLine(row(""));
    expect(empty).toMatchObject({ kind: "other", summary: "", failure: false });
    expect(slotFillerLineText(empty!)).toBe("Slot filler");
  });

  it("leaves every other message untouched, even one with the filler's text or another thread's filler id", () => {
    expect(slotFillerLine(row(startText, "message:user-typed-1"))).toBeNull();
    expect(
      slotFillerLine(row(startText, "message:slot-filler:thread-other:req-1:4242")),
    ).toBeNull();
    const plain = row("Check status", "message:user-typed-2");
    const filler = row(startText);
    const items = deriveTimelineMinimapItems([plain, filler]);
    expect(items.map((item) => item.userText)).toEqual([
      "Check status",
      'Slot filler · starting "#1578 code lens round 2" on mac',
    ]);
  });
});
