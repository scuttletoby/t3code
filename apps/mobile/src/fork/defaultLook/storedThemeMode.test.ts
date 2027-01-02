import { expect, it } from "vite-plus/test";

import { withDefaultLook } from "./storedThemeMode";

it("starts a phone without a pick dark and keeps every earlier pick", () => {
  expect(withDefaultLook({ baseFontSize: 18 })).toEqual({ baseFontSize: 18, themeMode: "dark" });
  for (const picked of [
    { themeMode: "system" },
    { themeMode: "light" },
    { themeMode: "dark" },
    { themeId: "grove" },
    { lightThemeId: "grove", darkThemeId: "grove" },
  ] as const) {
    expect(withDefaultLook(picked)).toBe(picked);
  }
});
