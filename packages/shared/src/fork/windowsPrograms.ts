// oxlint-disable effecttsgo/node-builtin-import -- reads launchers and PATH where a spawn is decided, outside any layer.
/**
 * Windows looks for a bare program name in the current folder before PATH, and T3 starts agents with
 * a project as the current folder. A `node.cmd` or `rg.exe` in a project must never be what runs.
 */
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

import { windowsSystem32Path } from "../windowsSystem.ts";

const path = NodePath.win32;

/** With this variable set to anything, cmd.exe and Node's spawn no longer look in the current folder. */
const NO_CURRENT_FOLDER_SEARCH = "NoDefaultCurrentDirectoryInExePath";

/**
 * The switch for an agent's environment. Only agent starts get it: in a terminal or an editor T3
 * opens, `build` must go on running the project's own `build.bat`. A provider's terminal passes only
 * its additions here, without the SystemRoot every whole Windows environment has, and stays as it is.
 */
export const withoutCurrentFolderSearch = (
  env: NodeJS.ProcessEnv,
  platform: NodeJS.Platform,
): NodeJS.ProcessEnv =>
  platform === "win32" && Object.keys(env).some((name) => name.toUpperCase() === "SYSTEMROOT")
    ? { ...env, [NO_CURRENT_FOLDER_SEARCH]: "1" }
    : env;

// A Microsoft Store or winget program is an alias in a WindowsApps folder: Windows starts it, but it
// cannot be opened, so `stat` fails with EACCES and `lstat` reports a link. A broken link is ENOENT.
const mayBeAlias = (error: unknown) => (error as NodeJS.ErrnoException).code === "EACCES";

const isFile = (filePath: string) =>
  NodeFS.promises.stat(filePath).then(
    (stat) => stat.isFile(),
    async (error) =>
      mayBeAlias(error) &&
      (await NodeFS.promises.lstat(filePath).catch(() => undefined))?.isSymbolicLink() === true,
  );

const isFileSync = (filePath: string) => {
  try {
    return NodeFS.statSync(filePath).isFile();
  } catch (error) {
    if (!mayBeAlias(error)) return false;
  }
  try {
    return NodeFS.lstatSync(filePath).isSymbolicLink();
  } catch {
    return false;
  }
};

// npm's launcher for a script, line by line. Only the last line differs between packages.
const NODE_LAUNCHER = [
  "@ECHO off",
  "GOTO start",
  ":find_dp0",
  "SET dp0=%~dp0",
  "EXIT /b",
  ":start",
  "SETLOCAL",
  "CALL :find_dp0",
  String.raw`IF EXIST "%dp0%\node.exe" (`,
  String.raw`  SET "_prog=%dp0%\node.exe"`,
  ") ELSE (",
  '  SET "_prog=node"',
  "  SET PATHEXT=%PATHEXT:;.JS;=;%",
  ")",
];
const NODE_LAUNCHER_RUN =
  /^endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & "%_prog%" +((?:--[\w-]+(?:=[\w./:-]+)? +)*)"%dp0%\\([^"%]+)" +%\*$/;

/**
 * The node program and arguments an npm launcher stands for, so it starts without cmd.exe. Undefined
 * for a launcher that does anything else (sets a variable, as pnpm's do) or when node is not a
 * program at a full path; the caller then keeps cmd.exe.
 */
export async function nodeLauncherCommand(
  launcherPath: string,
  findNode: () => string | undefined | Promise<string | undefined>,
): Promise<{ readonly command: string; readonly args: ReadonlyArray<string> } | undefined> {
  if (path.extname(launcherPath).toLowerCase() !== ".cmd") return undefined;
  const text = await NodeFS.promises.readFile(launcherPath, "utf8").catch(() => "");
  const lines = text.split(/\r?\n/).filter((line) => line.length > 0);
  if (lines.length !== NODE_LAUNCHER.length + 1) return undefined;
  if (NODE_LAUNCHER.some((expected, index) => lines[index] !== expected)) return undefined;
  const run = NODE_LAUNCHER_RUN.exec(lines.at(-1)!);
  if (!run) return undefined;
  const folder = path.dirname(launcherPath);
  const script = path.join(folder, run[2]!);
  const beside = path.join(folder, "node.exe");
  const node = (await isFile(beside)) ? beside : await findNode();
  if (node === undefined || !path.isAbsolute(node)) return undefined;
  if (path.extname(node).toLowerCase() !== ".exe" || !(await isFile(script))) {
    return undefined;
  }
  return { command: node, args: [...run[1]!.split(" ").filter(Boolean), script] };
}

/**
 * The full path of a program T3 itself starts by bare name, from PATH and never from the current
 * folder. One that is nowhere gets a path in System32, where it is missing too, so the start fails
 * with ENOENT.
 */
export function windowsProgramPath(
  command: string,
  env: NodeJS.ProcessEnv,
  exists: (filePath: string) => boolean = isFileSync,
): string {
  if (/[\\/:]/.test(command)) return command;
  const names = [`${command}.com`, `${command}.exe`];
  if (path.extname(command)) names.unshift(command);
  const own = Object.entries(env).find(([name]) => name.toUpperCase() === "PATH")?.[1];
  // As Windows itself: a child's environment without PATH is searched with this process's.
  const value = own ?? process.env.PATH ?? "";
  for (const entry of value.split(";")) {
    const folder = entry.trim().replace(/^"+|"+$/g, "");
    if (!path.isAbsolute(folder)) continue;
    for (const name of names) {
      const candidate = path.join(folder, name);
      if (exists(candidate)) return candidate;
    }
  }
  return windowsSystem32Path(env, command);
}

/** The program for a `spawn` on Windows; a shell command line stays as it is. */
export const windowsSpawnProgram = (
  command: string,
  options: {
    readonly shell?: boolean | string | undefined;
    readonly env?: NodeJS.ProcessEnv | undefined;
  },
) => (options.shell ? command : windowsProgramPath(command, options.env ?? process.env));

/** The same for a caller without T3's spawner; undefined when its launch is fine as it is. */
export const windowsLaunchByPath = (
  launch: { readonly command: string; readonly args: ReadonlyArray<string> },
  env: NodeJS.ProcessEnv | undefined,
  platform: NodeJS.Platform,
) => {
  if (platform !== "win32") return undefined;
  const command = windowsProgramPath(launch.command, env ?? process.env);
  return command === launch.command ? undefined : { command, args: launch.args };
};
