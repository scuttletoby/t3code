import { describe, expect, it, vi } from "vite-plus/test";

import { resolveThreadSyncPhase } from "@t3tools/client-runtime/state/threads";
import {
  forkSendWhenReadyProps,
  releaseForkHeldSend,
  reholdRefusedSend,
  sendWaitOn,
  sendWaitText,
  syncWaits,
  type ReleaseTurn,
  type SendWait,
  type SendWaits,
  type UpstreamOwner,
  upstreamOwnerOf,
  type UpstreamOwners,
} from "./sendWhenReady.logic";

const CLEAR: SendWaits = {
  disconnected: false,
  previousSend: false,
  messagesLoading: false,
  syncing: false,
  preparingMachine: false,
  preparingWorktree: false,
  rewinding: false,
  sendingFeedback: false,
  settingsLoading: false,
};

const NO_OWNER: UpstreamOwners = {
  approvalPending: false,
  questionPending: false,
  cannotOperate: false,
  cloneBlocked: false,
  editingQueued: false,
  busyElsewhere: false,
};

const IDLE: ReleaseTurn = { running: false, canSteer: true, followUpBehavior: "queue" };
const RUNNING_STEER: ReleaseTurn = { running: true, canSteer: true, followUpBehavior: "steer" };

/** The thread's real sync phase: a cached thread catching up after a reconnect, or one with no detail yet. */
const syncPhase = (detailExists: boolean) =>
  resolveThreadSyncPhase({
    detailExists,
    shellExists: true,
    status: "synchronizing",
    hasError: false,
  });
const LIVE = resolveThreadSyncPhase({
  detailExists: true,
  shellExists: true,
  status: "live",
  hasError: false,
});

function release(
  targetKey: string,
  input: {
    wait?: SendWait | null;
    owner?: UpstreamOwner | null;
    turn?: ReleaseTurn;
    previousSend?: boolean;
  },
  send: (...args: unknown[]) => void,
) {
  return releaseForkHeldSend({
    targetKey,
    wait: input.wait ?? null,
    owner: input.owner ?? null,
    turn: input.turn ?? IDLE,
    previousSend: input.previousSend ?? false,
    send,
  });
}

function propsFor(targetKey: string, wait: SendWait | null, held: boolean, onRefused = vi.fn()) {
  return forkSendWhenReadyProps({
    targetKey,
    wait,
    owner: null,
    held,
    hasContent: true,
    waitText: wait === null ? null : sendWaitText(wait, "Laptop"),
    onRefused,
  });
}

function hold(
  targetKey: string,
  wait: SendWait,
  intent: "foreground" | "alternate" = "foreground",
) {
  propsFor(targetKey, wait, false).onSend?.(undefined, "queue", intent);
}

