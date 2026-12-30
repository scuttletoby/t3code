// Answering a task's secret or link card in the parent: does the banner hold the task's own card,
// bound to the task's machine, only when this app is connected to it? Does saving stay in the card
// (never submitting the composer around it), and is the machine named as this app names it?
// The server read, the task's thread, the machine names and upstream's two cards are stubbed.
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { MirrorEntry, PromptMirror } from "@t3tools/contracts/settings";
import * as Atom from "effect/reactivity/Atom";
import { describe, expect, it, onTestFinished, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { ComposerBannerStack } from "../../chat/ComposerBannerStack";

const state = vi.hoisted(() => ({
  mirror: null as PromptMirror | null,
  connected: [] as string[],
  childItems: [] as unknown[],
  childRefs: [] as unknown[],
  /** This app's own names for its machines, by environment id. */
  names: { "env-b": "Studio" } as Record<string, string>,
  saved: vi.fn(),
}));

vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useQuietThreadShell: (() => ({ updatedAt: "2026-11-30T10:00:00.000Z" })) as never,
  useQuietThreadProjection: ((ref: ScopedThreadRef | null) => {
    state.childRefs.push(ref);
    return ref === null ? null : { projection: { visibleTurnItems: state.childItems } };
  }) as never,
  useChildThreadInputs: (() => []) as never,
}));
const NO_RUN_STOP = Atom.make(null);
vi.mock(import("../../../state/threads"), async (original) => {
  const threads = await original();
  return {
    ...threads,
    environmentThreadDetails: {
      ...threads.environmentThreadDetails,
      runStopAtom: (() => NO_RUN_STOP) as never,
    },
  };
});
vi.mock(import("../../../state/environments"), async (original) => ({
  ...(await original()),
  useConnectedEnvironmentIds: (() => state.connected) as never,
  useEnvironment: ((id: string | null) =>
    id !== null && state.names[id] !== undefined ? { label: state.names[id] } : null) as never,
}));
vi.mock(import("./promptMirrorApi"), () => ({
  readPromptMirror: (() =>
    Promise.resolve(
      state.mirror === null ? { type: "failed" } : { type: "read", mirror: state.mirror },
    )) as never,
}));
// Like upstream's cards: a form of its own that keeps its submit from the page.
const card =
  (name: string) =>
  (props: { environmentId: string; item: { id: string }; visibility: string }) => (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        state.saved();
      }}
    >
      <div data-testid={name}>
        {name} {props.environmentId} {props.item.id} {props.visibility}
      </div>
      <input aria-label="secret" type="password" />
      <button type="submit">Save securely</button>
    </form>
  );
vi.mock(import("../../chat/SecretRequestCard"), () => ({
  SecretRequestCard: card("secret-card") as never,
}));
vi.mock(import("../../chat/LinkRequestCard"), () => ({
  LinkRequestCard: card("link-card") as never,
}));

const { useForkPromptMirrorItems } = await import("./useForkPromptMirrorItems");

const REF = { environmentId: "env-a", threadId: "thread-parent" } as unknown as ScopedThreadRef;

const secret = {
  taskId: "task-1",
  task: "fix the login test",
  machine: { environmentId: "env-b", label: "Build box" },
  childThreadId: "thread-child",
  promptId: "s-1",
  kind: "secret",
  label: "GitHub token",
  status: "open",
  reason: null,
} as unknown as MirrorEntry;

const TITLE = "Task “fix the login test” on Build box waits on a secret: GitHub token";

const visible = (item: Record<string, unknown>) => ({
  position: 0,
  visibility: "local",
  sourceThreadId: "thread-child",
  sourceItemId: item.id,
  item,
});

const mirrorOf = (...entries: MirrorEntry[]) =>
  ({ threadId: "thread-parent", entries }) as unknown as PromptMirror;

function Banners() {
  return <ComposerBannerStack items={useForkPromptMirrorItems(REF)} />;
}

/** The banner hides its detail line in a narrow column (the test page is phone-wide), so: a wide one. */
function wideColumn() {
  const column = document.createElement("div");
  column.style.width = "720px";
  return column;
}

const straightTo = (machine: string) =>
  `Only you can answer it, here or in the task's own thread. It goes from this app straight to ${machine}, never through the agents. Never paste the value in chat.`;

describe("answering a task's secret or link card in the parent", () => {
  it("holds the task's own secret card, read from and bound to the task's machine", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    state.childRefs = [];
    await using screen = await render(<Banners />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    await expect
      .element(screen.getByTestId("secret-card"))
      .toHaveTextContent("secret-card env-b s-1 local");
    expect(state.childRefs).toContainEqual({ environmentId: "env-b", threadId: "thread-child" });
  });

  it("a link card of a task on this machine holds upstream's link card for this machine", async () => {
    state.mirror = mirrorOf({
      ...secret,
      machine: null,
      kind: "pairing",
      promptId: "p-1",
      label: "Pair Build box",
    } as MirrorEntry);
    state.connected = ["env-a"];
    state.childItems = [visible({ id: "p-1", type: "link_request", linkStatus: "pending" })];
    await using screen = await render(<Banners />, { router: false });
    await expect
      .element(screen.getByTestId("link-card"))
      .toHaveTextContent("link-card env-a p-1 local");
  });

  it("a disconnected machine has no secret banner or card until it reconnects", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    state.childRefs = [];
    await using screen = await render(<Banners />, { router: false });
    expect(screen.getByText(TITLE).elements()).toHaveLength(0);
    expect(state.childRefs).toEqual([]);
    state.connected = ["env-a", "env-b"];
    await screen.rerender(<Banners />);
    await expect.element(screen.getByTestId("secret-card")).toBeVisible();
  });

  it("a card not in the task's thread as loaded shows the banner alone", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "other", type: "secret_request", secretStatus: "pending" })];
    await using screen = await render(<Banners />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    expect(screen.container.querySelector("[data-testid=secret-card]")).toBeNull();
  });

  it("saving the card does not submit the composer's form around the banner", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    state.saved.mockClear();
    const composerSubmit = vi.fn((event: { preventDefault: () => void }) => event.preventDefault());
    // Chromium stops a nested form's submit at the form around it, before React's root sees it:
    // then no React handler runs and the browser submits for real, reloading the test page.
    // Keep the page, so the counts below name that failure.
    const keepPage = (event: Event) => event.preventDefault();
    document.addEventListener("submit", keepPage, true);
    onTestFinished(() => document.removeEventListener("submit", keepPage, true));
    await using screen = await render(
      <form onSubmit={composerSubmit}>
        <Banners />
      </form>,
      { router: false },
    );
    await screen.getByRole("button", { name: "Save securely" }).click();
    expect(state.saved).toHaveBeenCalledTimes(1);
    // Enter in the card's field submits the card too, never the composer.
    await screen.getByLabelText("secret").fill("value");
    await userEvent.keyboard("{Enter}");
    expect(state.saved).toHaveBeenCalledTimes(2);
    expect(composerSubmit).not.toHaveBeenCalled();
  });

  it("says the value goes to the machine as this app names it, not as the parent's server does", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    await using screen = await render(<Banners />, { router: false, container: wideColumn() });
    await expect.element(screen.getByText(straightTo("Studio"))).toBeVisible();
    expect(screen.container.textContent).not.toContain("straight to Build box");
  });

  it("names the machine by its id when this app has no name for it", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    state.names = {};
    try {
      await using screen = await render(<Banners />, { router: false, container: wideColumn() });
      await expect.element(screen.getByText(straightTo("env-b"))).toBeVisible();
    } finally {
      state.names = { "env-b": "Studio" };
    }
  });
});
