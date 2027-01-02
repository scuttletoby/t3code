// oxlint-disable effecttsgo/node-builtin-import -- builds real Windows programs and launchers in a temp folder.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { afterAll, beforeAll, describe, expect, it } from "@effect/vitest";
import { mergeProviderInstanceEnvironment } from "@t3tools/provider-core/server/instanceEnvironment";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { resolveSpawnCommand } from "@t3tools/shared/shell";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as SpawnWorker from "../process/SpawnWorker.ts";

const layer = SpawnWorker.layer.pipe(Layer.provideMerge(NodeServices.layer));

// As npm writes `agent.cmd` for a script.
const NPM_LAUNCHER = String.raw`@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\agent\agent.cjs" %*
`;
// As pnpm writes it: it also sets NODE_PATH, so T3 leaves it to cmd.exe.
const PNPM_LAUNCHER = String.raw`@SETLOCAL
@IF NOT DEFINED NODE_PATH (
  @SET "NODE_PATH=%~dp0\node_modules"
) ELSE (
  @SET "NODE_PATH=%~dp0\node_modules;%NODE_PATH%"
)
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\node_modules\agent\agent.cjs" %*
) ELSE (
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\node_modules\agent\agent.cjs" %*
)
`;
// The agent starts programs of its own by bare name, as Pi does with rg and fd.
const AGENT = `
const { spawnSync } = require("node:child_process");
spawnSync("rg", ["--version"]);
spawnSync("fd", ["--version"]);
spawnSync("node --version", { shell: true });
console.log("AGENT " + process.execPath);
`;
const PROBE = `class P{static void Main(){System.IO.File.AppendAllText(
System.Environment.GetEnvironmentVariable("PLANTED_MARK"),
System.IO.Path.GetFileName(System.Reflection.Assembly.GetExecutingAssembly().Location)+"\\n");}}`;

const STORE_ALIASES = NodePath.join(process.env.LOCALAPPDATA ?? "", "Microsoft", "WindowsApps");

const onWindows = HostProcess.Platform.defaultValue() === "win32";

