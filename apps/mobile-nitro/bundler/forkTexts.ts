const GLOB = /import\.meta\.glob\("([^"*]+)\/\*\/\*\.json", \{\s*import: "default",?\s*\}\)/;

interface TransformContext {
  readonly addWatchFile: (file: string) => void;
  readonly fs: { readonly readdir: (folder: string) => Promise<ReadonlyArray<string>> };
}

/** Writes out `import.meta.glob` of src/i18n/forkTexts.ts, which Nitro UI's bundler does not know. */
export default function forkTexts() {
  return {
    name: "t3-fork-texts",
    async transform(this: TransformContext, code: string, id: string) {
      const source = /^(.*[\\/]src[\\/]i18n)[\\/]forkTexts\.ts$/.exec(id)?.[1];
      if (source === undefined) return null;
      const folder = GLOB.exec(code)?.[1];
      if (folder === undefined) throw new Error(`${id}: no import.meta.glob to write out`);
      const entries: string[] = [];
      for (const area of [...(await this.fs.readdir(`${source}/${folder}`))].sort()) {
        if (area.includes(".")) continue; // README.md and web's loaders, not an area.
        for (const file of [...(await this.fs.readdir(`${source}/${folder}/${area}`))].sort()) {
          if (!file.endsWith(".json")) continue;
          this.addWatchFile(`${source}/${folder}/${area}/${file}`);
          const path = JSON.stringify(`${folder}/${area}/${file}`);
          entries.push(
            `${path}: () => import(${path}, { with: { type: "json" } }).then((file) => file.default)`,
          );
        }
      }
      return { code: code.replace(GLOB, () => `({ ${entries.join(", ")} })`), map: null };
    },
  };
}
