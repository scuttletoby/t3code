declare global {
  interface ImportMeta {
    // Vite's in the tests; bundler/forkTexts.ts writes it out in the app.
    readonly glob: (
      pattern: string,
      options: { readonly import: "default" },
    ) => Readonly<Record<string, () => Promise<object>>>;
  }
}

type Loader = () => Promise<{ readonly default: unknown }>;

const FILES = import.meta.glob("../../../mobile/src/i18n/translations/fork/*/*.json", {
  import: "default",
});

/**
 * Makes each language's loader add the fork's own texts (translations/fork/README.md in apps/mobile),
 * read only when that language loads. A text both have stays upstream's.
 */
export function addForkTexts(catalogs: Readonly<Record<string, Loader>>): void {
  for (const [locale, loadUpstream] of Object.entries(catalogs)) {
    const areas = Object.keys(FILES).filter((file) => file.endsWith(`/${locale}.json`));
    (catalogs as Record<string, Loader>)[locale] = async () => {
      const [upstream, ...fork] = await Promise.all([
        loadUpstream(),
        ...areas.map((file) => FILES[file]!()),
      ]);
      return { default: Object.assign({}, ...fork, upstream.default) };
    };
  }
}