describe.runIf(onWindows)("programs planted in a project on Windows", () => {
  let root = "";
  let bin = "";
  const at = (...parts: ReadonlyArray<string>) => NodePath.join(root, ...parts);

  beforeAll(() => {
    root = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-planted-"));
    bin = at("npm");
    NodeFS.mkdirSync(at("npm", "node_modules", "agent"), { recursive: true });
    NodeFS.writeFileSync(at("npm", "node_modules", "agent", "agent.cjs"), AGENT);
    NodeFS.writeFileSync(at("npm", "npm-agent.cmd"), NPM_LAUNCHER.replaceAll("\n", "\r\n"));
    NodeFS.writeFileSync(at("npm", "pnpm-agent.cmd"), PNPM_LAUNCHER.replaceAll("\n", "\r\n"));
    NodeFS.writeFileSync(at("probe.cs"), PROBE);
    const windows = process.env.SystemRoot ?? "C:\\Windows";
    NodeChildProcess.execFileSync(
      NodePath.join(windows, "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe"),
      ["/nologo", `/out:${at("probe.exe")}`, at("probe.cs")],
    );
    // cmd.exe runs the first of the two only, so each has a project of its own.
    for (const node of ["node.cmd", "node.bat"]) {
      const project = at(`Project with ${node}`);
      NodeFS.mkdirSync(project);
      NodeFS.writeFileSync(NodePath.join(project, node), `@echo ${node}>>"%PLANTED_MARK%"\r\n`);
      for (const tool of ["rg.exe", "fd.exe"]) {
        NodeFS.copyFileSync(at("probe.exe"), NodePath.join(project, tool));
      }
    }
  });
  afterAll(() => {
    if (root) NodeFS.rmSync(root, { recursive: true, force: true, maxRetries: 10 });
  });

  const environment = (mark: string) => {
    const inherited = Object.entries(process.env).filter(([name]) => name.toUpperCase() !== "PATH");
    return {
      ...Object.fromEntries(inherited),
      PATH: [bin, NodePath.dirname(process.execPath), process.env.PATH].join(";"),
      PLANTED_MARK: at(mark),
    };
  };
  const planted = (mark: string) =>
    NodeFS.existsSync(at(mark)) ? NodeFS.readFileSync(at(mark), "utf8").trim().split(/\s+/) : [];
  const output = Effect.fnUntraced(function* (command: ChildProcess.Command) {
    const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
    return yield* spawner.string(command);
  });

  it.live.each(
    ["node.cmd", "node.bat"].flatMap((node) =>
      ["npm-agent", "pnpm-agent"].map((launcher) => ({ node, launcher })),
    ),
  )("$launcher starts beside a planted $node, rg.exe and fd.exe", ({ node, launcher }) =>
    Effect.gen(function* () {
      const mark = `${launcher}-${node}.txt`;
      const env = yield* mergeProviderInstanceEnvironment(undefined, environment(mark));
      const command = yield* resolveSpawnCommand(launcher, ["--version"], { env });
      const text = yield* output(
        ChildProcess.make(command.command, command.args, {
          cwd: at(`Project with ${node}`),
          env,
          extendEnv: false,
          shell: command.shell,
        }),
      );
      expect({ text: text.trim(), planted: planted(mark) }).toEqual({
        text: expect.stringMatching(/^AGENT .*node\.exe$/i),
        planted: [],
      });
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );

  it.live("T3's own start of a bare name never takes the project's program", () =>
    Effect.gen(function* () {
      const env = { ...environment("own.txt"), PATH: NodePath.dirname(process.execPath) };
      const start = (name: string) =>
        output(
          ChildProcess.make(name, ["--version"], {
            cwd: at("Project with node.cmd"),
            env,
            extendEnv: false,
          }),
        );
      const missing = yield* Effect.flip(start("rg"));
      expect(missing.reason._tag).toBe("NotFound");
      expect(yield* start("node")).toContain(process.version);
      expect(planted("own.txt")).toEqual([]);
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );

  // winget is such an alias on every Windows with the App Installer, GitHub's runners included.
  it.live("a Microsoft Store program starts through its alias, not the project's copy", () =>
    Effect.gen(function* () {
      const project = at("Project with winget.exe");
      NodeFS.mkdirSync(project);
      NodeFS.copyFileSync(at("probe.exe"), NodePath.join(project, "winget.exe"));
      NodeFS.mkdirSync(at("folder", "winget.exe"), { recursive: true });
      NodeFS.mkdirSync(at("broken"));
      NodeFS.symlinkSync(at("gone"), at("broken", "winget.exe"), "junction");
      const env = {
        ...environment("alias.txt"),
        PATH: [".", at("nowhere"), at("folder"), at("broken"), STORE_ALIASES].join(";"),
      };
      const command = yield* resolveSpawnCommand("winget", ["--version"], { env });
      const text = yield* output(
        ChildProcess.make(command.command, command.args, {
          cwd: project,
          env,
          extendEnv: false,
          shell: command.shell,
        }),
      );
      expect({ text: text.trim(), planted: planted("alias.txt") }).toEqual({
        text: expect.stringMatching(/^v\d/),
        planted: [],
      });
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );

  it.live("without an agent, cmd.exe still runs the project's own script by bare name", () =>
    Effect.gen(function* () {
      NodeFS.writeFileSync(at("Project with node.bat", "build.bat"), "@echo BUILT\r\n");
      const text = yield* output(
        ChildProcess.make("build.bat", [], {
          cwd: at("Project with node.bat"),
          env: environment("build.txt"),
          extendEnv: false,
          shell: true,
        }),
      );
      expect(text.trim()).toBe("BUILT");
    }).pipe(Effect.scoped, Effect.provide(layer)),
  );
});
