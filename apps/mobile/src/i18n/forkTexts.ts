declare global {
  interface NodeRequire {
    /** Metro's: every file in a folder, each loaded when asked for. */
    readonly context: (
      folder: string,
      recursive: boolean,
      files: RegExp,
    ) => ((file: string) => unknown) & { readonly keys: () => ReadonlyArray<string> };
  }
}

const FILES = require.context("./translations/fork", true, /\.json$/);

/**
 * Makes each language's loader add the fork's own texts (translations/fork/README.md), read only when
 * that language loads. A text both have stays upstream's.
 */
export function addForkTexts(catalogs: Readonly<Record<string, () => unknown>>): void {
  for (const [locale, loadUpstream] of Object.entries(catalogs)) {
    const areas = FILES.keys().filter((file) => file.endsWith(`/${locale}.json`));
    (catalogs as Record<string, () => unknown>)[locale] = () =>
      Object.assign({}, ...areas.map((file) => FILES(file)), loadUpstream());
  }
}
