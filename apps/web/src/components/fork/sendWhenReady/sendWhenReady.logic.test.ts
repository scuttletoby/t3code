import { describe, expect, it, vi } from "vite-plus/test";

import {
  forkSendWhenReadyProps,
  releaseForkHeldSend,
  sendWaitOn,
  sendWaitText,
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
  preparingMachine: false,
  preparingWorktree: false,
  rewinding: false,
  sendingFeedback: false,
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

function propsFor(targetKey: string, wait: SendWait | null, held: boolean, onRefused = vi.fn()) {
  return forkSendWhenReadyProps({
    targetKey,
    wait,
    owner: null,
    held,
    waitText: wait === null ? null : sendWaitText(wait, "Laptop"),
    onRefused,
  });
}

function hold(targetKey: string, wait: SendWait) {
  propsFor(targetKey, wait, false).onSend?.(undefined, "queue", "foreground");
}

describe("a send the composer would refuse", () => {
  // Each row is a block upstream's composer refuses today (button off, or a "not sent" toast).
  it.each<[SendWait, string]>([
    ["disconnected", "Sends when Laptop reconnects"],
    ["previousSend", "Sends after your previous message goes through"],
    ["messagesLoading", "Sends once the messages load"],
    ["preparingMachine", "Sends once the machine is ready"],
    ["preparingWorktree", "Sends once the worktree is set up"],
    ["rewinding", "Sends once the rewind finishes"],
    ["sendingFeedback", "Sends once your feedback is sent"],
  ])("is held while %s and sent once when that ends", (wait, waitText) => {
    const targetKey = `thread-${wait}`;
    expect(sendWaitOn({ ...CLEAR, [wait]: true })).toBe(wait);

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
    const release = (w: SendWait | null) =>
      releaseForkHeldSend({ targetKey, wait: w, owner: null, turn: IDLE, send });
    expect(release(wait)).toBeNull();
    expect(release(null)).not.toBeNull();
    expect(release(null)).toBeNull();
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
        waitText: "x",
        onRefused: vi.fn(),
      }),
    ).toEqual({});

    const send = vi.fn();
    expect(releaseForkHeldSend({ targetKey, wait: null, owner, turn: IDLE, send })).toBeNull();
    expect(send).not.toHaveBeenCalled();
    releaseForkHeldSend({ targetKey, wait: null, owner: null, turn: IDLE, send });
    expect(send).toHaveBeenCalledOnce();
  });

  // The mode is upstream's for a press at release; a held message never restarts a turn.
  it.each<[string, ReleaseTurn, string]>([
    ["nothing runs", IDLE, "auto"],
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
  ])("is sent in the mode a press would get now when %s", (name, turn, mode) => {
    const targetKey = `thread-mode-${name}`;
    hold(targetKey, "previousSend");
    const send = vi.fn();
    releaseForkHeldSend({ targetKey, wait: null, owner: null, turn, send });
    expect(send.mock.calls).toEqual([[undefined, mode, "foreground"]]);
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
    releaseForkHeldSend({ targetKey: "thread-restart", wait: null, owner: null, turn: IDLE, send });
    expect(send).not.toHaveBeenCalled();
  });

  it("keeps upstream's composer when nothing waits", () => {
    expect(sendWaitOn(CLEAR)).toBeNull();
    expect(propsFor("thread-clear", null, false)).toEqual({});
  });
});
