// The prompt mirror's banners in upstream's banner stack: does a parent thread show
// what its tasks wait on, does a card go once its prompt is answered, and does a draft or a
// failed read show nothing, and is a prompt upstream already shows answerable here left to it?
// The server read and this app's connections are stubbed.
import type { MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
import { describe, expect, it, vi } from "vite-plus/test";

import "~/index.css";
import { render } from "../../../../test/render";
import { ComposerBannerStack } from "../../chat/ComposerBannerStack";

const state = vi.hoisted(() => ({
  updatedAt: "2026-11-28T10:00:00.000Z" as string | null,
  mirror: null as PromptMirror | null,
  read: vi.fn(),
  /** Upstream's children asking the parent, from this app's own connections. */
  children: [] as ReadonlyArray<{ readonly environmentId: string; readonly id: string }>,
  connected: [] as ReadonlyArray<string>,
}));

vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useQuietThreadShell: (() =>
    state.updatedAt === null ? null : { updatedAt: state.updatedAt }) as never,
  useChildThreadInputs: (() => state.children) as never,
}));
vi.mock(import("../../../state/environments"), async (original) => ({
  ...(await original()),
  useConnectedEnvironmentIds: (() => state.connected) as never,
}));
vi.mock(import("./promptMirrorApi"), () => ({
  readPromptMirror: ((ref: ScopedThreadRef) => {
    state.read(ref);
    return Promise.resolve(
      state.mirror === null ? { type: "failed" } : { type: "read", mirror: state.mirror },
    );
  }) as never,
}));

const { useForkPromptMirrorItems } = await import("./useForkPromptMirrorItems");

/** Well under the polls: a card must go on the re-read, not on the next poll. */
const QUICKER_THAN_POLL = 2_000;

const REF = { environmentId: "env-a", threadId: "thread-parent" } as unknown as ScopedThreadRef;

const approval = {
  taskId: "task-1",
  task: "fix the login test",
  machine: { environmentId: "env-b", label: "Build box" },
  childThreadId: "thread-child",
  promptId: "req-1",
  kind: "approval",
  label: "command",
  status: "open",
  reason: null,
} as unknown as MirrorEntry;

const TITLE = "Task “fix the login test” on Build box waits on an approval: command";

function Banners({ threadRef }: { readonly threadRef: ScopedThreadRef | null }) {
  return <ComposerBannerStack items={useForkPromptMirrorItems(threadRef)} />;
}

describe("prompt mirror banners", () => {
  it("shows what a task waits on, and the card goes once the prompt is answered", async () => {
    state.updatedAt = "2026-11-28T10:00:00.000Z";
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    // Upstream's banner keeps a description for screen readers only on a narrow composer.
    await expect
      .element(
        screen.getByText(
          "This app is not connected to Build box, so it is answered there, in the task's own thread. Connect Build box to this app to answer it here.",
        ),
      )
      .toBeInTheDocument();

    // Answered in the child's thread; the parent's next change reads the mirror again.
    state.mirror = { threadId: "thread-parent", entries: [] } as unknown as PromptMirror;
    state.updatedAt = "2026-11-28T10:01:00.000Z";
    await screen.rerender(<Banners threadRef={REF} />);
    await expect
      .element(screen.getByText(TITLE), { timeout: QUICKER_THAN_POLL })
      .not.toBeInTheDocument();
  });

  it("a failed read shows nothing, and old cards do not stay", async () => {
    state.updatedAt = "2026-11-28T11:00:00.000Z";
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();

    state.mirror = null;
    state.updatedAt = "2026-11-28T11:01:00.000Z";
    await screen.rerender(<Banners threadRef={REF} />);
    await expect
      .element(screen.getByText(TITLE), { timeout: QUICKER_THAN_POLL })
      .not.toBeInTheDocument();
  });

  it("leaves a prompt to upstream's card once this app shows that task's thread asking here", async () => {
    state.updatedAt = "2026-11-28T12:00:00.000Z";
    state.children = [];
    state.connected = [];
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();

    // This app connects to Build box: upstream's child card shows the approval with its buttons.
    state.connected = ["env-b"];
    state.children = [{ environmentId: "env-b", id: "thread-child" }];
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(TITLE)).not.toBeInTheDocument();
    state.children = [];
    state.connected = [];
  });

  it("a draft (no shell yet) or no thread reads nothing", async () => {
    state.updatedAt = null;
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    state.read.mockClear();
    await using draft = await render(<Banners threadRef={REF} />, { router: false });
    await using none = await render(<Banners threadRef={null} />, { router: false });
    expect(draft.container.textContent).not.toContain("waits on");
    expect(none.container.textContent).not.toContain("waits on");
    expect(state.read).not.toHaveBeenCalled();
  });
});
