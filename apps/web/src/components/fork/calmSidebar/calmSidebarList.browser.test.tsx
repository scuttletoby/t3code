// Fork (calm sidebar): the calm view's role rows act like the list's other rows in the
// real sidebar: jump numbers in drawn order, shift-click ranges, the bulk-selection menu and the
// menu's Un-settle / Wake. Each test names the question it answers.
import type { EnvironmentServerConfig } from "@t3tools/client-runtime/connection";
import {
  scopedThreadKey,
  scopeProjectRef,
  scopeThreadRef,
} from "@t3tools/client-runtime/environment";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import {
  DEFAULT_CLIENT_SETTINGS,
  EnvironmentId,
  type LocalApi,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import { describe, expect, it, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import { render } from "../../../../test/render";
import {
  COMPOSER_DRAFT_STORAGE_KEY,
  DraftId,
  useComposerDraftStore,
} from "../../../composerDraftStore";
import { useHandleNewThread } from "../../../hooks/useHandleNewThread";
import { __setClientSettingsForTests, getClientSettings } from "../../../hooks/useSettings";
import { useThreadRouteTarget } from "../../../hooks/useThreadRouteTarget";
import { readLocalApi } from "../../../localApi";
import { useProjects, useQuietThreadShells, useServerConfigs } from "../../../state/entities";
import { makeThreadFixture } from "../../../test-fixtures";
import { useThreadSelectionStore } from "../../../threadSelectionStore";
import type { Project } from "../../../types";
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
}));
vi.mock("../../../state/entities", { spy: true });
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
async function renderCalmSidebar(threads: ReadonlyArray<EnvironmentThreadShell>) {
  const stack = new DisposableStack();
  const previousSettings = getClientSettings();
  stack.defer(() => __setClientSettingsForTests(previousSettings));
  __setClientSettingsForTests({ ...DEFAULT_CLIENT_SETTINGS, calmSidebarEnabled: true });
  localStorage.removeItem(CALM_OTHER_EXPANDED_KEY);
  const platform = vi.spyOn(navigator, "platform", "get").mockReturnValue("Linux x86_64");
  stack.defer(() => platform.mockRestore());
  const show = vi.fn().mockResolvedValue(null);
  vi.mocked(readLocalApi).mockReturnValue({ contextMenu: { show } } as unknown as LocalApi);
  vi.mocked(useProjects).mockReturnValue([webProject]);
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
