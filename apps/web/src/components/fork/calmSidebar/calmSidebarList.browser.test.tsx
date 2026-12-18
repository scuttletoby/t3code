// Fork (calm sidebar): the calm view's role rows act like the list's other rows in the
// real sidebar: jump numbers in drawn order, shift-click ranges, the bulk-selection menu, the
// menu's Un-settle / Wake, and dragging out to the composer. Each test names the question it
// answers.
import type { EnvironmentServerConfig } from "@t3tools/client-runtime/connection";
import {
  scopedThreadKey,
  scopeProjectRef,
  scopeThreadRef,
} from "@t3tools/client-runtime/environment";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import {
  type ClientSettings,
  DEFAULT_CLIENT_SETTINGS,
  EnvironmentId,
  type LocalApi,
  ProjectId,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import { describe, expect, it, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import { act, render } from "../../../../test/render";
import {
  COMPOSER_DRAFT_STORAGE_KEY,
  DraftId,
  useComposerDraftStore,
} from "../../../composerDraftStore";
import { useHandleNewThread } from "../../../hooks/useHandleNewThread";
import { __setClientSettingsForTests, getClientSettings } from "../../../hooks/useSettings";
import { useThreadRouteTarget } from "../../../hooks/useThreadRouteTarget";
import { readLocalApi } from "../../../localApi";
import { useConnectedEnvironmentIds } from "../../../state/environments";
import {
  readThreadShell,
  useProjects,
  useQuietThreadShells,
  useServerConfigs,
} from "../../../state/entities";
import { makeThreadFixture } from "../../../test-fixtures";
import { useThreadSelectionStore } from "../../../threadSelectionStore";
import type { Project } from "../../../types";
import { dropThreadContext, moveThreadContextDrag } from "../../chat/threadContextDrag";
import Sidebar from "../../Sidebar";
import { SidebarProvider } from "../../ui/sidebar";
import { CALM_OTHER_EXPANDED_KEY } from "./useForkCalmSidebar";

const local = EnvironmentId.make("local");
const web = ProjectId.make("web");

vi.mock(import("./threadRolesAtom"), () => ({
  forkThreadRolesAtom: Atom.make(
    new Map([["local", { assistant: "assistant", orchestrators: new Map([["web", "lead"]]) }]]),
  ) as never,
  forkAssistantOnAtom: Atom.make(new Set(["local"])) as never,
  forkAssistantHomeAtom: Atom.make({
    shown: null,
    home: null,
    toName: [],
    conflict: false,
  }) as never,
  forkAssistantKeepSyncedAtom: Atom.make(null) as never,
}));
vi.mock("../../../state/entities", { spy: true });
vi.mock("../../chat/threadContextDrag", { spy: true });
vi.mock("../../../state/environments", { spy: true });
// A row drags only where the session may operate threads; the drag tests turn it on.
const operate = { granted: false };
vi.mock(import("../../../state/session"), async (original) => {
  const real = await original();
  return {
    ...real,
    useEnvironmentScope: (...args: Parameters<typeof real.useEnvironmentScope>) => {
      const granted = real.useEnvironmentScope(...args);
      return operate.granted || granted;
    },
  };
});
// Every reorder or pin a drop in the list would save goes through this spy (the drag tests read it).
const listSaves = vi.fn();
vi.mock(import("../../../hooks/useThreadActions"), async (original) => {
  const real = await original();
  return {
    ...real,
    useThreadActions: () => {
      const actions = real.useThreadActions();
      return {
        ...actions,
        reorderPinnedThread: (...args: Parameters<typeof actions.reorderPinnedThread>) => {
          listSaves("reorderPinnedThread", ...args);
          return actions.reorderPinnedThread(...args);
        },
        reorderActiveThread: (...args: Parameters<typeof actions.reorderActiveThread>) => {
          listSaves("reorderActiveThread", ...args);
          return actions.reorderActiveThread(...args);
        },
        pinThread: (...args: Parameters<typeof actions.pinThread>) => {
          listSaves("pinThread", ...args);
          return actions.pinThread(...args);
        },
      };
    },
  };
});
vi.mock("../../../hooks/useHandleNewThread", { spy: true });
vi.mock("../../../hooks/useThreadRouteTarget", { spy: true });
vi.mock("../../../localApi", { spy: true });
vi.mock(import("../../../state/server"), async (original) => {
  const { Atom: OwnAtom } = await import("effect/reactivity");
  const { compileResolvedKeybindingsConfig } = await import("@t3tools/shared/keybindings");
  const keybindings = compileResolvedKeybindingsConfig([
    { key: "mod+1", command: "thread.jump.1" },
    { key: "mod+2", command: "thread.jump.2" },
    { key: "mod+3", command: "thread.jump.3" },
    { key: "mod+4", command: "thread.jump.4" },
    { key: "mod+5", command: "thread.jump.5" },
  ]);
  return { ...(await original()), primaryServerKeybindingsAtom: OwnAtom.make(keybindings) };
});
// Claude on the machine, so a row can show its provider's logo (a test id stands for the drawing).
vi.mock(import("../../../state/presentation"), async (original) => {
  const { Atom: OwnAtom } = await import("effect/reactivity");
  const actual = await original();
  const claude = { instanceId: "claudeAgent", driver: "claudeAgent", enabled: true, models: [] };
  const config = { environment: { capabilities: {} } };
  return {
    ...actual,
    environmentPresentations: {
      ...actual.environmentPresentations,
      serverConfigsAtom: OwnAtom.make(new Map([["local", config]])) as never,
      providersByEnvironmentAtom: OwnAtom.make(new Map([["local", [claude]]])) as never,
    },
  };
});
vi.mock(import("../../chat/ProviderInstanceIcon"), async (original) => ({
  ...(await original()),
  ProviderInstanceIcon: (() => <i data-testid="provider-logo" />) as never,
}));
vi.mock("../../../commandPaletteBus", () => ({
  openCommandPalette: vi.fn(),
  isCommandPaletteOpen: () => false,
}));
vi.mock("../../sidebar/SidebarChrome", () => ({
  SidebarChromeHeader: () => null,
  SidebarChromeFooter: () => null,
}));

const webProject: Project = {
  id: web,
  environmentId: local,
  title: "web",
  workspaceRoot: "/projects/web",
  repositoryIdentity: null,
  defaultModelSelection: null,
  createdAt: "2026-01-01T00:00:00.000Z",
  updatedAt: "2026-01-01T00:00:00.000Z",
  scripts: [],
};

const thread = (id: string, changes: Record<string, unknown> = {}): EnvironmentThreadShell =>
  makeThreadFixture({
    environmentId: local,
    id: ThreadId.make(id),
    projectId: web,
    title: `Thread ${id}`,
    ...changes,
  });

const keyOf = (shell: EnvironmentThreadShell) =>
  scopedThreadKey(scopeThreadRef(shell.environmentId, shell.id));

/** The real sidebar with calm on; `worker` (no role) is the open thread, so it stays listed. */
async function renderCalmSidebar(
  threads: ReadonlyArray<EnvironmentThreadShell>,
  over: {
    readonly settings?: Partial<ClientSettings>;
    readonly projects?: ReadonlyArray<Project>;
  } = {},
) {
  const stack = new DisposableStack();
  const previousSettings = getClientSettings();
  stack.defer(() => __setClientSettingsForTests(previousSettings));
  __setClientSettingsForTests({
    ...DEFAULT_CLIENT_SETTINGS,
    calmSidebarEnabled: true,
    ...over.settings,
  });
  localStorage.removeItem(CALM_OTHER_EXPANDED_KEY);
  const platform = vi.spyOn(navigator, "platform", "get").mockReturnValue("Linux x86_64");
  stack.defer(() => platform.mockRestore());
  const show = vi.fn().mockResolvedValue(null);
  vi.mocked(readLocalApi).mockReturnValue({ contextMenu: { show } } as unknown as LocalApi);
  vi.mocked(useProjects).mockReturnValue([...(over.projects ?? [webProject])]);
  vi.mocked(useQuietThreadShells).mockReturnValue([...threads]);
  vi.mocked(useServerConfigs).mockReturnValue(
    new Map([
      [
        local,
        {
          environment: { capabilities: {} },
          scratchWorkspaceRoot: null,
          shellThreadFamilies: false,
        } as unknown as EnvironmentServerConfig,
      ],
    ]),
  );
  const routeRef = scopeThreadRef(local, ThreadId.make("worker"));
  vi.mocked(useThreadRouteTarget).mockReturnValue({ kind: "server", threadRef: routeRef });
  vi.mocked(useHandleNewThread).mockReturnValue({
    activeDraftThread: null,
    activeThread: null,
    defaultProjectRef: scopeProjectRef(local, web),
    defaultProjectFallbackReady: true,
    handleNewThread: vi.fn().mockResolvedValue(null),
    routeDraftId: null,
    routeThreadRef: routeRef,
  });
  const selection = useThreadSelectionStore.getState();
  selection.clearSelection();
  stack.defer(() => useThreadSelectionStore.getState().clearSelection());
  const screen = await render(
    <SidebarProvider>
      <Sidebar routeReveal={{ observedKey: null, pendingKey: null }} />
    </SidebarProvider>,
  );
  stack.defer(() => void screen[Symbol.asyncDispose]());
  return { screen, show, [Symbol.asyncDispose]: async () => stack.dispose() };
}

const ASSISTANT = thread("assistant");
const LEAD = thread("lead");
const WORKER = thread("worker");
const FOLDED = thread("folded");

/**
 * Each row that shows a jump hint, top to bottom, as its `data-sidebar-row` id and hint text.
 * Read while Ctrl is held.
 */
const jumpRows = (container: HTMLElement) =>
  [...container.querySelectorAll<HTMLElement>("[data-jump-hint]")].map((hint) => ({
    row: hint.closest<HTMLElement>("[data-sidebar-row]")?.dataset.sidebarRow ?? "",
    hint: hint.textContent ?? "",
  }));

/**
 * Empties the draft store for one test and puts back what was there on dispose. The store
 * persists to localStorage, which every browser test file shares, so it can start with a draft
 * another file left behind.
 */
function emptyDraftStore(): Disposable {
  const initial = useComposerDraftStore.getState();
  localStorage.removeItem(COMPOSER_DRAFT_STORAGE_KEY);
  useComposerDraftStore.setState({
    draftsByThreadKey: {},
    draftThreadsByThreadKey: {},
    logicalProjectDraftThreadKeyByLogicalProjectKey: {},
  });
  return { [Symbol.dispose]: () => useComposerDraftStore.setState(initial, true) };
}

const OWN_DRAFT = DraftId.make("unsent-draft");

/** Adds the test's own draft to `web`, dated before any real-time draft. */
function addOwnDraft() {
  const store = useComposerDraftStore.getState();
  store.setProjectDraftThreadId(scopeProjectRef(local, web), OWN_DRAFT, {
    threadId: ThreadId.make("unsent-draft-thread"),
    createdAt: "2026-01-02T00:00:00.000Z",
  });
  store.setPrompt(OWN_DRAFT, "Unsent prompt");
}

/** Holds Ctrl and checks the draft and the role rows hold back-to-back jump numbers, in that order. */
async function expectRoleRowsNumberedAfterDraft(screen: { container: HTMLElement }) {
  await userEvent.keyboard("{Control>}");
  const own = [`draft:${OWN_DRAFT}`, keyOf(ASSISTANT), keyOf(LEAD), keyOf(WORKER)];
  // Only this test's rows, in drawn order: a draft another test left behind may sit above them.
  const ownRows = () => jumpRows(screen.container).filter(({ row }) => own.includes(row));
  await vi.waitFor(() => expect(ownRows().map(({ row }) => row)).toEqual(own));
  const first = Number(ownRows()[0]?.hint.replace("Ctrl+", ""));
  expect(ownRows().map(({ hint }) => hint)).toEqual(own.map((_, i) => `Ctrl+${first + i}`));
  await userEvent.keyboard("{/Control}");
}

describe("calm role rows in the sidebar's own order", () => {
  it("role rows take the jump numbers after the draft rows, in the order they are drawn", async () => {
    using _drafts = emptyDraftStore();
    addOwnDraft();
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER, FOLDED]);
    const { screen } = sidebar;
    await expect.element(screen.getByText("Thread assistant").first()).toBeInTheDocument();
    // The folded thread is under the closed Other threads group, so it has no row.
    expect(screen.container.textContent).not.toContain("Thread folded");
    // Drawn top to bottom: the draft, the assistant, the orchestrator, the open thread.
    await expectRoleRowsNumberedAfterDraft(screen);
    await userEvent.keyboard("{Control>}");
    // With no other drafts, the test's own draft is the first jump row.
    await vi.waitFor(() =>
      expect(jumpRows(screen.container)[0]).toEqual({ row: `draft:${OWN_DRAFT}`, hint: "Ctrl+1" }),
    );
    await userEvent.keyboard("{/Control}");
  });

  it("a newer draft left from elsewhere sits above, and the role rows still follow the draft", async () => {
    using _drafts = emptyDraftStore();
    // A draft newer than this test's own, like one another browser test file left in the shared store.
    const stray = DraftId.make("stray-draft");
    useComposerDraftStore.getState().setProjectDraftThreadId(scopeProjectRef(local, web), stray, {
      threadId: ThreadId.make("stray-draft-thread"),
      createdAt: "2099-01-01T00:00:00.000Z",
    });
    useComposerDraftStore.getState().setPrompt(stray, "Stray prompt");
    addOwnDraft();
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER]);
    const { screen } = sidebar;
    await expect.element(screen.getByText("Stray prompt")).toBeInTheDocument();
    await expectRoleRowsNumberedAfterDraft(screen);
  });

  it("shift-click from a role row selects every row between it and the clicked one", async () => {
    using _drafts = emptyDraftStore();
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER]);
    const { screen } = sidebar;
    await expect.element(screen.getByText("Thread assistant").first()).toBeInTheDocument();
    await userEvent.click(screen.getByText("Thread assistant").first(), { modifiers: ["Control"] });
    await userEvent.click(screen.getByText("Thread worker").first(), { modifiers: ["Shift"] });
    expect([...useThreadSelectionStore.getState().selectedThreadKeys].toSorted()).toEqual(
      [keyOf(ASSISTANT), keyOf(LEAD), keyOf(WORKER)].toSorted(),
    );
  });

  it("the bulk-selection menu counts a selected role row", async () => {
    using _drafts = emptyDraftStore();
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER]);
    const { screen, show } = sidebar;
    await expect.element(screen.getByText("Thread assistant").first()).toBeInTheDocument();
    const selection = useThreadSelectionStore.getState();
    selection.toggleThread(keyOf(ASSISTANT));
    selection.toggleThread(keyOf(WORKER));
    await userEvent.click(screen.getByText("Thread worker").first(), { button: "right" });
    await vi.waitFor(() => expect(show).toHaveBeenCalledTimes(1));
    const settle = show.mock.lastCall?.[0].find((item: { id: string }) => item.id === "settle");
    expect(settle?.label).toBe("Settle (2)");
  });

  // Fork issue 1597: the assistant's card started with its Scratch project and ended with Claude's
  // logo, so it read as a "No project" folder holding a working thread.
  it("a kept assistant that never ran is on top with its face, with no project and no provider logo", async () => {
    using _drafts = emptyDraftStore();
    const scratch = ProjectId.make("scratch");
    // As the keeper makes it: in Scratch, on Claude, with no run.
    const claude = { providerInstanceId: ProviderInstanceId.make("claudeAgent") };
    const made = thread("assistant", { projectId: scratch, ...claude });
    const worker = thread("worker", claude);
    await using sidebar = await renderCalmSidebar([worker, made], {
      settings: {
        calmSidebarEnabled: false,
        boringSidebarEnabled: true,
        boringSidebarMultilineRows: true,
      },
      // Its own folder: in web's, it would be grouped with web and its rows named "web".
      projects: [
        webProject,
        {
          ...webProject,
          id: scratch,
          title: "No project",
          workspaceRoot: "/scratch",
          isScratch: true,
        },
      ],
    });
    const { container } = sidebar.screen;
    const rowOf = (shell: EnvironmentThreadShell) =>
      container.querySelector<HTMLElement>(`[data-sidebar-row="${keyOf(shell)}"]`);
    await vi.waitFor(() => expect(rowOf(made)).not.toBeNull());
    const row = rowOf(made)!;
    const face = container.querySelector('[data-testid="fork-assistant-face"]')!;
    const logo = '[data-testid="provider-logo"]';
    const FOLLOWS = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(face.compareDocumentPosition(row) & FOLLOWS).toBe(FOLLOWS);
    expect(row.compareDocumentPosition(rowOf(worker)!) & FOLLOWS).toBe(FOLLOWS);
    expect(container.textContent).not.toContain("No project");
    expect(row.getAttribute("aria-label")).toBe("Thread assistant");
    // Another row on Claude still has the logo, so its absence here is the assistant's own look.
    expect(rowOf(worker)!.querySelector(logo)).not.toBeNull();
    expect(row.querySelector(logo)).toBeNull();
  });

  it("a settled role row's menu offers Un-settle, and a snoozed one's offers Wake", async () => {
    using _drafts = emptyDraftStore();
    const settledLead = thread("lead", {
      settledOverride: "settled",
      settledAt: "2026-01-01T00:00:00.000Z",
    });
    const snoozedAssistant = thread("assistant", {
      snoozedAt: "2026-01-01T00:00:00.000Z",
      snoozedUntil: "2099-01-01T00:00:00.000Z",
    });
    await using sidebar = await renderCalmSidebar([snoozedAssistant, settledLead, WORKER]);
    const { screen, show } = sidebar;
    await expect.element(screen.getByText("Thread lead").first()).toBeInTheDocument();
    const ids = () => (show.mock.lastCall?.[0] ?? []).map((item: { id: string }) => item.id);
    await userEvent.click(screen.getByText("Thread lead").first(), { button: "right" });
    await vi.waitFor(() => expect(show).toHaveBeenCalledTimes(1));
    expect(ids()).toContain("unsettle");
    expect(ids()).not.toContain("settle");
    await userEvent.click(screen.getByText("Thread assistant").first(), { button: "right" });
    await vi.waitFor(() => expect(show).toHaveBeenCalledTimes(2));
    expect(ids()).toContain("unsnooze");
    expect(ids()).not.toContain("snooze");
  });
});

