import { DESKTOP_SETTING_CLASSES } from "@t3tools/contracts/rpc";
import { describe, expect, it } from "vite-plus/test";

import { DEFAULT_DESKTOP_SETTINGS } from "./DesktopAppSettings.ts";

// Fork: the desktop app's settings have their classes in contracts'
// forkSettingClasses.ts; a new desktop setting without a row fails here.
describe("fork setting classes", () => {
  it("has one row for each desktop setting and none for anything else", () => {
    expect(Object.keys(DESKTOP_SETTING_CLASSES).toSorted()).toEqual(
      Object.keys(DEFAULT_DESKTOP_SETTINGS).toSorted(),
    );
  });
});
