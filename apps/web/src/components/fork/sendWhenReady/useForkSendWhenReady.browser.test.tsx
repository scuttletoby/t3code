// The held send in a composer: what keeps it held, what drops it to a draft, and what a refused
// release says. The composer is a stand-in that presses the hook's send; the store is upstream's.
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { describe, expect, it, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { act, render } from "../../../../test/render";
import { resolveThreadSyncPhase } from "@t3tools/client-runtime/state/threads";
import { type ComposerThreadTarget, useComposerDraftStore } from "../../../composerDraftStore";
import { ensureClientSettingsHydrated } from "../../../hooks/useSettings";
import { ComposerBannerStack } from "../../chat/ComposerBannerStack";

const state = vi.hoisted(() => ({ toast: vi.fn() }));

vi.mock(import("../../ui/toast"), async (original) => ({
  ...(await original()),
  toastManager: { add: state.toast } as never,
}));

const { useForkSendWhenReady } = await import("./useForkSendWhenReady");

const env = EnvironmentId.make("env-held");
const threadA = scopeThreadRef(env, ThreadId.make("thread-held-a"));
const threadB = scopeThreadRef(env, ThreadId.make("thread-held-b"));

interface Case {
  readonly target: ComposerThreadTarget;
  readonly disconnected: boolean;
  readonly approvalPending?: boolean;
  /** The thread's status, turned into its sync phase as ChatView does. */
  readonly status?: "live" | "synchronizing";
  readonly previousSend?: boolean;
}

function Composer(props: Case & { readonly send: () => void }) {
  const fork = useForkSendWhenReady({
    target: props.target,
    send: props.send,
    bannerItems: [],
    disconnected: props.disconnected,
    environmentLabel: "Laptop",
    previousSend: props.previousSend ?? false,
    syncPhase: resolveThreadSyncPhase({
      detailExists: true,
      shellExists: true,
      status: props.status ?? "live",
      hasError: false,
    }),
    preparingMachine: false,
    preparingWorktree: false,
    rewinding: false,
    sendingFeedback: false,
    canOperate: true,
    approvalPending: props.approvalPending ?? false,
    questionPending: false,
    editingQueued: false,
    cloneBlocked: false,
    busyElsewhere: false,
    running: false,
    canSteer: true,
    followUpBehavior: "queue",
  });
  return (
    // The button comes first: the banner stack tucks under the composer below it (a negative
    // bottom margin), so a button after it sits beneath the banners and never gets the click.
    // Its label stays "Send" so the banners alone carry the wait's wording.
    <>
      <button type="button" onClick={() => fork.onSend?.(undefined, "auto", "foreground")}>
        Send
      </button>
      <ComposerBannerStack items={fork.bannerItems ?? []} />
    </>
  );
}

async function setup(target: ComposerThreadTarget, text: string) {
  state.toast.mockClear();
  // Until the saved settings are read a send waits on them; these cases start after that.
  await ensureClientSettingsHydrated();
  await act(() => useComposerDraftStore.getState().setPrompt(target, text));
  // A real send clears the draft; a refused one leaves it as it was.
  const send = vi.fn(() => useComposerDraftStore.getState().setPrompt(target, ""));
  return { send, prompt: () => useComposerDraftStore.getState().getComposerDraft(target)?.prompt };
}

describe("a held send", () => {
  it("waits for an approval to be answered, and sends once it is", async () => {
    const { send } = await setup(threadA, "after the approval");
    await using screen = await render(<Composer target={threadA} disconnected send={send} />, {
      router: false,
    });
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await expect.element(screen.getByText("Message waiting to send")).toBeVisible();

    await screen.rerender(
      <Composer target={threadA} disconnected={false} approvalPending send={send} />,
    );
    await expect
      .element(screen.getByText("Waiting: answer the approval first", { exact: false }))
      .toBeVisible();
    expect(send).not.toHaveBeenCalled();

    await screen.rerender(<Composer target={threadA} disconnected={false} send={send} />);
    await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  });

  it("after a reconnect, waits for the thread to catch up before it sends", async () => {
    const { send } = await setup(threadA, "after the reconnect");
    await using screen = await render(<Composer target={threadA} disconnected send={send} />, {
      router: false,
    });
    await expect.element(screen.getByText("Laptop is not connected")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await expect
      .element(screen.getByText("Sends when Laptop reconnects", { exact: false }))
      .toBeVisible();

    // Connected again, but the cached thread is still catching up: what came while away is unknown.
    await screen.rerender(
      <Composer target={threadA} disconnected={false} status="synchronizing" send={send} />,
    );
    await expect
      .element(screen.getByText("Sends once the thread catches up", { exact: false }))
      .toBeVisible();
    expect(send).not.toHaveBeenCalled();

    await screen.rerender(
      <Composer target={threadA} disconnected={false} status="live" send={send} />,
    );
    await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  });

  it.each(["an edit", "Esc", "Cancel", "leaving for another thread"] as const)(
    "is dropped by %s, the text left as a draft and never sent",
    async (action) => {
      const { send, prompt } = await setup(threadA, "keep me");
      await using screen = await render(<Composer target={threadA} disconnected send={send} />, {
        router: false,
      });
      await userEvent.click(screen.getByRole("button", { name: "Send" }));
      await expect.element(screen.getByText("Message waiting to send")).toBeVisible();

      if (action === "an edit") {
        await act(() => useComposerDraftStore.getState().setPrompt(threadA, "keep me, edited"));
      } else if (action === "Esc") {
        await userEvent.keyboard("{Escape}");
      } else if (action === "Cancel") {
        await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
      } else {
        await screen.rerender(<Composer target={threadB} disconnected={false} send={send} />);
      }
      await screen.rerender(<Composer target={threadA} disconnected={false} send={send} />);

      await expect.element(screen.getByText("Message waiting to send")).not.toBeInTheDocument();
      expect(send).not.toHaveBeenCalled();
      expect(prompt()).toBe(action === "an edit" ? "keep me, edited" : "keep me");
    },
  );

  it("waits behind a send under way when refused, and says so if refused again", async () => {
    const { prompt } = await setup(threadB, "refused");
    const refusingSend = vi.fn();
    await using screen = await render(
      <Composer target={threadB} disconnected send={refusingSend} />,
      { router: false },
    );
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.rerender(<Composer target={threadB} disconnected={false} send={refusingSend} />);
    await expect
      .element(screen.getByText("Sends after the send under way goes through", { exact: false }))
      .toBeVisible();
    expect(state.toast).not.toHaveBeenCalled();

    await screen.rerender(
      <Composer target={threadB} disconnected={false} previousSend send={refusingSend} />,
    );
    await screen.rerender(<Composer target={threadB} disconnected={false} send={refusingSend} />);
    await vi.waitFor(() =>
      expect(state.toast).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Message not sent: it is still in the composer" }),
      ),
    );
    expect(refusingSend).toHaveBeenCalledTimes(2);
    expect(prompt()).toBe("refused");
  });
});
