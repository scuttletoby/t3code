// oxlint-disable effecttsgo/node-builtin-import -- test helper: maps a temp copy back to the files on disk.
import * as NodePath from "node:path";
import * as NodeURL from "node:url";

import type { Plugin } from "vite-plus";

// Never called. bundledDev.test.ts reads this source by path; the import lets `vitest --changed` see it.
void (() => import("./bootstrap"));

/**
 * bundledDev.test.ts copies a fixed list of files from apps/web to `root`. An import those files
 * have but the list lacks resolves from the real source, so a new import does not break the test.
 */
export const uncopiedSource = (root: string): Plugin => ({
  name: "fork-uncopied-source",
  resolveId(source, importer) {
    if (!importer?.startsWith(root)) return;
    const copied = NodePath.relative(root, importer);
    return this.resolve(source, NodeURL.fileURLToPath(new URL(`../${copied}`, import.meta.url)));
  },
});
