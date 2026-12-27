// Fork: a files viewer tab for a chat file link naming another environment needs no workspace here,
// and "Copy path" copies the file's path on that environment.
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { type EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";
import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useClosedViewStore } from "./closedViewStore";
import { environmentFileTabCopyPath, isEnvironmentFileTab } from "./forkEnvironmentFileSurface";
import { __setClientSettingsForTests } from "./hooks/useSettings";
import { resetPreviewStateForTests } from "./previewStateStore";
import { reopenClosedView } from "./reopenClosedView";
import { selectThreadRightPanelState, useRightPanelStore } from "./rightPanelStore";

const ref = scopeThreadRef("env-here" as EnvironmentId, ThreadId.make("thread-1"));
const LOG = "/t3-environment/env-there/srv/app.log";

const surfacesOf = () =>
  selectThreadRightPanelState(useRightPanelStore.getState().byThreadKey, ref).surfaces;

beforeEach(() => {
  __setClientSettingsForTests(DEFAULT_CLIENT_SETTINGS);
  resetPreviewStateForTests();
  useClosedViewStore.setState({ entries: [] });
  useRightPanelStore.setState({
    byThreadKey: {},
    threadPanelVisibilityByThreadKey: {},
    userActionRevisionByThreadKey: {},
    closeRevisionByThreadKey: {},
  });
});

describe("a files viewer tab for a file on another environment", () => {
  it("stays when the thread's project is not loaded or is gone; workspace file tabs still go", () => {
    const panels = useRightPanelStore.getState();
    panels.openFile(ref, "src/app.ts");
    panels.openFile(ref, LOG, 42);

    panels.reconcileFileSurfaces(ref, false);

    const surfaces = surfacesOf();
    expect(surfaces.map((surface) => surface.id)).toEqual([`file:${LOG}`]);
    expect(surfaces[0]).toMatchObject({ kind: "file", relativePath: LOG, revealLine: 42 });
    const state = selectThreadRightPanelState(useRightPanelStore.getState().byThreadKey, ref);
    expect(state.isOpen).toBe(true);
    expect(state.activeSurfaceId).toBe(`file:${LOG}`);
  });

  it("reopens after it was closed, though the thread's project is not available", async () => {
    const panels = useRightPanelStore.getState();
    panels.openFile(ref, LOG, 42);
    const [surface] = surfacesOf();
    panels.closeSurface(ref, surface!.id);
    expect(surfacesOf()).toEqual([]);

    const reopened = await reopenClosedView(
      { kind: "panel-tab", threadRef: ref, surface: surface as never },
      { openPreview: vi.fn(), workspaceAvailable: false },
    );

    expect(reopened).toBe(true);
    expect(surfacesOf()).toEqual([
      expect.objectContaining({ id: `file:${LOG}`, relativePath: LOG, revealLine: 42 }),
    ]);
  });

  it("is told from workspace file tabs, folders and attachments", () => {
    const file = (relativePath: string) => ({
      id: `file:${relativePath}` as const,
      kind: "file" as const,
      relativePath,
      revealLine: null,
      revealRequestId: 1,
    });
    expect(isEnvironmentFileTab(file(LOG))).toBe(true);
    expect(isEnvironmentFileTab(file("/srv/app.log"))).toBe(false);
    expect(isEnvironmentFileTab(file("src/app.ts"))).toBe(false);
    expect(isEnvironmentFileTab({ id: "files", kind: "files" })).toBe(false);
    expect(
      isEnvironmentFileTab({
        ...file(LOG),
        id: "attachment:a",
        attachment: {
          type: "file",
          id: "a",
          name: "a",
          mimeType: "text/plain",
          sizeBytes: 1,
        } as never,
      }),
    ).toBe(false);
  });
});

describe("environmentFileTabCopyPath", () => {
  it("copies the file's path on its environment, not the link path", () => {
    expect(environmentFileTabCopyPath(LOG)).toBe("/srv/app.log");
    expect(environmentFileTabCopyPath("/t3-environment/env-there/C:/Users/a/notes.txt")).toBe(
      "C:/Users/a/notes.txt",
    );
  });

  it("leaves every other path, and a link's home-folder path, as it was", () => {
    expect(environmentFileTabCopyPath("src/app.ts")).toBe("src/app.ts");
    expect(environmentFileTabCopyPath("/srv/app.log")).toBe("/srv/app.log");
    expect(environmentFileTabCopyPath("/t3-environment/env-there/~/notes.txt")).toBe(
      "/t3-environment/env-there/~/notes.txt",
    );
  });
});
