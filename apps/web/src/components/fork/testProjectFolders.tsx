import { createMemoryHistory } from "@tanstack/react-router";
import { scopeProjectRef } from "@t3tools/client-runtime/environment";
import { WS_METHODS } from "@t3tools/contracts";
import { DEFAULT_CLIENT_SETTINGS } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import { expect, it, vi } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import { AppRoot } from "~/AppRoot";
// The draft route loads ChatView lazily; importing it here keeps its first transform out of the test's timeout.
import "~/components/ChatView";
import { DraftId, useComposerDraftStore } from "~/composerDraftStore";
import { __setClientSettingsForTests } from "~/hooks/useSettings";
import { getRouter } from "~/router";
import {
  ENVIRONMENT_ID,
  PROJECT_ID,
  answerRpc,
  dispatchedCommands,
  threadWithHistory,
  installFakeEnvironment,
} from "../../../test/fakeEnvironment";
import { render } from "../../../test/render";

export function testProjectFolders() {
  it.each(["saved", "draft"])(
    "edits only the active project from a %s composer without sending",
    async (kind) => {
      await import("~/index.css");
      const thread = threadWithHistory("chat-folders", 1);
      using _environment = installFakeEnvironment([thread], { acceptCommands: true });
      const folder = { path: "/workspace/docs", name: "docs" };
      let tracked = false;
      using _list = answerRpc(WS_METHODS.workspaceListFolders, () =>
        Effect.succeed({ folders: tracked ? [{ ...folder, state: "plain" }] : [] }),
      );
      using _scan = answerRpc(WS_METHODS.workspaceScanFolders, () =>
        Effect.succeed({ folders: [] }),
      );
      using _browse = answerRpc(WS_METHODS.filesystemBrowse, () =>
        Effect.succeed({ parentPath: "/workspace", entries: [] }),
      );
      const mutate = vi.fn((input: { trackFolders?: unknown }) => {
        tracked = input.trackFolders !== undefined;
        return Effect.succeed({
          id: PROJECT_ID,
          title: "render",
          workspaceRoot: "/workspace/render",
          defaultModelSelection: null,
          scripts: [],
          createdAt: "2026-03-17T19:12:28.000Z",
          updatedAt: "2026-03-17T19:12:28.000Z",
          deletedAt: null,
          trackedFolders: tracked ? [folder] : [],
        });
      });
      using _update = answerRpc(WS_METHODS.projectsMutate, mutate);
      __setClientSettingsForTests({
        ...DEFAULT_CLIENT_SETTINGS,
        onboardingCompletedAt: "2026-01-01T00:00:00.000Z",
      });
      const draft = DraftId.make("folder-browser");
      useComposerDraftStore
        .getState()
        .setProjectDraftThreadId(scopeProjectRef(ENVIRONMENT_ID, PROJECT_ID), draft);
      const path = kind === "draft" ? `/draft/${draft}` : `/${ENVIRONMENT_ID}/${thread.id}`;
      const router = getRouter(createMemoryHistory({ initialEntries: [path] }));
      await router.load();
      await page.viewport(kind === "draft" ? 390 : 1360, 850);
      const container = document.createElement("div");
      container.id = "root";
      await using _app = await render(<AppRoot router={router} />, { router: false, container });
      const editor = page.getByTestId("composer-editor");
      await userEvent.click(editor);
      await userEvent.keyboard("keep my draft");
      await page.getByRole("button", { name: "Project folders" }).click();
      await expect
        .element(
          page.getByText(
            "Changes apply to all threads in this project. Agents may also access other folders.",
          ),
        )
        .toBeVisible();
      await page.getByRole("button", { name: "Add folder" }).click();
      await page.getByRole("textbox", { name: "Folder path" }).fill("/workspace/docs");
      await userEvent.keyboard("{Enter}");
      await vi.waitFor(() =>
        expect(mutate).toHaveBeenCalledWith(
          expect.objectContaining({
            type: "project.update",
            projectId: PROJECT_ID,
            trackFolders: [{ path: "/workspace/docs", name: "docs" }],
          }),
        ),
      );
      const remove = page.getByRole("button", { name: "Remove docs from the project" });
      await remove.click();
      await expect.element(remove).not.toBeInTheDocument();
      expect(mutate).toHaveBeenLastCalledWith(
        expect.objectContaining({
          projectId: PROJECT_ID,
          untrackFolders: [folder.path],
        }),
      );
      expect(dispatchedCommands().filter((command) => command.type !== "thread.visit")).toEqual([]);
      await expect.element(editor).toHaveTextContent("keep my draft");
    },
  );
}
