import { describe, expect, it, vi } from "vite-plus/test";

import {
  forkSendWhenReadyProps,
  releaseForkHeldSend,
  sendWaitOn,
  sendWaitText,
  type SendWait,
  type SendWaits,
} from "./sendWhenReady.logic";

const CLEAR: SendWaits = {
  disconnected: false,
  previousSend: false,
  messagesLoading: false,
  preparingMachine: false,
  preparingWorktree: false,
};

const propsFor = (targetKey: string, wait: SendWait | null, held: boolean) =>
  forkSendWhenReadyProps({
    targetKey,
    wait,
    held,
    waitText: wait === null ? null : sendWaitText(wait, "Laptop"),
  });

describe("a send the composer would refuse", () => {
  // Each row is a block upstream's composer refuses today (button off, or a "not sent" toast).
  it.each<[SendWait, string]>([
    ["disconnected", "Sends when Laptop reconnects"],
    ["previousSend", "Sends after your previous message goes through"],
    ["messagesLoading", "Sends once the messages load"],
    ["preparingMachine", "Sends once the machine is ready"],
    ["preparingWorktree", "Sends once the worktree is set up"],
  ])("is held while %s and sent once, in its mode, when that ends", (wait, waitText) => {
    const targetKey = `thread-${wait}`;
    expect(sendWaitOn({ waits: { ...CLEAR, [wait]: true }, upstreamOwnsSend: false })).toBe(wait);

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
    expect(releaseForkHeldSend(targetKey, wait, send)).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(releaseForkHeldSend(targetKey, null, send)).toBe(true);
    expect(releaseForkHeldSend(targetKey, null, send)).toBe(false);
    expect(send.mock.calls).toEqual([[undefined, "queue", "foreground"]]);
  });

  it.each([
    ["nothing waits", CLEAR, false],
    [
      "an answer to an open question or approval, or a refusal that stays",
      { ...CLEAR, disconnected: true },
      true,
    ],
  ])("keeps upstream's composer when %s", (_name, waits, upstreamOwnsSend) => {
    const wait = sendWaitOn({ waits, upstreamOwnsSend });
    expect(wait).toBeNull();
    expect(propsFor("thread-upstream", wait, false)).toEqual({});
  });
});
