// oxlint-disable effecttsgo/node-builtin-import -- Tests change real permissions, through icacls on Windows.
/**
 * Fork tests: takes the right to read or write a file or folder away. `chmod` cannot do it on
 * Windows, which has no mode bits for it; an access rule does, also for an administrator.
 */
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";

/**
 * Access rules for everyone (S-1-1-0). Write covers a folder's entries. Search is inherited: Windows
 * shows a file's details to whoever may read them on the file or list the folder.
 */
const WINDOWS_RULES = {
  read: "*S-1-1-0:(RD)",
  write: "*S-1-1-0:(WD,AD,DC)",
  search: "*S-1-1-0:(OI)(CI)(RD,RA)",
};
const DENIED_BITS = { read: 0o777, write: 0o222, search: 0o111 };

/** Whether `chmod` can take a right away here: not from root, and not on Windows. */
export const CHMOD_DENIES =
  HostProcess.Platform.defaultValue() !== "win32" && process.getuid?.() !== 0;

/** Denies `right` on `path` (search: whether a folder's files can be looked up); call the result to give it back. */
export function denyAccess(path: string, right: keyof typeof WINDOWS_RULES): () => void {
  if (HostProcess.Platform.defaultValue() === "win32") {
    const icacls = (...rule: ReadonlyArray<string>) =>
      NodeChildProcess.execFileSync("icacls", [path, ...rule], {
        stdio: "ignore",
        windowsHide: true,
      });
    icacls("/deny", WINDOWS_RULES[right]);
    return () => void icacls("/remove:d", "*S-1-1-0");
  }
  const mode = NodeFS.statSync(path).mode & 0o777;
  NodeFS.chmodSync(path, mode & ~DENIED_BITS[right]);
  return () => NodeFS.chmodSync(path, mode);
}

/** Runs `body` while `right` on `path` is denied. */
export const withAccessDenied = <A, E, R>(
  path: string,
  right: keyof typeof WINDOWS_RULES,
  body: Effect.Effect<A, E, R>,
) =>
  Effect.acquireUseRelease(
    Effect.sync(() => denyAccess(path, right)),
    () => body,
    (restore) => Effect.sync(restore),
  );