describe("a send the composer would refuse", () => {
  // Each row is a block upstream's composer refuses today (button off, a "not sent" toast, or a
  // silent return that leaves the draft unsent).
  // The two sync rows come from the thread's real sync phase, as ChatView passes it.
  it.each<[SendWait, SendWaits, string]>([
    ["disconnected", { ...CLEAR, disconnected: true }, "Sends when Laptop reconnects"],
    [
      "previousSend",
      { ...CLEAR, previousSend: true },
      "Sends after your previous message goes through",
    ],
    [
      "messagesLoading",
      { ...CLEAR, ...syncWaits(syncPhase(false)) },
      "Sends once the messages load",
    ],
    // After a reconnect the machine is connected but the thread is still catching up: an approval
    // that came while away may not be known yet, so the message must not go out from old state.
    ["syncing", { ...CLEAR, ...syncWaits(syncPhase(true)) }, "Sends once the thread catches up"],
    ["preparingMachine", { ...CLEAR, preparingMachine: true }, "Sends once the machine is ready"],
    [
      "preparingWorktree",
      { ...CLEAR, preparingWorktree: true },
      "Sends once the worktree is set up",
    ],
    ["rewinding", { ...CLEAR, rewinding: true }, "Sends once the rewind finishes"],
    ["sendingFeedback", { ...CLEAR, sendingFeedback: true }, "Sends once your feedback is sent"],
    ["settingsLoading", { ...CLEAR, settingsLoading: true }, "Sends once your settings load"],
  ])("is held while %s and sent once when that ends", (wait, waits, waitText) => {
    const targetKey = `thread-${wait}`;
    expect(sendWaitOn(waits)).toBe(wait);
    expect(sendWaitOn({ ...waits, ...syncWaits(LIVE), [wait]: false })).toBeNull();

    const waiting = propsFor(targetKey, wait, false);
    expect(waiting).toMatchObject({
      isSendBusy: false,
      environmentUnavailable: null,
      sendDisabledReason: null,
    });
    const event = { preventDefault: vi.fn() };
    waiting.onSend?.(event, "queue", "foreground");
    expect(event.preventDefault).toHaveBeenCalledOnce();

    // Held: the button names the wait and takes no second press, so a retry sends nothing twice.
    const held = propsFor(targetKey, wait, true);
    expect(held.onSend).toBeUndefined();
    expect(held.sendDisabledReason).toBe(waitText);

    const send = vi.fn();
    expect(release(targetKey, { wait, turn: RUNNING_STEER }, send)).toBeNull();
    expect(release(targetKey, {}, send)).not.toBeNull();
    expect(release(targetKey, {}, send)).toBeNull();
    expect(send.mock.calls).toEqual([[undefined, "auto", "foreground"]]);
  });

  // A held message must never answer or decline an approval or a question, nor go where upstream refuses.
  it.each<UpstreamOwner>([
    "approvalPending",
    "questionPending",
    "cannotOperate",
    "cloneBlocked",
    "editingQueued",
    "busyElsewhere",
  ])("stays held, with upstream's composer, while %s, and sends once that ends", (owned) => {
    const targetKey = `thread-owned-${owned}`;
    hold(targetKey, "disconnected");
    const owner = upstreamOwnerOf({ ...NO_OWNER, [owned]: true });
    expect(owner).toBe(owned);
    expect(
      forkSendWhenReadyProps({
        targetKey,
        wait: "disconnected",
        owner,
        held: true,
        hasContent: true,
        waitText: "x",
        onRefused: vi.fn(),
      }),
    ).toEqual({});

    const send = vi.fn();
    expect(release(targetKey, { owner }, send)).toBeNull();
    expect(send).not.toHaveBeenCalled();
    release(targetKey, {}, send);
    expect(send).toHaveBeenCalledOnce();
  });

  // The mode is upstream's for a press at release; a held message never restarts a turn.
  it.each<[string, ReleaseTurn, string, ("foreground" | "alternate")?]>([
    ["nothing runs", IDLE, "auto"],
    // Ctrl/Cmd+Enter is the person's pick of the other follow-up action, kept to release.
    ["a turn runs, follow-up steer, alternate press", RUNNING_STEER, "queue", "alternate"],
    [
      "a turn runs, follow-up queue, alternate press",
      { running: true, canSteer: true, followUpBehavior: "queue" },
      "steer",
      "alternate",
    ],
    [
      "a turn runs, follow-up queue",
      { running: true, canSteer: true, followUpBehavior: "queue" },
      "queue",
    ],
    [
      "a turn runs, follow-up steer",
      { running: true, canSteer: true, followUpBehavior: "steer" },
      "steer",
    ],
    [
      "a turn runs, follow-up restart",
      { running: true, canSteer: true, followUpBehavior: "restart" },
      "queue",
    ],
    [
      "a turn that takes no steer",
      { running: true, canSteer: false, followUpBehavior: "steer" },
      "queue",
    ],
  ])("is sent in the mode the same press would get now when %s", (name, turn, mode, intent) => {
    const targetKey = `thread-mode-${name}`;
    hold(targetKey, "previousSend", intent);
    const send = vi.fn();
    release(targetKey, { turn }, send);
    expect(send.mock.calls).toEqual([[undefined, mode, intent ?? "foreground"]]);
  });

  it("does not hold a restart press: it stays a draft and the wait is named", () => {
    const onRefused = vi.fn();
    propsFor("thread-restart", "disconnected", false, onRefused).onSend?.(
      undefined,
      "restart",
      "foreground",
    );
    expect(onRefused).toHaveBeenCalledWith("Sends when Laptop reconnects");
    const send = vi.fn();
    release("thread-restart", {}, send);
    expect(send).not.toHaveBeenCalled();
  });

  // Upstream refuses a release untouched when a send already under way got past its busy state.
  it("is held once more behind a send under way, then sent once; a second refusal is not held", () => {
    const targetKey = "thread-refused";
    hold(targetKey, "disconnected");
    const send = vi.fn();
    const refused = release(targetKey, {}, send);
    expect(refused).toMatchObject({ retried: false });
    expect(reholdRefusedSend(targetKey, refused!)).toBe(true);

    // Not before that send shows busy and is through.
    expect(release(targetKey, {}, send)).toBeNull();
    expect(release(targetKey, { wait: "previousSend", previousSend: true }, send)).toBeNull();
    const retried = release(targetKey, {}, send);
    expect(retried).toMatchObject({ retried: true });
    expect(send).toHaveBeenCalledTimes(2);
    expect(reholdRefusedSend(targetKey, retried!)).toBe(false);
  });

  it("keeps upstream's composer when nothing waits", () => {
    expect(sendWaitOn(CLEAR)).toBeNull();
    expect(propsFor("thread-clear", null, false)).toEqual({});
    // An empty draft keeps upstream's disconnected composer: nothing to hold, Resume stays guarded.
    const empty = forkSendWhenReadyProps({
      targetKey: "thread-empty",
      wait: "disconnected",
      owner: null,
      held: false,
      hasContent: false,
      waitText: "x",
      onRefused: vi.fn(),
    });
    expect(empty).toEqual({});
  });
});
