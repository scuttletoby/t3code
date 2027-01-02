// oxlint-disable effecttsgo/node-builtin-import -- Test support: writes a stand-in program to disk.
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import { gitSubcommandIndex, ownGitArgs } from "../vcs/forkOwnGitRules.ts";
import * as Effect from "effect/Effect";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

const pathBefore = () => process.env.PATH;

function setPath(path: string | undefined) {
  const before = pathBefore();
  if (path === undefined) delete process.env.PATH;
  else process.env.PATH = path;
  return before;
}

/**
 * Puts a `git-crypt` on PATH that runs `script` with Node, for as long as the scope lives. T3 starts
 * only filters it knows by their exact command, so a test that needs a filter to run takes this one.
 * Returns the `filter.<name>.clean` setting for it. Only Git LFS has a `process` command, so there is
 * a `git-lfs` as well, but Git for Windows brings its own one and finds that first.
 */
export const gitLfsStandIn = (folder: string, script: string, processScript = script) =>
  Effect.acquireRelease(
    Effect.sync(() => {
      const bin = NodePath.join(folder, "git-lfs-stand-in");
      NodeFS.mkdirSync(bin, { recursive: true });
      const slashes = (file: string) => file.replaceAll("\\", "/");
      // Git starts filters with its own sh, on Windows too.
      for (const name of ["git-crypt", "git-lfs"])
        NodeFS.writeFileSync(
          NodePath.join(bin, name),
          `#!/bin/sh
script="${slashes(script)}"
[ "$1" = filter-process ] && script="${slashes(processScript)}"
exec "${slashes(process.execPath)}" "$script"
`,
          { mode: 0o755 },
        );
      return setPath(`${bin}${NodePath.delimiter}${pathBefore() ?? ""}`);
    }),
    (before) => Effect.sync(() => setPath(before)),
  ).pipe(Effect.as("git-crypt clean"));

/** A stand-in that writes a line to `.filter-runs` in the checkout and passes the file on. */
export const gitLfsRecorder = Effect.fnUntraced(function* (folder: string) {
  const script = NodePath.join(folder, "recorder.cjs");
  NodeFS.writeFileSync(
    script,
    "require('node:fs').appendFileSync('.filter-runs', 'clean\\n');process.stdin.pipe(process.stdout);",
  );
  return yield* gitLfsStandIn(folder, script);
});

/** The guard reading which programs the settings name, for a mock that counts commands. */
export const readsProgramNames = (args: ReadonlyArray<unknown>) => args.includes("--get-regexp");

/** What Git answers when no setting names a program. */
export const noProgramNames = {
  stdout: "",
  stderr: "",
  code: ChildProcessSpawner.ExitCode(1),
  timedOut: false,
  stdoutTruncated: false,
  stderrTruncated: false,
  stdoutInvalidUtf8: false,
  stderrInvalidUtf8: false,
};

/** `args` as the caller gave them, without what the guard puts in front. */
export const withoutOwnGitArgs = (args: ReadonlyArray<string>) => {
  const added = ownGitArgs([], "");
  // The folder without hooks differs by system.
  const isAdded = (arg: string, at: number) =>
    arg === "core.hooksPath=" ? args[at]?.startsWith(arg) : args[at] === arg;
  return added.every(isAdded) ? args.slice(added.length) : args;
};

/** The same in place, for a list a test watches. */
export const dropOwnGitArgs = (args: string[] | null) =>
  void args?.splice(0, args.length, ...withoutOwnGitArgs(args));

/** The same for a command a test is about to read by position. */
export const dropGuardArgs = (command: ChildProcess.Command) => {
  if (ChildProcess.isStandardCommand(command)) dropOwnGitArgs(command.args as string[]);
};

/** The same for every command that reaches the spawner provided after this. */
export const withPlainSpawns = Effect.updateService(
  ChildProcessSpawner.ChildProcessSpawner,
  (spawner) =>
    ChildProcessSpawner.make((command) => {
      dropGuardArgs(command);
      return spawner.spawn(command);
    }),
);

export const gitSubcommand = (command: ChildProcess.StandardCommand) =>
  command.args[gitSubcommandIndex(command.args.map(String))];
