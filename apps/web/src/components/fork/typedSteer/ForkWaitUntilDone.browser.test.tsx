import "~/index.css";

import { expect, it, vi } from "vite-plus/test";
import { act, render } from "../../../../test/render";

import { ForkWaitUntilDone } from "./ForkWaitUntilDone";

it("offers the other way for one message, or says why it waits", async () => {
  const onSubmitMessage = vi.fn();
  const props = {
    isRunning: true,
    hasSendableContent: true,
    isEditingQueuedMessage: false,
    pendingAction: null,
    canSteer: true,
    followUpBehavior: "steer" as const,
    canOperateThread: true,
    isSendBusy: false,
    sendDisabledReason: null,
    isEnvironmentUnavailable: false,
    onSubmitMessage,
  };
  await using screen = await render(<ForkWaitUntilDone {...props} />);
  const wait = screen.getByRole("button", { name: "Wait until done" });
  await act(() => (wait.element() as HTMLButtonElement).click());
  expect(onSubmitMessage).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ ctrlKey: true, metaKey: true }),
  );

  await screen.rerender(<ForkWaitUntilDone {...props} followUpBehavior="queue" />);
  expect(screen.getByRole("button", { name: "Send now" }).query()).not.toBeNull();
  await screen.rerender(<ForkWaitUntilDone {...props} canSteer={false} />);
  expect(screen.getByRole("status").element().textContent).toBe("Goes in when this turn ends");
  await screen.rerender(<ForkWaitUntilDone {...props} isRunning={false} />);
  expect(screen.getByRole("button").query()).toBeNull();
});
