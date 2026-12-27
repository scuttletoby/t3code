// A view whose search input is disabled (file search with no project) still claims focus when it
// replaces another (CommandPaletteContent.tsx). Left on the body, the dialog refocuses its popup a
// frame later and takes focus from the root search the person stepped back to.
import { expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import { act, fakeTimers, render } from "../../../test/render";
import { openCommandPalette } from "../../commandPaletteBus";
import { dispatchCommandPalette, useCommandPaletteStore } from "../../commandPaletteStore";
import { CommandPalette } from "../CommandPaletteHost";

it("keeps focus in the root search after a quick step back from a file search with no project", async () => {
  // Fake frames from the first render on: Base UI runs every frame through one shared queue,
  // so a real frame already pending would also run the frames this test means to hold.
  using _frames = fakeTimers();
  useCommandPaletteStore.setState(useCommandPaletteStore.getInitialState(), true);
  await using _screen = await render(<CommandPalette>{null}</CommandPalette>);

  openCommandPalette({});
  const palette = page.getByTestId("command-palette");
  const rootInput = page.getByPlaceholder("Search commands, projects, and threads...");
  await act(() => vi.advanceTimersToNextFrame());
  await expect.element(rootInput).toHaveFocus();

  await act(() => {
    dispatchCommandPalette({
      _tag: "OpenChildSearch",
      mode: "files",
      context: { query: "", linkedThreadSearch: null },
    });
  });
  await expect.element(palette).toHaveAttribute("data-palette-mode", "files");
  await expect.element(page.getByPlaceholder("Search files…")).toBeDisabled();
  await expect.element(palette).toHaveFocus();

  // Stepping back before the next frame, as a quick Escape on a slow machine does.
  await act(() => {
    dispatchCommandPalette({ _tag: "BackToCommand" });
  });
  await expect.element(palette).toHaveAttribute("data-palette-mode", "command");
  await expect.element(rootInput).toHaveFocus();

  await act(() => vi.advanceTimersToNextFrame());
  await expect.element(rootInput).toHaveFocus();
});
