import { describe, expect, it } from "vite-plus/test";

import {
  CLIENT_SETTING_CLASSES,
  PROJECT_OVERRIDE_CLASSES,
  SERVER_SETTING_CLASSES,
  renderForkSettingInventory,
} from "./forkSettingClasses.ts";
import { ClientSettingsSchema, ProjectSettingsOverrides, ServerSettings } from "./settings.ts";

// Fork: every settings key has its class, so a new setting without a row (or a row for a removed
// one) fails here. The desktop app's keys are checked in apps/desktop.
describe("fork setting classes", () => {
  it.each([
    ["server", ServerSettings.fields, SERVER_SETTING_CLASSES],
    ["projectOverride", ProjectSettingsOverrides.fields, PROJECT_OVERRIDE_CLASSES],
    ["client", ClientSettingsSchema.fields, CLIENT_SETTING_CLASSES],
  ] as const)("has one row for each %s key and none for anything else", (_, fields, table) => {
    expect(Object.keys(table).toSorted()).toEqual(Object.keys(fields).toSorted());
  });

  it("matches docs/fork/settings/INVENTORY.md", async () => {
    await expect(renderForkSettingInventory()).toMatchFileSnapshot(
      "../../../docs/fork/settings/INVENTORY.md",
    );
  });
});
