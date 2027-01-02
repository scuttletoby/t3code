// oxlint-disable effecttsgo/node-builtin-import -- Effect's file info loses digits of a Windows file number.
import * as NodeFSP from "node:fs/promises";
import type {
  OrchestrationProjectShell,
  PiFolderLimit,
  ProjectId,
  ServerSettings,
} from "@t3tools/contracts";
import { normalizeProjectPathForComparison } from "@t3tools/shared/path";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as Effect from "effect/Effect";

export type PiLimit = typeof PiFolderLimit.Type;

const STRICTNESS: ReadonlyArray<PiLimit> = ["anywhere", "ask", "only"];
export const isStricter = (a: PiLimit, b: PiLimit) => STRICTNESS.indexOf(a) > STRICTNESS.indexOf(b);

/** A project and its folders, with the ones it tracks outside its own. */
export type PiProject = Pick<OrchestrationProjectShell, "id" | "workspaceRoot" | "trackedFolders">;
export const foldersOf = (project: Omit<PiProject, "id">) => [
  project.workspaceRoot,
  ...(project.trackedFolders ?? []).map(({ path }) => path),
];

/**
 * One name for a real folder, whatever it is called: links, junctions, short names, `subst` drives
 * and another case all lead to the same file number. A folder that is gone has only its spelling.
 */
export const realFolder = (folder: string) =>
  Effect.promise(() =>
    NodeFSP.stat(folder, { bigint: true }).then(
      // Some network drives have no file numbers.
      ({ dev, ino }) => (ino === 0n ? undefined : `${dev}:${ino}`),
      () => undefined,
    ),
  ).pipe(Effect.map((real) => real ?? normalizeProjectPathForComparison(folder)));
const realFolders = (project: Omit<PiProject, "id">) =>
  Effect.map(
    Effect.forEach(foldersOf(project), realFolder, { concurrency: 8 }),
    (names) => new Set(names),
  );

/**
 * Which limit counts for a project, and the project it comes from. A limit belongs to the real
 * folder: of all projects that have one of its folders, the strictest counts for each of them.
 */
export const limitOf = Effect.fn("ForkSettings.piLimitOf")(function* (
  settings: ServerSettings,
  projects: ReadonlyArray<PiProject>,
  id: ProjectId,
  /** Where a thread of the project works, when that is a worktree. */
  worktree?: string | null,
) {
  const ownLimit = (project: ProjectId) =>
    resolveProjectSettings(settings, project).settings.piFolderLimit;
  let strictest = { limit: ownLimit(id), from: id };
  const own = projects.find((project) => project.id === id);
  const folders = own === undefined ? new Set<string>() : yield* realFolders(own);
  if (worktree) folders.add(yield* realFolder(worktree));
  for (const other of projects) {
    const limit = ownLimit(other.id);
    if (!isStricter(limit, strictest.limit)) continue;
    for (const folder of yield* realFolders(other))
      if (folders.has(folder)) strictest = { limit, from: other.id };
  }
  return strictest;
});
