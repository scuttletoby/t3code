import { describe, expect, it } from "vite-plus/test";

import { addForkTexts, loadForkTexts } from "./forkTexts";
import { DEFAULT_LOCALE, SUPPORTED_LOCALES } from "./locales";

const ENGLISH = import.meta.glob<object>("./translations/fork/*/en.json", {
  eager: true,
  import: "default",
});

describe("the fork's own texts", () => {
  it.each(SUPPORTED_LOCALES.filter((locale) => locale !== DEFAULT_LOCALE))(
    "%s has the texts of every area",
    async (locale) => {
      const keys = Object.values(ENGLISH).flatMap((texts) => Object.keys(texts));
      expect(keys.length).toBeGreaterThan(0);
      expect(Object.keys(await loadForkTexts(locale)).sort()).toEqual([...new Set(keys)].sort());
    },
  );

  it("adds them to upstream's catalog, whose own text wins", () => {
    const catalog = { both: "upstream" };
    addForkTexts(catalog, { both: "fork", ours: "fork" });
    expect(catalog).toEqual({ both: "upstream", ours: "fork" });
  });
});
