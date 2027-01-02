import { describe, expect, it, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { TYPOGRAPHY_ADVANCED_STORAGE_KEY } from "../../../appearanceFonts";
import { removeLocalStorageItem } from "../../../hooks/useLocalStorage";
import { SettingsScopeProvider } from "../SettingsScopeContext";
import { SettingsPageContainer } from "../settingsLayout";
import { TypographySection } from "../TypographySettings";

describe("TypographySection search reveal (fork)", () => {
  it("reveals terminal font from a search jump without persisting separate fonts until edited", async () => {
    removeLocalStorageItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY);
    try {
      await using screen = await render(
        <SettingsScopeProvider search={{}} deviceOnly onChange={() => undefined}>
          <SettingsPageContainer>
            <TypographySection />
          </SettingsPageContainer>
        </SettingsScopeProvider>,
        { router: "/settings/appearance#terminal-font" },
      );

      // Terminal font row is mounted and focused, while Separate fonts stays off in storage.
      const terminalInput = screen.getByRole("textbox", { name: "Terminal font family" });
      await expect.element(terminalInput).toBeVisible();
      await vi.waitFor(() => {
        expect(document.activeElement?.id).toBe("terminal-font");
      });
      expect(window.localStorage.getItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY)).toBeNull();

      // Only an actual edit enables Separate fonts so the terminal uses the new font.
      await terminalInput.fill("monospace");
      await userEvent.keyboard("{Enter}");
      await vi.waitFor(() => {
        expect(window.localStorage.getItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY)).toBe("true");
      });
    } finally {
      removeLocalStorageItem(TYPOGRAPHY_ADVANCED_STORAGE_KEY);
    }
  });
});