const pointer = (type: string, x: number, y: number) =>
  new PointerEvent(type, {
    bubbles: true,
    cancelable: true,
    pointerId: 1,
    isPrimary: true,
    button: 0,
    buttons: type === "pointerup" ? 0 : 1,
    clientX: x,
    clientY: y,
  });

/**
 * Lets rows drag (the session may operate threads, `local` is connected) for one test. The
 * thread store holds `shells`, as it holds every listed thread in the app: the context ghost
 * reads the dragged row's title from it.
 */
function allowDrags(shells: ReadonlyArray<EnvironmentThreadShell>): Disposable {
  operate.granted = true;
  const connected = vi.mocked(useConnectedEnvironmentIds).mockReturnValue([local]);
  const byKey = new Map(shells.map((shell) => [keyOf(shell), shell] as const));
  const find = (ref: Parameters<typeof readThreadShell>[0]) =>
    byKey.get(scopedThreadKey(ref)) ?? null;
  const stored = vi.mocked(readThreadShell).mockImplementation(find);
  vi.mocked(moveThreadContextDrag).mockClear();
  vi.mocked(dropThreadContext).mockClear();
  listSaves.mockClear();
  return {
    [Symbol.dispose]: () => {
      operate.granted = false;
      connected.mockRestore();
      stored.mockRestore();
    },
  };
}

