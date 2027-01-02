// oxlint-disable effecttsgo/node-builtin-import -- copies real source files for a test build on disk.
// Fork file. bundledDev.test.ts builds a copy of the bootstrap sources from a fixed list of files, so
// a fork import in one of them (bootError.ts imports forkReleases.ts) broke that build. This follows
// the copied files' relative static imports and copies every file they reach, so the copy matches
// the real import graph. Dynamic imports (bootstrap's `import("./main")`) are left to the test.
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

const LOCAL_IMPORT = /^\s*(?:import|export)\s(?:[^;("'`=]*\sfrom\s*)?["'](\.{1,2}\/[^"']+)["']/gm;
const EXTENSIONS = ["", ".ts", ".tsx", "/index.ts", "/index.tsx"];

async function resolveSource(path: string, from: URL): Promise<string> {
  for (const extension of EXTENSIONS) {
    const stat = await NodeFSP.stat(new URL(path + extension, from)).catch(() => undefined);
    if (stat?.isFile()) return path + extension;
  }
  throw new Error(`Cannot resolve ${path} under ${from.href}`);
}

/** Copies `entries` (paths relative to `from`) and every file they import by a relative path into `root`. */
export async function copyLocalImports(
  root: string,
  entries: readonly string[],
  from: URL,
): Promise<void> {
  // Resolve the same workspace dependencies as the real bootstrap, including the download URL.
  await NodeFSP.symlink(
    new URL("node_modules/", from),
    NodePath.join(root, "node_modules"),
    "junction",
  );
  const copied = new Set<string>();
  const pending = [...entries];
  for (let file = pending.pop(); file !== undefined; file = pending.pop()) {
    if (copied.has(file)) continue;
    copied.add(file);
    const target = NodePath.join(root, file);
    await NodeFSP.mkdir(NodePath.dirname(target), { recursive: true });
    await NodeFSP.copyFile(new URL(file, from), target);
    const code = await NodeFSP.readFile(target, "utf8");
    for (const [, specifier] of code.matchAll(LOCAL_IMPORT)) {
      const path = NodePath.posix.join(NodePath.posix.dirname(file), specifier!);
      pending.push(await resolveSource(path, from));
    }
  }
}
