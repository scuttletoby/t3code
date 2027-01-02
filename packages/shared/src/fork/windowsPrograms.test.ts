// oxlint-disable effecttsgo/node-builtin-import -- stands in for the files of a Windows npm folder.
import * as NodeFS from "node:fs";
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import { vi } from "vite-plus/test";

import * as HostProcess from "../HostProcess.ts";
import {
  CommandResolutionCache,
  resolveSpawnCommand,
  SpawnExecutableResolution,
  windowsProgramPath,
  withoutCurrentFolderSearch,
} from "../shell.ts";

describe("Windows programs are never taken from the current folder", () => {
  // Byte for byte what `npm install -g` writes for a package whose bin is a script.
  const NPM_SCRIPT_SHIM = [
    "@ECHO off",
    "GOTO start",
    ":find_dp0",
    "SET dp0=%~dp0",
    "EXIT /b",
    ":start",
    "SETLOCAL",
    "CALL :find_dp0",
    "",
    'IF EXIST "%dp0%\\node.exe" (',
    '  SET "_prog=%dp0%\\node.exe"',
    ") ELSE (",
    '  SET "_prog=node"',
    "  SET PATHEXT=%PATHEXT:;.JS;=;%",
    ")",
    "",
    'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\pi\\cli.js" %*',
    "",
  ].join("\r\n");
  const NPM = "C:\\npm";

  it.effect.each([
    {
      name: "node from PATH",
      beside: false,
      node: "C:\\node\\node.exe",
      runs: "C:\\node\\node.exe",
    },
    { name: "the node beside it", beside: true, node: undefined, runs: `${NPM}\\node.exe` },
    {
      name: "a Microsoft Store node beside it",
      beside: "alias",
      node: "C:\\node\\node.exe",
      runs: `${NPM}\\node.exe`,
    },
    { name: "cmd.exe without a node on PATH", beside: false, node: undefined, runs: undefined },
    {
      name: "cmd.exe when node is a script",
      beside: false,
      node: "C:\\node\\node.cmd",
      runs: undefined,
    },
    {
      name: "cmd.exe when node is not at a full path",
      beside: false,
      node: ".\\node.exe",
      runs: undefined,
    },
    {
      name: "cmd.exe when the launcher sets a variable",
      beside: false,
      node: "C:\\node\\node.exe",
      runs: undefined,
      extra: "SET NODE_PATH=C:\\x\r\n",
    },
  ])("an npm script launcher runs $name", ({ beside, node, runs, extra = "" }) =>
    Effect.gen(function* () {
      const script = `${NPM}\\node_modules\\pi\\cli.js`;
      const files = new Set([script, ...(beside === true ? [`${NPM}\\node.exe`] : [])]);
      using _read = vi
        .spyOn(NodeFS.promises, "readFile")
        .mockResolvedValue(NPM_SCRIPT_SHIM.replace("SETLOCAL\r\n", `SETLOCAL\r\n${extra}`));
      const isAlias = (file: string) => beside === "alias" && file === `${NPM}\\node.exe`;
      using _stat = vi.spyOn(NodeFS.promises, "stat").mockImplementation((async (file: string) => {
        if (isAlias(file)) throw Object.assign(new Error("EACCES"), { code: "EACCES" });
        return { isFile: () => files.has(file) };
      }) as never);
      using _lstat = vi.spyOn(NodeFS.promises, "lstat").mockImplementation((async (
        file: string,
      ) => ({
        isSymbolicLink: () => isAlias(file),
      })) as never);
      const command = yield* resolveSpawnCommand("pi", ["say", "a & b"], {
        env: { PATH: NPM },
      }).pipe(
        Effect.provideService(HostProcess.Platform, "win32"),
        Effect.provideService(CommandResolutionCache, new Map()),
        Effect.provideService(SpawnExecutableResolution, (name) =>
          name === "node" ? node : `${NPM}\\pi.CMD`,
        ),
      );
      expect(command).toEqual(
        runs === undefined
          ? { command: expect.stringContaining("pi.CMD"), args: [], shell: true }
          : { command: runs, args: [script, "say", "a & b"], shell: false },
      );
    }),
  );

  it("an agent's environment gets the switch on Windows, a terminal's additions do not", () => {
    const env = { SystemRoot: "C:\\Windows", PATH: "C:\\Tools" };
    expect(withoutCurrentFolderSearch(env, "win32")).toEqual({
      ...env,
      NoDefaultCurrentDirectoryInExePath: "1",
    });
    const additions = { CODEX_HOME: "C:\\codex" };
    expect(withoutCurrentFolderSearch(additions, "win32")).toBe(additions);
    expect(withoutCurrentFolderSearch(env, "linux")).toBe(env);
    expect(withoutCurrentFolderSearch(env, "darwin")).toBe(env);
  });

  it("a bare name T3 starts gets its full path from PATH, or one where it is missing", () => {
    const exists = (file: string) => file === "C:\\Tools\\rg.exe" || file.startsWith(".");
    const env = { Path: '.;"C:\\Tools";C:\\Later', SystemRoot: "C:\\Windows" };
    expect(windowsProgramPath("rg", env, exists)).toBe("C:\\Tools\\rg.exe");
    expect(windowsProgramPath("fd", env, exists)).toBe("C:\\Windows\\System32\\fd");
    expect(windowsProgramPath(".\\rg.exe", env, exists)).toBe(".\\rg.exe");
  });
});
