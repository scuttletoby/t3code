/** Fork (issue 3229): is a file inside a project that keeps its agents to itself? */
// oxlint-disable effecttsgo/node-builtin-import -- realpath, lstat and link counts of this computer
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

/** Whether the text of a settings file that cannot be read names the choice. */
export const namesFolderLimit = (raw: string) => raw.includes("folderLimit");

export const isUnder = (path: string, folder: string) =>
  path === folder ||
  path.startsWith(folder.endsWith(NodePath.sep) ? folder : folder + NodePath.sep);

/** A folder's real path; nothing when it is gone or is no folder. */
export const realRoot = async (folder: string) => {
  const real = await NodeFSP.realpath(folder).catch(() => undefined);
  return real !== undefined && (await NodeFSP.stat(real)).isDirectory() ? real : undefined;
};

const missing = (error: NodeJS.ErrnoException) => {
  if (error.code === "ENOENT") return undefined;
  throw error;
};

/** Where `absolute` really leads. A new file counts by its nearest folder; a dangling link by nothing. */
async function destination(absolute: string) {
  for (let candidate = absolute; ;) {
    const real = await NodeFSP.realpath(candidate).catch(missing);
    if (real !== undefined) {
      const stat = await NodeFSP.stat(real);
      const exists = candidate === absolute;
      if (!exists && !stat.isDirectory()) return undefined;
      const target = NodePath.join(real, NodePath.relative(candidate, absolute));
      return { target, linked: exists && stat.isFile() && stat.nlink > 1 };
    }
    const parent = NodePath.dirname(candidate);
    if (parent === candidate || (await NodeFSP.lstat(candidate).catch(missing))) return undefined;
    candidate = parent;
  }
}

/** Never case-sensitive, and without the spellings some file systems treat as the same name. */
const fold = (path: string) =>
  path
    .normalize("NFKD")
    .replace(/\p{Cf}/gu, "")
    .toUpperCase()
    .toLowerCase();

/**
 * Files that T3 Code, Git or an agent runs or obeys by itself later, at any depth. A change to one
 * asks: it would act outside the limit.
 */
const RUN_LATER = [
  ".git",
  ".gitconfig",
  ".husky",
  ".githooks",
  "t3.json",
  ".pi",
  ".agents",
  ".agent",
  ".claude",
  ".claude.json",
  ".claude-plugin",
  ".codex",
  ".cursor",
  ".gemini",
  ".kiro",
  ".grok",
  ".fx",
  ".opencode",
  "opencode.json",
  "opencode.jsonc",
  ".mcp.json",
].map(fold);

export type FilePlace =
  | { readonly place: "inside"; readonly runsLater: boolean; readonly linked: boolean }
  | { readonly place: "outside"; readonly target: string };

/** Anything that cannot be checked is outside. */
export async function filePlace(
  written: string,
  cwd: string,
  roots: ReadonlyArray<string>,
): Promise<FilePlace> {
  const absolute = NodePath.resolve(cwd, written);
  const outside = (target = absolute) => ({ place: "outside", target }) as const;
  // Windows: short names, other streams of a file, and shares all have a second spelling.
  if (NodePath.sep === "\\" && (/~\d|^\\\\/.test(absolute) || absolute.indexOf(":", 2) > 0))
    return outside();
  const found = await destination(absolute).catch(() => undefined);
  if (found === undefined) return outside();
  const root = roots.find((folder) => isUnder(found.target, folder));
  if (root === undefined) return outside(found.target);
  const parts = fold(NodePath.relative(root, found.target)).split(NodePath.sep);
  return {
    place: "inside",
    linked: found.linked,
    runsLater: parts.some((part) => RUN_LATER.includes(part)),
  };
}
