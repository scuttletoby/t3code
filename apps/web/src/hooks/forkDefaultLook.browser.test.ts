import { createElement } from "react";
import { renderToString } from "react-dom/server";
import { describe, expect, it } from "vite-plus/test";

import indexHtml from "../../index.html?raw";
import { invalidateCustomThemes } from "../themePalette";
import * as theme from "./useTheme";

const bootScript = /<script>([\s\S]*?)<\/script>/.exec(indexHtml)![1]!;
const root = document.documentElement;
const realMatchMedia = window.matchMedia;

/** One start on a light system: index.html's first paint, then the app's own theme. */
function start(stored: Record<string, string>) {
  localStorage.clear();
  for (const [key, value] of Object.entries(stored)) localStorage.setItem(key, value);
  window.matchMedia = ((query: string) =>
    Object.assign(new EventTarget(), {
      media: query,
      matches: false,
    })) as unknown as typeof window.matchMedia;
  new Function(bootScript)();
  const painted = root.classList.contains("dark") ? "dark" : "light";
  // The modules load once per file, so drop what the last start cached, then read and paint as a start does.
  invalidateCustomThemes();
  theme.refreshTheme();
  return {
    painted,
    [Symbol.dispose]: () => {
      window.matchMedia = realMatchMedia;
      localStorage.clear();
    },
  };
}

const custom = (appearance: "light" | "dark") => ({
  "t3code:theme": "mine",
  "t3code:themes:v1": JSON.stringify([
    { id: "mine", label: "Mine", appearance, colors: { canvas: "#101827", text: "#eef5ff" } },
  ]),
});

describe("the look of a light system's first paint and app", () => {
  it.each([
    ["nothing stored", {}, "dark"],
    ["a dark pick", { "t3code:theme": "dark" }, "dark"],
    ["a light pick", { "t3code:theme": "light" }, "light"],
    ["a system theme", { "t3code:theme": "system" }, "light"],
    ["a system mode", { "t3code:theme-appearance-mode": "system" }, "light"],
    ["an old follow-system pick", { "t3code:theme-follow-system": "true" }, "light"],
    ["a theme mix without a mode", { "t3code:theme-halves:v1": '{"dark":"ocean"}' }, "light"],
    ["a built-in theme", { "t3code:theme": "ocean" }, "light"],
    ["a light custom theme", custom("light"), "light"],
    ["a dark custom theme", custom("dark"), "dark"],
  ] as const)("%s", (_name, stored, look) => {
    using app = start(stored);
    expect([app.painted, theme.getRenderedAppearance()]).toEqual([look, look]);
  });
});

it("paints dark when storage cannot be read", () => {
  root.classList.remove("dark");
  const blocked = {
    get localStorage(): Storage {
      throw new Error("blocked");
    },
    matchMedia: () => ({ matches: false }),
  };
  new Function("window", bootScript)(blocked);
  expect(root.classList.contains("dark")).toBe(true);
});

it("stays dark when the first pick is a theme for one mode, until system is picked", () => {
  using _app = start({});
  renderToString(
    createElement(() => {
      expect(theme.useTheme().setThemeHalf("light", "ocean")).toBe(true);
      return null;
    }),
  );
  expect(theme.getRenderedAppearance()).toBe("dark");
  theme.setAppearanceMode("system");
  expect(theme.getRenderedAppearance()).toBe("light");
});