const OUTSIDE = { x: -100, y: 100 };

/**
 * Presses the row that shows `title`, moves past the drag distance and out of the list (left of
 * it), until the context ghost follows. The shift guard drops a press on a row that appeared in
 * the last 500 ms, so a press that did not take is released and tried again.
 */
async function dragOut(
  screen: { getByText: (text: string) => { first: () => { element: () => Element } } },
  title: string,
) {
  const row = screen.getByText(title).first().element();
  const bounds = row.getBoundingClientRect();
  await vi.waitFor(
    async () => {
      await act(() => {
        document.dispatchEvent(pointer("pointerup", OUTSIDE.x, OUTSIDE.y));
        row.dispatchEvent(pointer("pointerdown", bounds.x + 10, bounds.y + 5));
        document.dispatchEvent(pointer("pointermove", bounds.x + 10, bounds.y + 25));
        document.dispatchEvent(pointer("pointermove", OUTSIDE.x, OUTSIDE.y));
      });
      expect(moveThreadContextDrag).toHaveBeenCalled();
    },
    { timeout: 4000 },
  );
  return bounds;
}

describe("dragging a role row", () => {
  it("a role row drags out of the list to the composer as thread context, like other rows", async () => {
    using _drafts = emptyDraftStore();
    using _drags = allowDrags([ASSISTANT, LEAD, WORKER]);
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER]);
    const { screen } = sidebar;
    await expect.element(screen.getByText("Thread assistant").first()).toBeInTheDocument();
    using _release = {
      [Symbol.dispose]: () => document.dispatchEvent(pointer("pointerup", OUTSIDE.x, OUTSIDE.y)),
    };
    // Out of the list the context ghost follows the pointer with the row's title.
    await dragOut(screen, "Thread assistant");
    expect(moveThreadContextDrag).toHaveBeenLastCalledWith(OUTSIDE, {
      title: "Thread assistant",
      count: 1,
    });
    await act(() => document.dispatchEvent(pointer("pointerup", OUTSIDE.x, OUTSIDE.y)));
    await vi.waitFor(() =>
      expect(dropThreadContext).toHaveBeenCalledWith(OUTSIDE, [
        scopeThreadRef(local, ASSISTANT.id),
      ]),
    );
  });

  it("inside the list a role row keeps its place: it drops nowhere, as a folder row", async () => {
    using _drafts = emptyDraftStore();
    using _drags = allowDrags([ASSISTANT, LEAD, WORKER]);
    await using sidebar = await renderCalmSidebar([ASSISTANT, LEAD, WORKER]);
    const { screen } = sidebar;
    await expect.element(screen.getByText("Thread lead").first()).toBeInTheDocument();
    using _release = {
      [Symbol.dispose]: () => document.dispatchEvent(pointer("pointerup", OUTSIDE.x, OUTSIDE.y)),
    };
    // The press started a drag: out of the list the row is picked up for the composer...
    const bounds = await dragOut(screen, "Thread lead");
    // The row's sortable root, which a drag in the list moves with the pointer.
    const item = () =>
      screen.container.querySelector<HTMLElement>(`[data-thread-item="${keyOf(LEAD)}"]`);
    // ...and back inside the list it does not follow the pointer or lift, so nothing drops there.
    await act(() => document.dispatchEvent(pointer("pointermove", bounds.x + 10, bounds.y + 60)));
    await act(() => document.dispatchEvent(pointer("pointermove", bounds.x + 10, bounds.y + 70)));
    await vi.waitFor(() => {
      expect(item()?.style.transform ?? "").toBe("");
      expect(item()?.className).not.toContain("z-20");
    });
    await act(() => document.dispatchEvent(pointer("pointerup", bounds.x + 10, bounds.y + 60)));
    expect(dropThreadContext).not.toHaveBeenCalled();
    // Nor is the drop saved as a reorder or a pin.
    expect(listSaves).not.toHaveBeenCalled();
  });
});
