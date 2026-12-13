// Fork: "Copy path" on a files viewer tab for a file on another environment copies the file's path
// on that environment. Goes through upstream's handler, so it fails if the fork line that
// calls environmentFileTabCopyPath is dropped.
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { useRightPanelActions } from "./useRightPanelActions";

type Input = Parameters<typeof useRightPanelActions>[0];

function copyHandler(input: Partial<Input>): (relativePath: string) => void {
  let actions: ReturnType<typeof useRightPanelActions> | null = null;
  function Probe() {
    actions = useRightPanelActions({
      activeThreadRef: null,
      activeProject: null,
      activeRightPanelSurface: null,
      activePreviewState: { sessions: {} } as unknown as Input["activePreviewState"],
      serverSettings: null,
      pullRequestPanelTarget: null,
      threadPanelPresentation: "inline" as Input["threadPanelPresentation"],
      isServerThread: true,
      embedded: true,
      diffAvailable: false,
      browserAvailable: false,
      canOperatePreview: false,
      diffOpen: false,
      previewPanelOpen: false,
      rightPanelOpen: false,
      canMaximizeRightPanel: false,
      rightPanelMaximized: false,
      supportsPullRequests: false,
      pullRequestsSurfaceAvailable: false,
      subagentsSurfaceAvailable: false,
      gitCwd: null,
      activeProjectCwd: null,
      onDiffPanelOpen: undefined,
      ...input,
    });
    return null;
  }
  renderToStaticMarkup(<Probe />);
  if (actions === null) throw new Error("hook did not run");
  return (actions as ReturnType<typeof useRightPanelActions>).copyRightPanelFilePathStable;
}

function stubClipboard() {
  const writeText = vi.fn((_text: string) => Promise.resolve());
  vi.stubGlobal("window", {});
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  return writeText;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Copy path on a right panel files tab", () => {
  it("copies the file's path on its environment for an environment link tab", () => {
    const writeText = stubClipboard();
    copyHandler({ gitCwd: "/home/me/project" })("/t3-environment/env-there/srv/app.log");
    expect(writeText).toHaveBeenCalledWith("/srv/app.log");
  });

  it("copies a workspace tab's path as upstream does", () => {
    const writeText = stubClipboard();
    copyHandler({ gitCwd: "/home/me/project" })("src/app.ts");
    expect(writeText).toHaveBeenCalledWith("/home/me/project/src/app.ts");
  });
});
