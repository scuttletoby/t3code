// The owner answers a task's secret or link card in the parent thread: does the
// banner hold the task's own card, bound to the task's machine, only when this app is connected to
// that machine? The server read, the task's thread and upstream's two cards are stubbed.
import type { MirrorEntry, PromptMirror, ScopedThreadRef } from "@t3tools/contracts";
import { describe, expect, it, vi } from "vite-plus/test";

import "~/index.css";
import { render } from "../../../../test/render";
import { ComposerBannerStack } from "../../chat/ComposerBannerStack";

const state = vi.hoisted(() => ({
  mirror: null as PromptMirror | null,
  connected: [] as string[],
  childItems: [] as unknown[],
  childRefs: [] as unknown[],
}));

vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useQuietThreadShell: (() => ({ updatedAt: "2026-11-30T10:00:00.000Z" })) as never,
  useQuietThreadProjection: ((ref: ScopedThreadRef | null) => {
    state.childRefs.push(ref);
    return ref === null ? null : { projection: { visibleTurnItems: state.childItems } };
  }) as never,
}));
vi.mock(import("../../../state/environments"), async (original) => ({
  ...(await original()),
  useConnectedEnvironmentIds: (() => state.connected) as never,
}));
vi.mock(import("./promptMirrorApi"), () => ({
  readPromptMirror: (() =>
    Promise.resolve(
      state.mirror === null ? { type: "failed" } : { type: "read", mirror: state.mirror },
    )) as never,
}));
const card =
  (name: string) =>
  (props: { environmentId: string; item: { id: string }; visibility: string }) => (
    <div data-testid={name}>
      {name} {props.environmentId} {props.item.id} {props.visibility}
    </div>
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

  it("a task on a machine this app is not connected to keeps the text and holds no card", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a"];
    state.childItems = [visible({ id: "s-1", type: "secret_request", secretStatus: "pending" })];
    state.childRefs = [];
    await using screen = await render(<Banners />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    expect(screen.container.querySelector("[data-testid=secret-card]")).toBeNull();
    // The task's thread on that machine is not read either.
    expect(state.childRefs).toEqual([]);
  });

  it("a card not in the task's thread as loaded shows the banner alone", async () => {
    state.mirror = mirrorOf(secret);
    state.connected = ["env-a", "env-b"];
    state.childItems = [visible({ id: "other", type: "secret_request", secretStatus: "pending" })];
    await using screen = await render(<Banners />, { router: false });
    await expect.element(screen.getByText(TITLE)).toBeVisible();
    expect(screen.container.querySelector("[data-testid=secret-card]")).toBeNull();
  });
});
