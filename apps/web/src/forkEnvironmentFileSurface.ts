// Fork: a files viewer tab for a chat file link naming another environment
// (`/t3-environment/<environmentId>/<path>`) reads through that environment, so it needs no
// workspace here and its path is not under the thread's cwd. No React or store import: the right
// panel store calls it.
import {
  isAbsoluteEnvironmentFilePath,
  parseEnvironmentFileLinkPath,
} from "@t3tools/contracts/settings";

import type { RightPanelSurface } from "./rightPanelStore";

/**
 * Whether a right panel surface is a files viewer tab whose path names an environment. Such a tab
 * reads no workspace, so it stays (and reopens) in a thread whose project is not loaded or is gone.
 */
export function isEnvironmentFileTab(surface: RightPanelSurface): boolean {
  return (
    surface.kind === "file" &&
    surface.attachment === undefined &&
    parseEnvironmentFileLinkPath(surface.relativePath) !== null
  );
}

/**
 * Puts back, in their places, the tabs for files on another environment that `kept` (upstream's
 * pick from `surfaces` of the tabs a thread without a workspace keeps) left out. It changes `kept`
 * in place: one fork line after upstream's filter, so no upstream line changes.
 */
export function keepEnvironmentFileTabs(
  surfaces: readonly RightPanelSurface[],
  kept: RightPanelSurface[],
): void {
  const keep = new Set(kept);
  for (const surface of surfaces) if (isEnvironmentFileTab(surface)) keep.add(surface);
  if (keep.size === kept.length) return;
  kept.splice(0, kept.length, ...surfaces.filter((surface) => keep.has(surface)));
}

/**
 * The path "Copy path" copies for a files viewer tab: for a link naming an environment, the file's
 * path on that environment (`/srv/app.log`, as the link's chip copies it), not the link path.
 * Any other path, and a `~` one (upstream's copy would expand it against this thread's home folder,
 * a folder on another machine), is returned as it is.
 */
export function environmentFileTabCopyPath(relativePath: string): string {
  const link = parseEnvironmentFileLinkPath(relativePath);
  return link !== null && isAbsoluteEnvironmentFilePath(link.path) ? link.path : relativePath;
}
