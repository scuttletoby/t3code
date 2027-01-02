import { loadOptionalChunk } from "../lib/chunkReloadGuard";

const LANGUAGES = import.meta.glob<object>("./translations/fork/*.ts", { import: "default" });

/**
 * Starts loading the fork's own texts for a language (translations/fork/README.md). Awaited after
 * upstream's catalog, whose failure comes first; the handler keeps this one from going unhandled then.
 */
export function loadForkTexts(locale: string): Promise<object> {
  const texts = loadOptionalChunk(
    async () => (await LANGUAGES[`./translations/fork/${locale}.ts`]?.()) ?? {},
  );
  texts.catch(() => {});
  return texts;
}

/** Adds the fork's texts to upstream's catalog; a text both have stays upstream's. */
export function addForkTexts(catalog: unknown, fork: object): void {
  Object.assign(catalog as object, { ...fork, ...(catalog as object) });
}
