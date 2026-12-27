// The prompt mirror's banners in upstream's banner stack: shown, gone once answered, none for a
// draft or a failed read, and left to upstream's card only while this app is connected to the
// task's machine and upstream shows it. The server read, connections, shell and run stop are stubs.
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type {
  GuardApproval,
  GuardApprovalDecideAnswer,
  MirrorEntry,
  PromptMirror,
} from "@t3tools/contracts/settings";
import * as Atom from "effect/reactivity/Atom";
import { describe, expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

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
  /** What the machine lists of the requests its guards filed, and what a tap there answers. */
  guards: [] as ReadonlyArray<GuardApproval>,
  guardAnswer: null as GuardApprovalDecideAnswer | null,
  decide: vi.fn(),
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
vi.mock(import("../guardApprovals/guardApprovalsApi"), () => ({
  readGuardApprovals: () =>
    Promise.resolve({ state: "read" as const, approvals: state.guards, more: 0, skipped: [] }),
  decideGuardApproval: ((_: unknown, shown: GuardApproval, decision: string) => {
    state.decide(shown.id, decision);
    return Promise.resolve(state.guardAnswer);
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
  state.guards = [];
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

// Issue 2404: guard requests share this stack (`useGuardApprovalItems`).
describe("steps only the owner can take above the composer", () => {
  const long = (n: number) =>
    `Step ${n}: ${"open System Settings, then Privacy and Security, and allow screen recording for the helper. ".repeat(3)}`.trim();
  const step = (n: number) =>
    ({
      taskId: null,
      task: `Thread ${n}`,
      machine: null,
      childThreadId: `thread-${n}`,
      promptId: `step-${n}`,
      kind: "step",
      label: long(n),
      why: `The release for box ${n} waits on it.`,
      status: "open",
      reason: null,
    }) as unknown as MirrorEntry;

  it("three long steps are read whole in one low block, each with its thread and its Done", async () => {
    resetStubs();
    await page.viewport(1024, 600);
    state.updatedAt = "2026-11-28T12:00:00.000Z";
    state.connected = ["env-a"];
    state.mirror = { threadId: "thread-parent", entries: [1, 2, 3].map(step) } as never;
    await using screen = await render(<Banners threadRef={REF} />);
    await expect.element(screen.getByText("3 steps only you can take")).toBeVisible();
    expect(screen.getByRole("alert").elements()).toHaveLength(1);
    const first = screen.getByText(long(1));
    await expect.element(first).toBeVisible();
    // Wrapped, not cut off: the whole step takes more than one line.
    expect(first.element().getBoundingClientRect().height).toBeGreaterThan(20);
    await expect.element(screen.getByText("The release for box 1 waits on it.")).toBeVisible();
    await expect.element(screen.getByText(long(3))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Show/ }).elements()).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Open its thread" }).elements()).toHaveLength(3);
    expect(screen.getByRole("button", { name: "Mark step done" }).elements()).toHaveLength(3);
    const block = screen.getByRole("alert").element().getBoundingClientRect();
    expect(block.height).toBeLessThan(window.innerHeight / 3);
  });
});

describe("guard requests above the composer", () => {
  const guardRequest = (n: number): GuardApproval => ({
    id: `${n}`.repeat(16),
    guard: "model-guard",
    kind: "override",
    title: `Start task ${n}`,
    toolName: "mcp__t3-code__delegate_task",
    command: `{"input":{"title":"Start task ${n}"}}`,
    cwd: "/work/repo",
    reason: `model ${n} is not on the list, and this reason is much longer than one line has room for`,
    scripts: [],
    commandSha256: "0".repeat(64),
    createdAt: 1,
    threadId: "thread-child",
    threadTitle: "Child",
    topThreadId: "thread-parent",
    topThreadTitle: "Root",
  });

  it("a decided request goes at once, also while the machine still lists it", async () => {
    resetStubs();
    state.mirror = { threadId: "thread-parent", entries: [] } as unknown as PromptMirror;
    state.guards = [guardRequest(1), guardRequest(2), guardRequest(3)];
    const woken = { type: "woken", threadId: "thread-child", top: false, held: false } as const;
    await using screen = await render(<Banners threadRef={REF} />, { router: false });

    state.guardAnswer = { state: "decided", decision: "approved", wake: woken };
    const line = (n: number) => screen.getByRole("listitem").filter({ hasText: `Start task ${n}` });
    // An override is allowed only beside its whole payload: not on the line itself.
    expect(line(1).getByRole("button", { name: "Allow once" }).elements()).toHaveLength(0);
    await line(1).getByRole("button", { name: "Review" }).click();
    await line(1).getByRole("button", { name: "Allow once" }).click();
    await expect.element(line(1)).not.toBeInTheDocument();

    state.guardAnswer = { state: "decided", decision: "declined", wake: woken };
    await line(2).getByRole("button", { name: "Review" }).click();
    await line(2).getByRole("button", { name: "Decline" }).click();
    await expect.element(line(2)).not.toBeInTheDocument();

    // Decided, but its thread was not told: one line stays to send that again, or to put away.
    const failed = { type: "failed", message: "The thread could not be woken." } as const;
    state.guardAnswer = { state: "decided", decision: "approved", wake: failed };
    await line(3).getByRole("button", { name: "Review" }).click();
    await line(3).getByRole("button", { name: "Allow once" }).click();
    state.guardAnswer = { state: "already", decision: "approved", wake: woken };
    await line(3).getByRole("button", { name: "Try again" }).click();
    await expect.element(screen.getByRole("alert")).not.toBeInTheDocument();
    expect(state.decide.mock.calls.map(([id, decision]) => [id[0], decision])).toEqual([
      ["1", "approve"],
      ["2", "decline"],
      ["3", "approve"],
      ["3", "approve"],
    ]);
  });

  it("five requests are one low block on a small window, also with their details open", async () => {
    resetStubs();
    await page.viewport(1024, 600);
    state.mirror = { threadId: "thread-parent", entries: [] } as unknown as PromptMirror;
    state.guards = [1, 2, 3, 4, 5].map(guardRequest);
    await using screen = await render(<Banners threadRef={REF} />, { router: false });
    const block = screen.getByRole("alert");
    await expect.element(screen.getByText("Allow these once? 5 requests")).toBeVisible();
    const height = () => block.element().getBoundingClientRect().height;
    const lines = screen.getByRole("listitem").elements();
    expect(lines.map((each) => each.getBoundingClientRect().height < 40)).toEqual(
      Array.from({ length: 5 }, () => true),
    );
    expect(height()).toBeLessThan(window.innerHeight / 3);

    await screen.getByRole("button", { name: "Review" }).first().click();
    await expect.element(screen.getByText('{"input":{"title":"Start task 1"}}')).toBeVisible();
    expect(height()).toBeLessThan(window.innerHeight / 3);
  });
});
