// The prompt mirror's banners in upstream's banner stack: shown, gone once answered, none for a
// draft or a failed read, and left to upstream's card only while this app is connected to the
// task's machine and upstream shows it. The server read, connections, shell and run stop are stubs.
import type { MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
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
  /** The parent itself waits on the owner (its shell). */
  parentAsks: false,
  runStop: null as { readonly state: string } | null,
}));

vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useQuietThreadShell: (() =>
    state.updatedAt === null
      ? null
      : {
          updatedAt: state.updatedAt,
          hasPendingUserInput: state.parentAsks,
          hasPendingApprovals: false,
        }) as never,
  useChildThreadInputs: (() => state.children) as never,
}));
vi.mock(import("../../../state/environments"), async (original) => ({
  ...(await original()),
  useConnectedEnvironmentIds: (() => state.connected) as never,
}));
const runStopAtoms = new Map<string, Atom.Atom<unknown>>();
vi.mock(import("../../../state/threads"), async (original) => {
  const threads = await original();
  return {
    ...threads,
    environmentThreadDetails: {
      ...threads.environmentThreadDetails,
      // One atom per stubbed state, so a rerender with a new state reads a new value.
      runStopAtom: (() => {
        const key = JSON.stringify(state.runStop);
        let atom = runStopAtoms.get(key);
        if (atom === undefined) {
          atom = Atom.make(state.runStop);
          runStopAtoms.set(key, atom);
        }
        return atom;
      }) as never,
    },
  };
});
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

const question = {
  ...approval,
  taskId: "task-2",
  promptId: "q-1",
  kind: "question",
  label: null,
} as unknown as MirrorEntry;
const QUESTION_TITLE = "Task “fix the login test” on Build box waits on a question";
const NOT_CONNECTED =
  "This app is not connected to Build box, so it is answered there, in the task's own thread. Connect Build box to this app to answer it here.";

/** Each test starts with no children, no connections, no parent prompt and no run stop. */
function resetStubs() {
  state.children = [];
  state.connected = [];
  state.parentAsks = false;
  state.runStop = null;
}

function Banners({ threadRef }: { readonly threadRef: ScopedThreadRef | null }) {
  return <ComposerBannerStack items={useForkPromptMirrorItems(threadRef)} />;
}

describe("prompt mirror banners", () => {
  it("shows what a task waits on, and the card goes once the prompt is answered", async () => {
    resetStubs();
    state.updatedAt = "2026-11-28T10:00:00.000Z";
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    // Upstream's banner keeps a description for screen readers only on a narrow composer.
    await expect.element(screen.getByText(NOT_CONNECTED)).toBeInTheDocument();

    // Answered in the child's thread; the parent's next change reads the mirror again.
    state.mirror = { threadId: "thread-parent", entries: [] } as unknown as PromptMirror;
    state.updatedAt = "2026-11-28T10:01:00.000Z";
    await screen.rerender(<Banners threadRef={REF} />);
    await expect
      .element(screen.getByText(TITLE), { timeout: QUICKER_THAN_POLL })
      .not.toBeInTheDocument();
  });

  it("a failed read shows nothing, and old cards do not stay", async () => {
    resetStubs();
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
    resetStubs();
    state.updatedAt = "2026-11-28T12:00:00.000Z";
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();

    // This app connects to Build box: upstream's child card shows the approval with its buttons.
    state.connected = ["env-b"];
    state.children = [{ environmentId: "env-b", id: "thread-child" }];
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(TITLE)).not.toBeInTheDocument();
  });

  it("a machine upstream still lists but this app is not connected to keeps its card", async () => {
    resetStubs();
    state.updatedAt = "2026-11-28T13:00:00.000Z";
    state.mirror = { threadId: "thread-parent", entries: [approval] } as unknown as PromptMirror;
    // Start-up: Build box's cached thread list names the child before this app connects to it.
    state.children = [{ environmentId: "env-b", id: "thread-child" }];
    state.connected = [];
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    // On the round-0 head: dropped, so only upstream's stale card showed.
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    await expect.element(screen.getByText(NOT_CONNECTED)).toBeInTheDocument();

    // Connected: upstream's card answers it.
    state.connected = ["env-b"];
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(TITLE)).not.toBeInTheDocument();

    // The connection drops while the page is open: upstream keeps the old list, the card returns.
    state.connected = [];
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    await expect.element(screen.getByText(NOT_CONNECTED)).toBeInTheDocument();
  });

  it("keeps a child's question while upstream hides its banner for it", async () => {
    resetStubs();
    state.updatedAt = "2026-11-28T14:00:00.000Z";
    state.mirror = {
      threadId: "thread-parent",
      entries: [approval, question],
    } as unknown as PromptMirror;
    state.children = [{ environmentId: "env-b", id: "thread-child" }];
    state.connected = ["env-b"];
    // The parent itself waits on the owner: upstream shows no "Subagent waiting" banner.
    state.parentAsks = true;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    // On the round-0 head: the question showed nowhere in the parent.
    await expect.element(screen.getByText(QUESTION_TITLE)).toBeVisible();
    // Upstream's child approval cards still show, so the approval stays with them.
    expect(screen.container.textContent).not.toContain(TITLE);

    // The parent's own prompt is answered: upstream's banner shows the question again.
    state.parentAsks = false;
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(QUESTION_TITLE)).not.toBeInTheDocument();

    // A run stop that is unresponsive takes upstream's banner's place: the question stays here.
    state.runStop = { state: "unresponsive" };
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(QUESTION_TITLE)).toBeVisible();
    state.runStop = { state: "stopping" };
    await screen.rerender(<Banners threadRef={REF} />);
    await expect.element(screen.getByText(QUESTION_TITLE)).not.toBeInTheDocument();
  });

  it("a draft (no shell yet) or no thread reads nothing", async () => {
    resetStubs();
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
