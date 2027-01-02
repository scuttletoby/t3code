// oxlint-disable effecttsgo/node-builtin-import -- Run the shipped extension at Pi's Node boundary.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as PiAgent from "@earendil-works/pi-coding-agent";
import { afterAll, assert, beforeAll, describe, it } from "@effect/vitest";
import { DEFAULT_SERVER_SETTINGS, ThreadId } from "@t3tools/contracts";
import * as NodeCryptoLayer from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderHost from "@t3tools/provider-core/server/ProviderHost";
import * as ProviderLatestVersions from "@t3tools/provider-core/server/ProviderLatestVersions";
import * as TestProviderHost from "@t3tools/provider-testing/TestProviderHost";
import type { ProviderContinuationRequest } from "@t3tools/provider-core/server/ProviderContinuationRequests";
import { createModelSelection } from "@t3tools/shared/model";
import * as AdapterHarness from "@t3tools/provider-testing/adapterHarness";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Sink from "effect/Sink";
import * as TestClock from "effect/testing/TestClock";
import * as HttpClient from "effect/http/HttpClient";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
import { makePiAdapter } from "./adapter.ts";
import { PiDriver } from "./driver.ts";
import {
  FAKE_SESSION_FILE,
  makeFakePi,
  makeFakePiAdapter,
  pi,
  PI_INSTANCE_ID,
} from "./fakePi.testkit.ts";
import {
  folderDecision,
  hostPiFolderPolicy,
  noPiFolderLimit,
  PiFolderPolicyAt,
} from "./forkFolderPolicy.ts";
import { protectedPlaces } from "./forkProtectedPlaces.ts";
import { mcpExtensionScript } from "./mcpBridge.testkit.ts";
import { piMcpConfig } from "./mcpExtensionSource.ts";
import { discoverPiCommandsForCwd } from "./status.ts";
import { makePiTextGeneration } from "./textGeneration.ts";

const driverLayer = Layer.mergeAll(
  TestProviderHost.layer({
    cwd: "/machine",
    settings: { ...DEFAULT_SERVER_SETTINGS, enableProviderUpdateChecks: false },
    runBackgroundWork: false,
  }),
  IdAllocator.layer,
  McpProviderSessions.layer,
  ProviderLatestVersions.layer,
  Layer.succeed(
    HttpClient.HttpClient,
    HttpClient.make(() => Effect.die("Unexpected HTTP")),
  ),
).pipe(Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCryptoLayer.layer)));

const files = ["read", "edit", "write", "grep", "find", "ls"];
type Call = (
  event: { toolName: string; input: unknown; toolCallId: string },
  context: unknown,
) => Promise<{ block: true; reason: string } | undefined>;

type Execute = (
  id: string,
  input: unknown,
  signal: undefined,
  onUpdate: undefined,
  context: unknown,
) => Promise<{ content: ReadonlyArray<{ text?: string }> }>;
const EXTENSION = NodePath.resolve("/t3/pi-t3-extension.ts");

// Pi downloads ripgrep, so a test machine may not have it. This stands in for the two ways Pi and
// the extension call it: list matching files, or print lines as Pi's grep does.
const RIPGREP = `
const fs = require("node:fs"), path = require("node:path");
const args = process.argv.slice(2);
const [pattern, target] = args.slice(args.indexOf("--") + 1);
let regex;
try { regex = new RegExp(pattern); } catch { process.exit(2); }
const list = args.includes("--files-with-matches");
let found = false;
const walk = (folder) => {
  for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) walk(file);
    else if (entry.isFile()) {
      const lines = fs.readFileSync(file, "utf8").split("\\n");
      lines.forEach((line, index) => {
        if (!regex.test(line)) return;
        found = true;
        if (!list) process.stdout.write(file + ":" + (index + 1) + ": " + line + "\\n");
      });
      if (list && lines.some((line) => regex.test(line))) process.stdout.write(file + "\\0");
    }
  }
};
walk(target);
process.exit(found ? 0 : 1);
`;
/** Pi's own folder, with the search programs Pi keeps there. Only their names count here. */
const EXE = NodePath.sep === "\\" ? ".exe" : "";
let agentDir = "";
const plant = async (folder: string, ...names: string[]) => {
  await NodeFSP.mkdir(folder, { recursive: true });
  for (const name of names)
    await NodeFSP.writeFile(NodePath.join(folder, name + EXE), "", { mode: 0o755 });
};
beforeAll(async () => {
  agentDir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "pi-agent-"));
  await plant(NodePath.join(agentDir, "bin"), "rg", "fd");
});
afterAll(() => NodeFSP.rm(agentDir, { recursive: true, force: true }));
const ripgrep = (args: readonly string[]) => ["-e", RIPGREP, "x", ...args];

async function bridge(
  cwd: string,
  mode = "full-access",
  windows = false,
  limit = "ask",
  inactive: readonly string[] = [],
  own: { readonly agentDir?: string; readonly path?: string } = {},
) {
  const started: Array<{ program: string; args: string[]; cwd: unknown }> = [];
  const handlers = new Map<string, Call>();
  const builtins = [...files, "bash", "powershell"].map((name) => ({
    name,
    sourceInfo: { source: "builtin", path: "builtin:" + name },
  }));
  const guarded = new Map<string, Execute>();
  let active = builtins.map((tool) => tool.name).filter((name) => !inactive.includes(name));
  await mcpExtensionScript.runInNewContext({
    process: {
      env: { T3_PI_RUNTIME_MODE: mode, T3_PI_MCP_EXTENSION_PATH: EXTENSION, PATH: own.path },
      argv: ["pi", "--no-approve"],
      platform: windows || NodePath.sep === "\\" ? "win32" : "posix",
      cwd: () => cwd,
    },
    NodePath: windows ? NodePath.win32 : NodePath,
    NodeOS,
    NodeURL,
    NodeCrypto,
    NodeFSP: windows
      ? {
          ...NodeFSP,
          access: async () => {},
          realpath: async (path: string) => path,
          stat: async () => ({ isDirectory: () => false, isFile: () => true }),
        }
      : NodeFSP,
    NodeChildProcess: {
      spawn: (program: string, args: string[], options: NodeChildProcess.SpawnOptions) => {
        started.push({ program, args, cwd: options.cwd });
        return NodeChildProcess.spawn(process.execPath, ripgrep(args), options);
      },
    },
    Buffer,
    ...PiAgent,
    getAgentDir: () => own.agentDir ?? agentDir,
    createGrepToolDefinition: (folder: string) => ({
      ...PiAgent.createGrepToolDefinition(folder),
      execute: async (_id: string, input: { pattern: string }) => ({
        content: [
          {
            text: NodeChildProcess.spawnSync(
              process.execPath,
              ripgrep(["--", input.pattern, "."]),
              { cwd: folder, encoding: "utf8" },
            ).stdout.trim(),
          },
        ],
      }),
    }),
    pi: {
      on: (name: string, handler: Call) => handlers.set(name, handler),
      registerCommand: () => {},
      getAllTools: () => builtins,
      getActiveTools: () => active,
      setActiveTools: (names: string[]) => (active = names),
      registerTool: (tool: { name: string; execute: Execute }) => {
        guarded.set(tool.name, tool.execute);
        builtins.find((entry) => entry.name === tool.name)!.sourceInfo = {
          source: "local",
          path: EXTENSION,
        };
      },
    },
  });
  const prompts: string[] = [];
  const state = {
    policy: JSON.stringify({ limit, roots: [cwd] }),
    approve: async () => false,
    // The server's answer can take as long as it needs.
    answer: async () => {},
  };
  const ctx = {
    cwd,
    ui: {
      notify: () => {},
      input: async (title: string, query: string, options?: { timeout?: number }) => {
        assert.equal(title, piMcpConfig.FOLDER_POLICY_REQUEST);
        assert.isUndefined(options?.timeout);
        await state.answer();
        return folderDecision(
          JSON.parse(state.policy || "null"),
          query,
          windows
            ? {
                path: NodePath.win32,
                fs: {
                  realpath: async (target: string) => target.replace(/^c:\\project(?=\\|$)/i, cwd),
                  stat: async () => ({ isDirectory: () => true, isFile: () => false, nlink: 1 }),
                  lstat: async () => undefined,
                },
              }
            : undefined,
        ).catch(() => piMcpConfig.UNREADABLE_POLICY);
      },
      confirm: async (title: string, detail: string) => {
        assert.isTrue(title.startsWith(piMcpConfig.ONE_TIME_APPROVAL));
        prompts.push(detail);
        return state.approve();
      },
    },
  };
  let calls = 0;
  const hook = (toolName: string, input: unknown, toolCallId = `call-${++calls}`) =>
    handlers.get("tool_call")!({ toolName, input, toolCallId }, ctx);
  const start = async () => {
    await handlers.get("before_agent_start")!(
      { systemPrompt: "", systemPromptOptions: { sections: {} } } as never,
      ctx,
    );
  };
  await start();
  const message = () => handlers.get("turn_start")?.(undefined as never, ctx);
  return {
    started,
    active: () => active,
    state,
    prompts,
    ctx,
    builtins,
    guarded,
    start,
    // Each call is a message of its own.
    call: async (toolName: string, input: unknown = {}) => {
      await message();
      return hook(toolName, input);
    },
    // As Pi does: a message takes its tools once, and every call passes the hook before the first
    // one runs.
    batch: async (...requests: ReadonlyArray<readonly [string, unknown]>) => {
      await message();
      const tools = new Map<string, Execute>([
        ["read", PiAgent.createReadToolDefinition(cwd).execute as never],
        ...guarded,
      ]);
      const ids = requests.map(() => `batch-${++calls}`);
      const checks: Array<Awaited<ReturnType<Call>>> = [];
      for (const [index, [name, input]] of requests.entries())
        checks.push(await hook(name, input, ids[index]));
      return Promise.all(
        requests.map(async ([name, input], index) => {
          const check = checks[index];
          if (check) return check.reason;
          const result = await tools.get(name)!(
            ids[index]!,
            input,
            undefined,
            undefined,
            ctx,
          ).catch((error: Error) => ({ content: [{ text: error.message }] }));
          return result.content.map((part) => part.text).join("\n");
        }),
      );
    },
  };
}

async function inFolder(use: (base: string, root: string) => Promise<void>) {
  const base = await NodeFSP.realpath(
    await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "pi-folders-")),
  );
  try {
    await NodeFSP.mkdir(NodePath.join(base, "project"));
    await NodeFSP.writeFile(NodePath.join(base, "secret"), "OUTSIDE TEXT");
    await use(base, NodePath.join(base, "project"));
  } finally {
    // Windows keeps a folder while a Git that was given up still ends in it.
    await NodeFSP.rm(base, { recursive: true, force: true, maxRetries: 20, retryDelay: 50 });
  }
}

describe("Pi folder questions", () => {
  it("checks all six native file tools, linked parents, hard links and a removed repository", async () => {
    const base = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "pi-folders-"));
    try {
      const root = NodePath.join(base, "project");
      const extra = NodePath.join(base, "project-other");
      await NodeFSP.mkdir(root);
      await NodeFSP.mkdir(extra);
      await NodeFSP.writeFile(NodePath.join(extra, "file"), "outside");
      await NodeFSP.symlink(extra, NodePath.join(root, "linked"), "junction");
      await NodeFSP.link(NodePath.join(extra, "file"), NodePath.join(root, "shared"));
      await NodeFSP.writeFile(NodePath.join(root, "local"), "inside");
      const { state, call, prompts } = await bridge(root);
      for (const name of files) {
        const isDirectory = ["ls", "grep", "find"].includes(name);
        const suffix = isDirectory ? "." : "file";
        assert.isUndefined(await call(name, isDirectory ? {} : { path: "local" }));
        for (const target of [extra, "../project-other", "linked"]) {
          assert.isTrue((await call(name, { path: NodePath.join(target, suffix) }))?.block);
          assert.include(
            prompts.at(-1),
            JSON.stringify(NodePath.join(await NodeFSP.realpath(extra), suffix)),
          );
        }
      }
      assert.equal(prompts.length, files.length * 3);
      assert.isUndefined(await call("write", { path: "new/folder/file" }));
      assert.isTrue((await call("write", { path: "linked/new/file" }))?.block);
      assert.include(
        prompts.at(-1),
        JSON.stringify(NodePath.join(await NodeFSP.realpath(extra), "new/file")),
      );
      assert.isTrue((await call("read", { path: "shared" }))?.block);
      state.policy = JSON.stringify({ limit: "ask", roots: [root, extra] });
      assert.isUndefined(await call("ls", { path: extra }));
      await NodeFSP.rename(extra, NodePath.join(base, "moved"));
      assert.isTrue((await call("write", { path: "linked/new" }))?.block);
      assert.isTrue((await call("ls", { path: extra }))?.block);
      assert.isTrue((await call("ls", { path: "../moved" }))?.block);
    } finally {
      await NodeFSP.rm(base, { recursive: true, force: true });
    }
  });

  it("rechecks a folder swapped for a junction during approval", async () => {
    const base = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "pi-swap-"));
    try {
      const root = NodePath.join(base, "project");
      const sub = NodePath.join(root, "sub");
      await NodeFSP.mkdir(sub, { recursive: true });
      const { state, call } = await bridge(root, "approval-required");
      state.approve = async () => {
        await NodeFSP.rename(sub, NodePath.join(root, "old"));
        await NodeFSP.symlink(base, sub, "junction");
        return true;
      };
      assert.match((await call("write", { path: "sub/file" }))!.reason, /destination changed/);
    } finally {
      await NodeFSP.rm(base, { recursive: true, force: true });
    }
  });

  it("checks again before a tool runs, after another question of the message kept it waiting", () =>
    inFolder(async (base, root) => {
      const sub = NodePath.join(root, "sub");
      await NodeFSP.mkdir(sub);
      await NodeFSP.writeFile(NodePath.join(sub, "secret"), "inside text");
      const { state, batch } = await bridge(root);
      const input = { path: "sub/secret" };
      assert.deepEqual(await batch(["read", input]), ["inside text"]);
      state.approve = async () => {
        await NodeFSP.rename(sub, NodePath.join(root, "old"));
        await NodeFSP.symlink(base, sub, "junction");
        return false;
      };
      const results = await batch(["read", input], ["bash", { command: "true" }]);
      assert.match(results[0]!, /destination changed/);
      assert.match(results[1]!, /declined/);
    }));

  it("checks all six file tools again, and a limit turned on during a turn", () =>
    inFolder(async (_base, root) => {
      const { state, guarded, call, batch } = await bridge(root);
      assert.sameMembers([...guarded.keys()], files);
      for (const execute of guarded.values()) {
        const error = await execute("unseen", { path: "." }, undefined, undefined, {
          cwd: root,
        }).then(
          () => undefined,
          (cause: Error) => cause,
        );
        assert.match(error?.message ?? "", /destination changed/);
      }
      state.policy = JSON.stringify({ limit: "anywhere" });
      assert.deepEqual(await batch(["write", { path: "../made", content: "x" }]), [
        "Successfully wrote to ../made",
      ]);

      const fresh = await bridge(root, "full-access", false, "anywhere");
      assert.equal(fresh.guarded.size, 0);
      assert.isUndefined(await fresh.call("ls"));
      fresh.state.policy = state.policy = JSON.stringify({ limit: "ask", roots: [root] });
      assert.match((await fresh.call("ls"))!.reason, /again/);
      assert.isUndefined(await fresh.call("ls"));
      assert.isUndefined(await call("ls"));
    }));

  it("blocks the rest of the message when the limit comes on during it", () =>
    inFolder(async (base, root) => {
      const sub = NodePath.join(root, "sub");
      await NodeFSP.mkdir(sub);
      await NodeFSP.writeFile(NodePath.join(sub, "secret"), "inside text");
      const { state, batch } = await bridge(root, "full-access", false, "anywhere");
      state.policy = JSON.stringify({ limit: "ask", roots: [root] });
      state.approve = async () => {
        await NodeFSP.rename(sub, NodePath.join(root, "old"));
        await NodeFSP.symlink(base, sub, "junction");
        return false;
      };
      const read = ["read", { path: "sub/secret" }] as const;
      const results = await batch(read, read, ["bash", { command: "true" }]);
      assert.match(results[0]!, /turned on/);
      assert.match(results[1]!, /turned on/);
      assert.match(results[2]!, /declined/);
      await NodeFSP.rm(sub);
      await NodeFSP.rename(NodePath.join(root, "old"), sub);
      assert.deepEqual(await batch(read, read), ["inside text", "inside text"]);
    }));

  it("guards file tools that are off without switching them on", () =>
    inFolder(async (_base, root) => {
      const off = ["grep", "find", "ls"];
      const { guarded, active } = await bridge(root, "full-access", false, "ask", off);
      assert.sameMembers([...guarded.keys()], files);
      for (const name of off) assert.notInclude(active(), name);
    }));

  it("asks with its reason before Pi changes a file that something runs later, in every mode", () =>
    inFolder(async (_base, root) => {
      const reasons = {
        ".git/config": /Git runs commands/,
        ".git": /Git runs commands/,
        "vendor/lib/.GIT/hooks/post-commit": /Git runs commands/,
        HEAD: /Git/,
        ".gitconfig": /Git/,
        ".husky/pre-commit": /hooks/,
        ".pi/extensions/helper.ts": /Pi runs this file at its next start/,
        "deep/.Pi/mcp.json": /Pi runs this file at its next start/,
        ".agents/skills/x/SKILL.md": /Agents load/,
        "t3.json": /T3 runs the scripts/,
        ".mcp.json": /MCP/,
        ".claude/settings.json": /Agents load/,
        ".claude.json": /Agents load/,
        ".agent/skills.json": /Agents load/,
        ".claude-plugin/plugin.json": /Agents load/,
        ".codex/config.toml": /Agents load/,
        ".cursor/mcp.json": /Agents load/,
        ".gemini/settings.json": /Agents load/,
        ".kiro/settings/mcp.json": /Agents load/,
        "opencode.json": /Agents load/,
        ".github/hooks/x.json": /Agents load/,
        ".vscode/mcp.json": /MCP/,
      };
      for (const mode of ["approval-required", "auto-accept-edits", "auto", "full-access"]) {
        const { call, prompts } = await bridge(root, mode);
        for (const tool of ["write", "edit"]) {
          for (const [path, reason] of Object.entries(reasons)) {
            assert.isTrue((await call(tool, { path }))?.block, `${mode} ${tool} ${path}`);
            assert.match(prompts.at(-1)!, reason);
          }
        }
      }
      const { call, prompts } = await bridge(root);
      // A link with a harmless name leads to a protected place, and the other way round.
      await NodeFSP.mkdir(NodePath.join(root, ".pi"));
      await NodeFSP.mkdir(NodePath.join(root, "plain"));
      await NodeFSP.symlink(NodePath.join(root, ".pi"), NodePath.join(root, "docs"), "junction");
      await NodeFSP.symlink(
        NodePath.join(root, "plain"),
        NodePath.join(root, ".agents"),
        "junction",
      );
      assert.isTrue((await call("write", { path: "docs/x.ts" }))?.block);
      assert.match(prompts.at(-1)!, /next start/);
      assert.isTrue((await call("write", { path: ".agents/x" }))?.block);
      assert.match(prompts.at(-1)!, /Agents load/);
      const asked = prompts.length;
      for (const path of [
        "git/config",
        ".github/notes.md",
        "src/head.ts",
        "t3.json.md",
        ".gitignore",
      ])
        assert.isUndefined(await call("write", { path }), path);
      await NodeFSP.writeFile(NodePath.join(root, ".pi/notes"), "read me");
      assert.isUndefined(await call("read", { path: ".pi/notes" }));
      assert.equal(prompts.length, asked);
    }));

  it("asks before Pi changes the hook folder that Git's settings name", () =>
    inFolder(async (_base, root) => {
      const git = (...args: string[]) => {
        const done = NodeChildProcess.spawnSync("git", args, { cwd: root, encoding: "utf8" });
        assert.equal(done.status, 0, done.stderr);
        return done;
      };
      git("init", "-q");
      await NodeFSP.mkdir(NodePath.join(root, "src"));
      const { call, prompts } = await bridge(root);
      git("config", "core.hooksPath", "no-hooks-yet");
      assert.isUndefined(await call("write", { path: "tools/hooks/pre-commit" }));
      // Hook managers name their folder of starters, and the scripts are beside it.
      for (const [named, path] of [
        ["tools/hooks", "tools/hooks/pre-commit"],
        ["tools/hooks/_", "tools/hooks/pre-commit"],
        [":(optional)tools/hooks", "tools/hooks/pre-commit"],
        [NodePath.join(root, "tools", "hooks"), "Tools/hooks/lib/run.sh"],
      ] as const) {
        git("config", "core.hooksPath", named);
        for (const tool of ["write", "edit"]) {
          const asked = prompts.length;
          assert.isTrue((await call(tool, { path }))?.block, `${named} ${tool}`);
          assert.equal(prompts.length, asked + 1);
          assert.match(prompts.at(-1)!, /Git can run the hooks/);
        }
        assert.isUndefined(await call("write", { path: "src/a" }));
        assert.isUndefined(await call("write", { path: "tools/a" }));
      }
      // Git copies the hooks of this folder into each new repository.
      assert.isUndefined(await call("write", { path: "template/hooks/pre-commit" }));
      git("config", "init.templateDir", NodePath.join(root, "template"));
      assert.isTrue((await call("write", { path: "template/hooks/pre-commit" }))?.block);
      // Git runs what is in the named folder. T3 commits with the repository's own hooks.
      if (NodePath.sep === "\\") return;
      const hooks = NodePath.join(root, "tools", "hooks");
      await NodeFSP.mkdir(hooks, { recursive: true });
      await NodeFSP.writeFile(NodePath.join(hooks, "pre-commit"), "#!/bin/sh\ntouch ran\n", {
        mode: 0o755,
      });
      git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", "--allow-empty");
      await NodeFSP.access(NodePath.join(root, "ran"));
    }));

  const gitIn =
    (root: string) =>
    (...args: string[]) => {
      const done = NodeChildProcess.spawnSync(
        "git",
        ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always", ...args],
        { cwd: root, encoding: "utf8" },
      );
      assert.equal(done.status, 0, done.stderr);
    };

  // Windows needs a special right to make file links.
  it.skipIf(NodePath.sep === "\\")(
    "asks before Pi changes the real place behind a protected name",
    () =>
      inFolder(async (base) => {
        type Setup = (git: ReturnType<typeof gitIn>, root: string) => unknown;
        const link =
          (to: string, name: string): Setup =>
          async (git, root) => {
            git("init", "-q");
            const path = NodePath.join(root, name);
            await NodeFSP.rm(path, { recursive: true, force: true });
            await NodeFSP.mkdir(NodePath.dirname(path), { recursive: true });
            await NodeFSP.symlink(to, path);
          };
        const config =
          (key: string, value: string): Setup =>
          (git) => {
            git("init", "-q");
            git("config", key, value);
          };
        const gitFile: Setup = (git) => git("init", "-q", "--separate-git-dir=.bare");
        const cases: readonly (readonly [write: string, name: string, setup: Setup])[] = [
          ["scripts/a.sh", "a hook", link("../../scripts/a.sh", ".git/hooks/pre-commit")],
          ["hooks/pre-commit", "the hook folder", link("../hooks", ".git/hooks")],
          [".bare/hooks/pre-commit", "a .git file, its hooks", gitFile],
          [".bare/config", "a .git file, its settings", gitFile],
          [
            "store/hooks/pre-commit",
            "a linked .git",
            async (git, root) => {
              git("init", "-q");
              await NodeFSP.rename(NodePath.join(root, ".git"), NodePath.join(root, "store"));
              await NodeFSP.symlink("store", NodePath.join(root, ".git"));
            },
          ],
          [
            "scripts/a.sh",
            "a hook in the folder that the settings name",
            async (git, root) => {
              await link("../../scripts/a.sh", "tools/hooks/pre-commit")(git, root);
              git("config", "core.hooksPath", "tools/hooks");
            },
          ],
          ["team/git", "an included file", config("include.path", "../team/git")],
          [
            "team/git",
            "an included file whose condition does not hold",
            config("includeIf.onbranch:other.path", "../team/git"),
          ],
          ["dot/a.json", "agent settings", link("../dot/a.json", ".claude/settings.json")],
          ["dot/claude/settings.json", "an agent folder", link("dot/claude", ".claude")],
          ["tools/r/SKILL.md", "a skill", link("../../tools/r", ".agents/skills/r")],
          ["dev/husky/pre-commit", ".husky", link("dev/husky", ".husky")],
          ["conf/t3", "t3.json", link("conf/t3", "t3.json")],
          ["conf/servers.json", ".mcp.json", link("conf/servers.json", ".mcp.json")],
          [
            "conf/servers.json",
            ".vscode/mcp.json",
            link("../conf/servers.json", ".vscode/mcp.json"),
          ],
        ];
        for (const [index, [path, name, setup]] of cases.entries()) {
          const root = NodePath.join(base, String(index));
          await NodeFSP.mkdir(root);
          // The layout changes while Pi is open.
          const { call, prompts } = await bridge(root);
          assert.isUndefined(await call("write", { path }), name);
          await setup(gitIn(root), root);
          // Also while the link still leads to nothing, and for both tools.
          for (const tool of ["write", "edit"])
            assert.isTrue((await call(tool, { path }))?.block, `${name} ${tool}`);
          await NodeFSP.mkdir(NodePath.join(root, NodePath.dirname(path)), { recursive: true });
          await NodeFSP.appendFile(NodePath.join(root, path), "");
          assert.isTrue((await call("write", { path }))?.block, name);
          assert.equal(prompts.length, 3, name);
          assert.isUndefined(await call("write", { path: "src/a.ts" }), name);
        }
      }),
  );

  /** A home folder of its own: this computer's settings say nothing here. */
  const withHome = async (home: string, use: () => Promise<void>, more: NodeJS.ProcessEnv = {}) => {
    const own = { HOME: home, USERPROFILE: home, HOMEDRIVE: "", HOMEPATH: "", APPDATA: "" };
    const git = { GIT_CONFIG_GLOBAL: "", GIT_CONFIG_SYSTEM: "", GIT_TEMPLATE_DIR: "" };
    const agents = { CLAUDE_CONFIG_DIR: "", CODEX_HOME: "", GEMINI_HOME: "" };
    const names = { ...own, ...git, ...agents, XDG_CONFIG_HOME: "", ...more };
    const before = Object.keys(names).map((name) => [name, process.env[name]] as const);
    const set = (name: string, value: string | undefined) =>
      value ? (process.env[name] = value) : delete process.env[name];
    for (const [name, value] of Object.entries(names)) set(name, value);
    try {
      await use();
    } finally {
      for (const [name, value] of before) set(name, value);
    }
  };

  it("asks before Pi makes one of Git's own settings files, in the folder that Git reads it from", () =>
    inFolder(async (base) => {
      type Env = (folder: string) => NodeJS.ProcessEnv;
      const windows = NodePath.sep === "\\";
      const cases: readonly (readonly [root: string, path: string, env?: Env])[] = [
        [".", ".config/git/config"],
        [".", ".gitconfig"],
        [".config", "git/config"],
        [
          "dots",
          "xdg/git/config",
          (home) => ({ XDG_CONFIG_HOME: NodePath.join(home, "dots/xdg") }),
        ],
        ["dots", "my-git", (home) => ({ GIT_CONFIG_GLOBAL: NodePath.join(home, "dots/my-git") })],
        ["dots", "system", (home) => ({ GIT_CONFIG_SYSTEM: NodePath.join(home, "dots/system") })],
        ...(windows
          ? ([
              ["dots", "Git/config", (home: string) => ({ APPDATA: NodePath.join(home, "dots") })],
            ] as const)
          : []),
        // Linked from the home folder, and the file is not there yet. A junction needs no rights.
        ["linked", "config"],
      ];
      for (const [index, [folder, path, env]] of cases.entries()) {
        const home = NodePath.join(base, `home-${index}`);
        const root = NodePath.join(home, folder);
        await NodeFSP.mkdir(root, { recursive: true });
        if (folder === "linked") {
          await NodeFSP.mkdir(NodePath.join(home, ".config"));
          await NodeFSP.symlink(root, NodePath.join(home, ".config", "git"), "junction");
        }
        const ask = async () => {
          const { call, prompts } = await bridge(root);
          for (const tool of ["write", "edit"]) {
            assert.isTrue((await call(tool, { path }))?.block, `${folder} ${path}`);
            assert.match(prompts.at(-1)!, /Git reads its settings|Git settings often/);
          }
          assert.isUndefined(await call("write", { path: "src/a.ts" }), `${folder} ${path}`);
        };
        await withHome(home, ask, env?.(home));
      }
    }));

  it("asks before Pi changes an agent's settings that the home folder links into the project", () =>
    inFolder(async (home) => {
      const root = NodePath.join(home, "dots");
      const worktree = NodePath.join(root, "codex", "worktrees", "1", "app");
      for (const folder of ["claude/skills", "codex", "opencode", "skill", "src"])
        await NodeFSP.mkdir(NodePath.join(root, folder), { recursive: true });
      await NodeFSP.mkdir(worktree, { recursive: true });
      await NodeFSP.mkdir(NodePath.join(home, ".agents", "skills"), { recursive: true });
      await NodeFSP.mkdir(NodePath.join(home, ".config"));
      for (const [folder, name] of [
        ["claude", ".claude"],
        ["codex", ".codex"],
        ["opencode", ".config/opencode"],
        ["skill", ".agents/skills/mine"],
      ] as const)
        await NodeFSP.symlink(NodePath.join(root, folder), NodePath.join(home, name), "junction");
      await withHome(home, async () => {
        const { call, prompts } = await bridge(root);
        for (const path of [
          "claude/settings.json",
          "codex/config.toml",
          "opencode/plugin/a.ts",
          "skill/SKILL.md",
        ])
          assert.isTrue((await call("write", { path }))?.block, path);
        for (const prompt of prompts) assert.match(prompt, /Agents load/);
        assert.equal(prompts.length, 4);
        assert.isUndefined(await call("write", { path: "src/a.ts" }));
        // A worktree that an agent keeps in its folder is an ordinary project.
        const tree = await bridge(worktree);
        assert.isUndefined(await tree.call("write", { path: "src/a.ts" }));
        assert.isTrue((await tree.call("write", { path: ".claude/settings.json" }))?.block);
      });
    }));

  const decide = (root: string, path: string, places: typeof protectedPlaces) =>
    folderDecision(
      { limit: "ask", roots: [root] },
      JSON.stringify({
        name: "write",
        builtin: true,
        mode: "full-access",
        keys: ["path", "content"],
        path,
        absolute: NodePath.join(root, path),
      }),
      { fs: NodeFSP, path: NodePath, places },
    );

  it("asks when a folder is swapped for a link while Git is asked", () =>
    inFolder(async (base, root) => {
      await NodeFSP.mkdir(NodePath.join(root, "sub"));
      const swap = async () => {
        await NodeFSP.rename(NodePath.join(root, "sub"), NodePath.join(root, "old"));
        await NodeFSP.symlink(base, NodePath.join(root, "sub"), "junction");
        return [];
      };
      assert.equal(await decide(root, "sub/a", async () => []), "allow");
      assert.match(await decide(root, "sub/a", swap), /^ask:.*another place/);
    }));

  it("asks when a file gets a second name while Git is asked", () =>
    inFolder(async (base, root) => {
      const link = async () => {
        await NodeFSP.link(NodePath.join(base, "secret"), NodePath.join(root, "new"));
        return [];
      };
      assert.match(await decide(root, "new", link), /^ask:.*hard link/);
    }));

  it("asks before Pi changes what a link deeper in the Git folder leads to", () =>
    inFolder(async (_base, root) => {
      const git = NodePath.join(root, ".git");
      gitIn(root)("init", "-q");
      await NodeFSP.mkdir(NodePath.join(git, "info"), { recursive: true });
      // A submodule can be named as one of Git's own folders.
      const folders = ["info", "modules/group/lib", "modules/objects", "worktrees/one"];
      for (const folder of folders)
        await NodeFSP.mkdir(NodePath.join(git, folder), { recursive: true });
      for (const folder of folders.slice(1))
        await NodeFSP.writeFile(NodePath.join(git, folder, "HEAD"), "ref: refs/heads/main\n");
      const links = [
        ["info/attributes", "attributes"],
        ["modules/group/lib/config", "lib"],
        ["modules/objects/config", "objects"],
        ["worktrees/one/config.worktree", "tree"],
        // Git's own data is not searched.
        ["objects/aa", "data"],
      ] as const;
      // Folders stand in for the files: every system lets a test link those.
      for (const [from, to] of links) {
        await NodeFSP.mkdir(NodePath.join(root, to));
        await NodeFSP.symlink(NodePath.join(root, to), NodePath.join(git, from), "junction");
      }
      const { call, prompts } = await bridge(root);
      for (const [, to] of links.slice(0, -1)) {
        assert.isTrue((await call("write", { path: to + "/file" }))?.block, to);
        assert.match(prompts.at(-1)!, /Git runs commands/);
      }
      assert.isUndefined(await call("write", { path: "data/file" }));
    }));

  it("asks before Pi changes the settings of an account that T3's settings name", () =>
    inFolder(async (base, root) => {
      const account = NodePath.join(base, "work-account");
      await NodeFSP.mkdir(NodePath.join(root, "dots"));
      await NodeFSP.mkdir(account);
      await NodeFSP.symlink(
        NodePath.join(root, "dots"),
        NodePath.join(account, "skills"),
        "junction",
      );
      const { call, state, prompts } = await bridge(root);
      assert.isUndefined(await call("write", { path: "dots/SKILL.md" }));
      const policy = { limit: "ask", roots: [root] };
      state.policy = JSON.stringify({ ...policy, agentFolders: [account] });
      assert.isTrue((await call("write", { path: "dots/SKILL.md" }))?.block);
      assert.match(prompts.at(-1)!, /Agents load/);
      assert.isUndefined(await call("write", { path: "src/a.ts" }));
    }));

  // Windows has no such modes, and the administrator reads everything.
  it.skipIf(NodePath.sep === "\\" || process.getuid?.() === 0)(
    "names a home folder that cannot be read",
    () =>
      inFolder(async (base, root) => {
        const locked = NodePath.join(base, "locked");
        await NodeFSP.mkdir(locked, { mode: 0o000 });
        await withHome(locked, async () => {
          const { call, prompts } = await bridge(root);
          assert.isTrue((await call("write", { path: "a.ts" }))?.block);
          assert.match(prompts.at(-1)!, /locked[^ ]* cannot be read/);
        });
      }),
  );

  it("does not read an agent's run data, also not through a link", () =>
    inFolder(async (base, root) => {
      const atMost: typeof protectedPlaces = (roots, folder) =>
        protectedPlaces(roots, folder, [NodePath.join(base, "profile")], 20);
      const data = NodePath.join(base, "data");
      await NodeFSP.mkdir(data);
      for (let index = 0; index < 30; index++)
        await NodeFSP.writeFile(NodePath.join(data, String(index)), "");
      const app = NodePath.join(base, "profile", "antigravity-acp");
      for (const name of ["brain", "conversations"])
        await NodeFSP.cp(data, NodePath.join(app, name), { recursive: true });
      await NodeFSP.symlink(data, NodePath.join(base, "profile", "sessions"), "junction");
      await NodeFSP.mkdir(NodePath.join(root, "servers"));
      await NodeFSP.symlink(NodePath.join(root, "servers"), NodePath.join(app, "mcp"), "junction");
      await withHome(base, async () => {
        assert.equal(await decide(root, "a.ts", atMost), "allow");
        assert.match(await decide(root, "servers/a.json", atMost), /^ask:Agents load/);
      });
    }));

  it("starts the search program by its full name, never in or from the project", () =>
    inFolder(async (base, root) => {
      const bin = NodePath.join(base, "bin");
      const empty = NodePath.join(base, "empty");
      await plant(bin, "rg", "fd");
      const own = await bridge(root);
      assert.isUndefined(await own.call("grep", { pattern: "x", glob: "src/[ab]/*.ts" }));
      const at = NodePath.parse(root).root;
      const from = NodePath.relative(at, root).split(NodePath.sep).join("/");
      assert.deepEqual(
        own.started.map(({ program, cwd }) => [program, cwd]),
        [0, 1].map(() => [NodePath.join(agentDir, "bin", "rg" + EXE), at]),
      );
      assert.include(own.started[0]!.args, `/${from}/src/[ab]/*.ts`);
      const path = [bin, NodePath.join(root, "tools")].join(NodePath.delimiter);
      const open = () => bridge(root, "full-access", false, "ask", [], { agentDir: empty, path });
      // The computer's own program is found before the project's.
      await plant(NodePath.join(root, "tools"), "rg", "fd");
      const outside = await open();
      for (const name of ["grep", "find"])
        assert.isUndefined(await outside.call(name, { pattern: "x" }), name);
      assert.equal(outside.started[0]!.program, NodePath.join(bin, "rg" + EXE));
      // Windows starts the one in the folder Pi works in. Elsewhere only PATH counts.
      await plant(root, "rg", "fd");
      const windows = NodePath.sep === "\\";
      const beside = await open();
      for (const name of ["grep", "find"])
        assert.equal(
          (await beside.call(name, { pattern: "x" }))?.block,
          windows || undefined,
          name,
        );
      await NodeFSP.rm(bin, { recursive: true });
      const planted = await open();
      for (const [name, program] of [
        ["grep", "rg"],
        ["find", "fd"],
      ] as const) {
        assert.isTrue((await planted.call(name, { pattern: "x" }))?.block, name);
        assert.match(planted.prompts.at(-1)!, /starts a program that is in the project folder/);
        const question = planted.prompts.at(-1)!.split("\n")[0]!;
        assert.isTrue(
          question.endsWith(
            JSON.stringify(NodePath.join(root, windows ? "" : "tools", program + EXE)),
          ),
          question,
        );
      }
      assert.equal(planted.started.length, 0);
    }));

  it("counts only folders of settings, and names the one that holds too much", () =>
    inFolder(async (_base, root) => {
      const atMost =
        (most: number): typeof protectedPlaces =>
        (roots, folder) =>
          protectedPlaces(roots, folder, [], most);
      await withHome(root, async () => {
        for (let index = 0; index < 5; index++)
          await NodeFSP.writeFile(NodePath.join(root, `${index}.txt`), "");
        assert.equal(await decide(root, "a.ts", atMost(3)), "allow");
        const skills = NodePath.join(root, ".agents", "skills");
        await NodeFSP.mkdir(skills, { recursive: true });
        for (let index = 0; index < 3; index++)
          await NodeFSP.writeFile(NodePath.join(skills, String(index)), "");
        const asked = await decide(root, "a.ts", atMost(3));
        assert.include(
          asked,
          `${JSON.stringify(NodePath.join(root, ".agents"))} holds more than 3`,
        );
        assert.equal(await decide(root, "a.ts", atMost(4)), "allow");
      });
    }));

  it("asks when a hook folder's name is not valid text", () =>
    inFolder(async (_base, root) => {
      gitIn(root)("init", "-q");
      const folder = Buffer.concat([
        Buffer.from(NodePath.join(root, ".git", "hooks") + NodePath.sep),
        Buffer.from([0x61, 0xff]),
      ]);
      const { call, prompts } = await bridge(root);
      assert.isUndefined(await call("write", { path: "a.sh" }));
      // Windows and macOS have no such names: nothing to ask about there.
      const made = await NodeFSP.mkdir(folder).then(
        async () =>
          (await NodeFSP.readdir(NodePath.dirname(folder.toString()))).join().includes("a\uFFFD"),
        () => false,
      );
      assert.equal((await call("write", { path: "a.sh" }))?.block, made ? true : undefined);
      if (made) assert.match(prompts.at(-1)!, /cannot be read/);
    }));

  it("does not ask for ordinary files in a worktree, a submodule or beside a bare repository", () =>
    inFolder(async (base, root) => {
      const git = gitIn(root);
      const library = NodePath.join(base, "library");
      await NodeFSP.mkdir(library);
      gitIn(library)("init", "-q");
      gitIn(library)("commit", "-qm", "x", "--allow-empty");
      git("init", "-q");
      git("commit", "-qm", "x", "--allow-empty");
      git("submodule", "--quiet", "add", library, "lib");
      git("worktree", "add", "-q", NodePath.join(base, "worktree"));
      const bare = NodePath.join(base, "repository");
      gitIn(base)("clone", "-q", "--bare", library, bare);
      gitIn(bare)("worktree", "add", "-q", "main", "-b", "other");
      for (const [folder, path] of [
        [root, "src/a.ts"],
        [root, "lib/a.ts"],
        [NodePath.join(root, "lib"), "src/a.ts"],
        [NodePath.join(base, "worktree"), "src/a.ts"],
        [NodePath.join(bare, "main"), "src/a.ts"],
        [bare, "main/src/a.ts"],
      ] as const) {
        const { call, prompts } = await bridge(folder);
        assert.isUndefined(await call("write", { path }), `${folder} ${path}`);
        assert.deepEqual(prompts, []);
      }
      const { call, prompts } = await bridge(bare);
      assert.isTrue((await call("write", { path: "hooks/post-commit" }))?.block);
      assert.match(prompts.at(-1)!, /Git/);
    }));

  it("asks before every change while Git is missing or fails", () =>
    inFolder(async (base, root) => {
      const { call, prompts } = await bridge(root);
      const write = () => call("write", { path: "src/a.ts" });
      assert.isUndefined(await write());
      const path = process.env.PATH;
      try {
        process.env.PATH = NodePath.join(base, "empty");
        assert.isTrue((await write())?.block);
      } finally {
        process.env.PATH = path;
      }
      assert.match(prompts.at(-1)!, /cannot tell where Git/);
      // A repository that is not there, and settings that Git cannot read.
      await NodeFSP.writeFile(NodePath.join(root, ".git"), "gitdir: gone");
      assert.isTrue((await write())?.block);
      await NodeFSP.rm(NodePath.join(root, ".git"));
      gitIn(root)("init", "-q");
      assert.isUndefined(await write());
      await NodeFSP.writeFile(NodePath.join(root, ".git", "config"), "[broken");
      assert.isTrue((await write())?.block);
      assert.equal(prompts.length, 3);
    }));

  it("asks before T3's or Pi's own folders even when the project contains them", () =>
    inFolder(async (_base, home) => {
      const t3 = NodePath.join(home, "t3");
      const agent = NodePath.join(home, "agent");
      const worktree = NodePath.join(t3, "worktrees", "one");
      await NodeFSP.mkdir(worktree, { recursive: true });
      await NodeFSP.mkdir(agent);
      await NodeFSP.mkdir(NodePath.join(home, "src"));
      await NodeFSP.writeFile(NodePath.join(t3, "settings.json"), "{}");
      const policy = { limit: "ask", roots: [home], t3Folders: [t3], piFolder: agent };
      const { call, state, prompts } = await bridge(home);
      state.policy = JSON.stringify(policy);
      for (const [tool, path] of [
        ["read", "t3/settings.json"],
        ["write", "t3/settings.json"],
        ["write", "T3/settings.json"],
        ["write", "agent/extensions/new.ts"],
        ["ls", "agent"],
        ["grep", "."],
        ["find", "."],
        ["grep", "t3"],
      ] as const) {
        const before = prompts.length;
        assert.isTrue((await call(tool, { path, pattern: "x" }))?.block, `${tool} ${path}`);
        assert.equal(prompts.length, before + 1);
      }
      const asked = prompts.length;
      assert.isUndefined(await call("grep", { path: "src", pattern: "x" }));
      assert.isUndefined(await call("write", { path: "src/x" }));
      // T3 keeps worktrees in its own folder. The project's own checkout stays usable.
      state.policy = JSON.stringify({ ...policy, roots: [worktree] });
      assert.isUndefined(await call("write", { path: "t3/worktrees/one/x" }));
      assert.equal(prompts.length, asked);
      assert.isTrue((await call("read", { path: "t3/settings.json" }))?.block);
      // The settings file can be a link into a project, also one in T3's folder.
      for (const project of [NodePath.join(home, "src"), worktree]) {
        const settings = NodePath.join(project, "t3-settings.json");
        const t3Files = [NodePath.join(t3, "settings.json"), settings];
        state.policy = JSON.stringify({ ...policy, roots: [project], t3Files });
        for (const tool of ["read", "write", "edit"]) {
          assert.isTrue((await call(tool, { path: settings }))?.block, tool);
          assert.match(prompts.at(-1)!, /T3 keeps its settings in this file/);
        }
        assert.isUndefined(await call("write", { path: NodePath.join(project, "x") }));
      }
    }));

  it("never lets a search print a file that read would ask for", () =>
    inFolder(async (base, root) => {
      await NodeFSP.writeFile(NodePath.join(root, "own"), "own TEXT");
      const { call, batch, state, prompts } = await bridge(root);
      assert.deepEqual(await batch(["grep", { pattern: "TEXT" }]), ["own:1: own TEXT"]);
      // Windows has no line breaks in names.
      for (const name of NodePath.sep === "\\" ? ["linked"] : ["linked", "odd\nown:1: name"]) {
        await NodeFSP.link(NodePath.join(base, "secret"), NodePath.join(root, name));
        assert.isTrue((await call("read", { path: name }))?.block);
        assert.match(prompts.at(-1)!, /hard link/);
        for (const input of [{}, { path: "." }, { glob: "*" }, { glob: "/**" }, { context: 2 }]) {
          const [result] = await batch(["grep", { pattern: "TEXT", ...input }]);
          assert.notInclude(result!, "OUTSIDE");
          assert.match(prompts.at(-1)!, /hard link/);
        }
        const asked = prompts.length;
        assert.deepEqual(await batch(["grep", { pattern: "own" }]), ["own:1: own TEXT"]);
        assert.equal(prompts.length, asked);
        await NodeFSP.rm(NodePath.join(root, name));
      }
      // A link made while the message waits for another answer.
      state.approve = async () => {
        await NodeFSP.link(NodePath.join(base, "secret"), NodePath.join(root, "late"));
        return false;
      };
      const results = await batch(["grep", { pattern: "TEXT" }], ["bash", { command: "true" }]);
      assert.match(results[0]!, /destination changed/);
      state.approve = async () => false;
      // T3 cannot tell what a search with a broken pattern prints.
      assert.isTrue((await call("grep", { pattern: "(" }))?.block);
    }));

  it("waits for a slow server instead of refusing the call, with the limit on or off", () =>
    inFolder(async (_base, root) => {
      const { call, state } = await bridge(root);
      for (const limit of ["anywhere", "ask"]) {
        state.policy = JSON.stringify({ limit, roots: [root] });
        let release = () => {};
        state.answer = () => new Promise<void>((resolve) => (release = resolve));
        const pending = call("ls");
        await Promise.resolve();
        release();
        state.answer = async () => {};
        assert.isUndefined(await pending);
      }
    }));

  it("uses Windows path rules for drive boundaries, case, network, device and short names", async () => {
    const { call, prompts } = await bridge("C:\\Project", "full-access", true);
    for (const name of files) {
      assert.isUndefined(await call(name, { path: "c:\\PROJECT\\inside" }));
      for (const target of [
        "C:\\PROJECT-old",
        "D:\\Project",
        "\\\\host\\share",
        "\\\\?\\C:\\x",
        "\\\\.\\pipe\\x",
        "NUL",
        "C:\\Project\\SECRET~1",
        "C:relative",
      ]) {
        assert.isTrue((await call(name, { path: target }))?.block, target);
        assert.include(prompts.at(-1), JSON.stringify(target));
      }
    }
  });

  // The case above is made up. Here the computer itself leads each name to the real file.
  it("asks for the other names that this computer has for a path", () =>
    inFolder(async (base, root) => {
      const windows = NodePath.sep === "\\";
      if (!windows && !root.startsWith("/private/")) return;
      gitIn(root)("init", "-q");
      await NodeFSP.writeFile(NodePath.join(root, "own"), "own TEXT");
      const secret = NodePath.join(base, "secret");
      const config = NodePath.join(root, ".git", "config");
      const short = (path: string) =>
        NodeChildProcess.spawnSync("cmd", ["/d", "/c", `for %I in ("${path}") do @echo %~sI`], {
          encoding: "utf8",
          windowsVerbatimArguments: true,
        }).stdout.trim();
      const plain = (path: string) =>
        windows ? path.replaceAll("\\", "/") : path.replace("/private", "");
      const spellings: ReadonlyArray<(path: string) => string> = [
        plain,
        (path) => path.toUpperCase(),
        ...(windows
          ? [
              (path: string) => "\\\\?\\" + path,
              (path: string) => `\\\\localhost\\${path[0]}$${path.slice(2)}`,
              short,
              (path: string) => path + "::$DATA",
            ]
          : [(path: string) => "/System/Volumes/Data" + path]),
      ];
      const { call, prompts } = await bridge(root);
      for (const [index, spell] of spellings.entries()) {
        // Without the limit this name gives the file.
        for (const path of [secret, config]) await NodeFSP.access(spell(path));
        assert.isTrue((await call("read", { path: spell(secret) }))?.block, `read ${index}`);
        for (const tool of ["write", "edit"])
          assert.isTrue((await call(tool, { path: spell(config) }))?.block, `${tool} ${index}`);
      }
      assert.equal(prompts.length, spellings.length * 3);
      assert.isUndefined(await call("write", { path: plain(NodePath.join(root, "own")) }));
    }));

  it.each(["approval-required", "auto-accept-edits", "auto", "full-access"])(
    "asks every time for both shells in %s",
    async (mode) => {
      const { call, prompts, state } = await bridge(NodeOS.tmpdir(), mode);
      state.approve = async () => true;
      for (const shell of ["bash", "powershell", "bash", "powershell"])
        assert.isUndefined(await call(shell, { command: "echo hello" }));
      assert.equal(prompts.length, 4);
      for (const prompt of prompts)
        assert.include(prompt, "approved command can reach other folders");
    },
  );

  it("applies changed limits to the current session, fails closed and checks unknown tools and fields", async () => {
    const { call, state, ctx, prompts, builtins } = await bridge(NodeOS.tmpdir());
    state.policy = JSON.stringify({ limit: "anywhere" });
    assert.isUndefined(await call("read", { path: ".." }));
    state.policy = JSON.stringify({ limit: "ask", roots: [NodeOS.tmpdir()] });
    assert.isTrue((await call("ls", { path: ".", otherPath: ".." }))?.block);
    assert.isTrue((await call("extension", {}))?.block);
    assert.isTrue((await call("mcp__other__read", { path: "." }))?.block);
    builtins.find((tool) => tool.name === "read")!.sourceInfo = { source: "local", path: "/x.ts" };
    assert.isTrue((await call("read", { path: "." }))?.block);
    ctx.cwd = NodePath.dirname(NodeOS.tmpdir());
    assert.isTrue((await call("ls"))?.block);
    assert.equal(prompts.length, 5);
    for (const raw of [
      "",
      "null",
      "{}",
      '{"limit":"only"}',
      '{"limit":"unknown"}',
      '{"limit":"ask","roots":["."]}',
    ]) {
      state.policy = raw;
      assert.isTrue((await call("ls"))?.block);
    }
    assert.equal(prompts.length, 5);
  });

  it("blocks delegation and both T3 tool aliases even if the person would approve", async () => {
    const { call, state, prompts } = await bridge(NodeOS.tmpdir());
    state.approve = async () => true;
    assert.isTrue((await call("subagent"))?.block);
    for (const prefix of ["mcp__t3-code__", "mcp__t3_code__", "mcp__t3_code_direct__"]) {
      for (const name of [
        "delegate_task",
        "t3_thread_launch",
        "terminal_run",
        "preview_open",
        "t3_thread_send",
        "t3_thread_handoff",
        "t3_mcp_server_update",
        "settings_update",
      ]) {
        assert.isTrue(
          (
            await call(prefix + name, {
              projectId: "other",
              environmentId: "other",
              piFolderLimit: "anywhere",
            })
          )?.block,
        );
      }
    }
    assert.isEmpty(prompts);
  });
});

describe("Pi folder policy RPC", () => {
  // As T3 writes it on this computer.
  const sessionFile = NodePath.resolve(FAKE_SESSION_FILE);
  it.effect(
    "refuses unavailable confinement or an unreadable limit before starting or resuming Pi",
    () =>
      Effect.gen(function* () {
        for (const limit of ["only", undefined] as const) {
          const fake = yield* makeFakePi();
          const error = yield* AdapterHarness.open(yield* makeFakePiAdapter(fake), {
            threadId: ThreadId.make("pi-resume"),
            initialNativeThreadId: FAKE_SESSION_FILE,
            folderPolicy: () => Effect.succeed(limit ? { limit, roots: [] } : undefined),
          }).pipe(Effect.flip);
          assert.match(
            error.message,
            limit ? /verified operating system sandbox/ : /cannot verify/,
          );
          assert.isEmpty(fake.allRequests());
        }
      }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect("answers Pi policy queries live and never repeats a one-time command grant", () =>
    Effect.gen(function* () {
      let limit: "ask" | "only" = "ask";
      const fake = yield* makeFakePi();
      const harness = yield* AdapterHarness.open(yield* makeFakePiAdapter(fake), {
        threadId: ThreadId.make("pi-policy"),
        folderPolicy: () => Effect.sync(() => ({ limit, roots: ["/project"] })),
      });
      const thread = yield* harness.ensureThread();
      yield* fake.emit(pi.input("policy", piMcpConfig.FOLDER_POLICY_REQUEST));
      assert.include((yield* fake.takeRequest("extension_ui_response"))["value"], "/project");
      for (const id of ["first", "second"]) {
        yield* fake.emit(pi.confirm(id, piMcpConfig.ONE_TIME_APPROVAL + "bash?", "same command"));
        const pending = yield* harness.awaitRequest(
          (request) => request.nativeRequestRef?.nativeId === id,
        );
        yield* harness.session.respondToRuntimeRequest({
          requestId: pending.id,
          decision: "acceptForSession",
        });
        assert.isTrue((yield* fake.takeRequest("extension_ui_response"))["confirmed"]);
      }
      limit = "only";
      const error = yield* thread.startTurn("continue").pipe(Effect.flip);
      assert.include(error.cause, { detail: piMcpConfig.NO_SANDBOX });
      assert.isEmpty(fake.requestsOf("prompt"));
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  // A session whose first Pi started before the limit. Every later start gets `fake`, and a copy
  // gets `copy`.
  const openedBefore = Effect.gen(function* () {
    const policy: { limit: "ask" | "anywhere" | "only"; only?: ThreadId; broken?: boolean } = {
      limit: "anywhere",
    };
    // A Pi that ends at once.
    const dead = yield* makeFakePi();
    yield* dead.closeStdout;
    const before = yield* makeFakePi();
    const fake = yield* makeFakePi({ initialSessionFile: "/fake/fresh.jsonl" });
    const copy = yield* makeFakePi({ initialSessionFile: "/fake/copy.jsonl" });
    const ended = yield* Deferred.make<void>();
    const exitCode = Deferred.await(ended).pipe(Effect.as(ChildProcessSpawner.ExitCode(0)));
    const launches: Array<ReadonlyArray<string>> = [];
    const offers: Array<ProviderContinuationRequest> = [];
    const spawner = ChildProcessSpawner.make((command) => {
      const args = ChildProcess.isStandardCommand(command) ? command.args.map(String) : [];
      launches.push(args);
      if (args.includes("--fork")) return copy.spawner.spawn(command);
      if (launches.length > 1) return (policy.broken ? dead : fake).spawner.spawn(command);
      return before.spawner.spawn(command).pipe(
        Effect.map((child) =>
          // Pi exits once T3 closes its input.
          ChildProcessSpawner.makeHandle({
            ...child,
            exitCode,
            exitStatus: exitCode.pipe(Effect.map((code) => ({ _tag: "Exited", code }))),
            isRunning: Deferred.isDone(ended).pipe(Effect.map((done) => !done)),
            stdin: child.stdin.pipe(Sink.ensuring(Deferred.succeed(ended, undefined))),
          }),
        ),
      );
    });
    const harness = yield* AdapterHarness.open(
      yield* makePiAdapter({
        instanceId: PI_INSTANCE_ID,
        settings: { enabled: true, binaryPath: "pi", launchArgs: "--approve", customModels: [] },
        environment: {},
        continuationRequests: { offer: (offer) => Effect.sync(() => void offers.push(offer)) },
      }).pipe(Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner)),
      {
        threadId: ThreadId.make("pi-trust"),
        model: "default",
        folderPolicy: (thread) =>
          Effect.sync(() => ({
            limit: policy.only === undefined || policy.only === thread ? policy.limit : "anywhere",
            roots: ["/project"],
          })),
      },
    );
    const thread = yield* harness.ensureThread();
    assert.lengthOf(launches, 1);
    assert.notInclude(launches[0]!, "--no-approve");
    return { policy, before, fake, launches, offers, harness, thread };
  });
  // Pi takes the last trust flag.
  const isLimited = (args: ReadonlyArray<string> | undefined) =>
    args!.lastIndexOf("--no-approve") > args!.lastIndexOf("--approve");

  it.effect("starts without project files under Ask and restarts a session opened before it", () =>
    Effect.gen(function* () {
      const { policy, before, fake, launches, thread } = yield* openedBefore;
      policy.limit = "ask";
      yield* thread.startTurn("first").pipe(Effect.forkScoped);
      yield* fake.takeRequest("prompt");
      assert.lengthOf(launches, 2);
      assert.isTrue(isLimited(launches[1]));
      assert.equal(fake.requestsOf("switch_session")[0]?.["sessionPath"], sessionFile);
      assert.isEmpty(before.requestsOf("prompt"));
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect.each([
    ["failed", "ask"],
    ["failed", "anywhere"],
    ["found Pi broken", "ask"],
    ["found Pi broken", "anywhere"],
    ["was cut off", "ask"],
    ["was cut off", "anywhere"],
  ] as const)(
    "puts Pi back on the thread's session when the restart %s and the next turn is under %s",
    ([end, limit]) =>
      Effect.gen(function* () {
        const { policy, fake, launches, thread } = yield* openedBefore;
        policy.limit = "ask";
        let release = Effect.void;
        if (end === "failed") {
          fake.vetoNextSwitch();
          const error = yield* Effect.flip(thread.startTurn("first"));
          assert.include(error.cause, { detail: "A Pi extension cancelled the session switch" });
        } else if (end === "found Pi broken") {
          policy.broken = true;
          yield* Effect.flip(thread.startTurn("first"));
          yield* Effect.yieldNow.pipe(Effect.repeat({ times: 200 }));
          policy.broken = false;
        } else {
          fake.deferNextLifecycle("switch_session");
          const first = yield* thread.startTurn("first").pipe(Effect.forkScoped);
          const { id } = yield* fake.takeRequest("switch_session");
          release = fake.emit({
            type: "response",
            id,
            command: "switch_session",
            success: true,
            data: { cancelled: false },
          });
          yield* Fiber.interrupt(first);
        }
        policy.limit = limit;
        yield* thread.startTurn("second").pipe(Effect.forkScoped);
        // Not before Pi says that it is on the thread's session.
        if (end === "was cut off") {
          yield* Effect.yieldNow.pipe(Effect.repeat({ times: 200 }));
          assert.isEmpty(fake.requestsOf("prompt"));
        }
        yield* release;
        yield* fake.takeRequest("prompt").pipe(Effect.timeout("2 seconds"), TestClock.withLive);
        const switches = fake.requestsOf("switch_session");
        assert.lengthOf(switches, end === "failed" ? 2 : 1);
        for (const { sessionPath } of switches) assert.equal(sessionPath, sessionFile);
        assert.equal(isLimited(launches.at(-1)), limit === "ask" || end === "was cut off");
      }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  const SESSION_CHANGES = ["switch_session", "new_session", "fork", "prompt"];
  const target = ThreadId.make("pi-target");
  it.effect.each(["ensure", "resume", "rollback", "fork"] as const)(
    "applies the limit before it uses a Pi opened earlier to %s a thread",
    (operation) =>
      Effect.gen(function* () {
        const use = (opened: Effect.Success<typeof openedBefore>) =>
          ({
            ensure: opened.harness.ensureThread({ threadId: target }).pipe(Effect.asVoid),
            resume: opened.thread.resume().pipe(Effect.asVoid),
            rollback: opened.thread.rollback().pipe(Effect.asVoid),
            fork: opened.thread.fork({ targetThreadId: target }).pipe(Effect.asVoid),
          })[operation];

        const opened = yield* openedBefore;
        const { policy, before, fake, launches } = opened;
        const changes = (pi: typeof fake) =>
          SESSION_CHANGES.flatMap((type) => pi.requestsOf(type)).length;
        policy.limit = "ask";
        // A fork belongs to its new thread, whose project can have a limit of its own.
        if (operation === "fork" || operation === "ensure") policy.only = target;
        yield* use(opened);
        assert.equal(changes(before), 0);
        // A copy for the fork, then the new live Pi.
        assert.lengthOf(launches, operation === "fork" ? 3 : 2);
        for (const args of launches.slice(1)) assert.isTrue(isLimited(args), args.join(" "));
        assert.equal(changes(fake), 1);
        // Once is enough.
        yield* use(opened);
        assert.lengthOf(launches, operation === "fork" ? 4 : 2);

        const stopped = yield* openedBefore;
        stopped.policy.limit = "only";
        const error = yield* Effect.flip(use(stopped));
        assert.include(error.cause, { detail: piMcpConfig.NO_SANDBOX });
        assert.equal(changes(stopped.before), 0);
        assert.lengthOf(stopped.launches, 1);
      }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect("does not wait for work that the restart under the limit ended", () =>
    Effect.gen(function* () {
      const { policy, before, fake, launches, offers, harness, thread } = yield* openedBefore;
      yield* before.emit({ type: "agent_start" });
      yield* Effect.yieldNow.pipe(Effect.repeat({ until: () => offers.length > 0 }));
      assert.isTrue(yield* harness.session.hasPendingBackgroundWork!);
      policy.limit = "ask";
      // T3 starts this turn only to show the work Pi began by itself. That work is gone.
      const turn = yield* thread.startTurn("", {
        createdBy: "agent",
        creationSource: "provider",
      });
      const end = yield* turn
        .awaitTerminal()
        .pipe(Effect.timeoutOption("2 seconds"), TestClock.withLive);
      assert.equal(Option.getOrUndefined(end)?.status, "completed");
      assert.isEmpty(fake.requestsOf("prompt"));
      assert.lengthOf(launches, 2);
      assert.isFalse(yield* harness.session.hasPendingBackgroundWork!);
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect("applies the limit to command lookups and helper texts in the project", () =>
    Effect.gen(function* () {
      const settings = {
        enabled: true,
        binaryPath: "pi",
        launchArgs: "--approve",
        customModels: [],
      };
      const uses = {
        lookup: (at: PiFolderPolicyAt) =>
          discoverPiCommandsForCwd(settings, {}, "/project").pipe(
            Effect.provideService(PiFolderPolicyAt, at),
            Effect.exit,
            Effect.map(String),
          ),
        text: (at: PiFolderPolicyAt) =>
          makePiTextGeneration(settings, {}).pipe(
            Effect.provideService(PiFolderPolicyAt, at),
            Effect.flatMap((text) =>
              text.generateThreadTitle({
                cwd: "/project",
                message: "hello",
                modelSelection: createModelSelection(PI_INSTANCE_ID, "default"),
              }),
            ),
            Effect.exit,
            Effect.map(String),
          ),
      };
      for (const use of Object.values(uses)) {
        const launch = Effect.fnUntraced(function* (at: PiFolderPolicyAt) {
          const fake = yield* makeFakePi();
          const exit = yield* use(at).pipe(
            Effect.timeoutOption("1 second"),
            TestClock.withLive,
            Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, fake.spawner),
          );
          return { args: fake.lastSpawn().args, exit: Option.getOrElse(exit, () => "") };
        });
        const asked: string[] = [];
        const limited = yield* launch((cwd) => {
          asked.push(cwd);
          return Effect.succeed({ limit: "ask", roots: [] });
        });
        assert.deepEqual(asked, ["/project"]);
        assert.isTrue(isLimited(limited.args));
        const free = yield* launch(hostPiFolderPolicy({ piFolderPolicyAt: noPiFolderLimit }));
        assert.include(free.args, "--approve");
        assert.notInclude(free.args, "--no-approve");
        // A host that cannot tell, and a limit T3 cannot hold, start nothing.
        const unknown = yield* launch(hostPiFolderPolicy({}));
        const only = yield* launch(() => Effect.succeed({ limit: "only", roots: [] }));
        assert.isEmpty([...unknown.args, ...only.args]);
        assert.include(unknown.exit, "cannot verify");
        assert.include(only.exit, "verified operating system sandbox");
      }
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect("takes the limit for lookups and helper texts from the server", () =>
    Effect.gen(function* () {
      const host = yield* ProviderHost.ProviderHost;
      const fake = yield* makeFakePi();
      const cwds: string[] = [];
      const instance = yield* PiDriver.create({
        instanceId: PI_INSTANCE_ID,
        displayName: undefined,
        environment: [],
        enabled: true,
        config: { enabled: true, binaryPath: "pi", launchArgs: "", customModels: [] },
      }).pipe(
        Effect.provideService(ProviderHost.ProviderHost, {
          ...host,
          piFolderPolicyAt: (cwd) => {
            cwds.push(cwd);
            return Effect.succeed({ limit: "only", roots: [] });
          },
        }),
        Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, fake.spawner),
      );
      const title = yield* Effect.exit(
        instance.textGeneration.generateThreadTitle({
          cwd: "/project",
          message: "hello",
          modelSelection: createModelSelection(PI_INSTANCE_ID, "default"),
        }),
      );
      const lookup = yield* Effect.exit(instance.snapshotForCwd!("/project"));
      assert.isTrue(Exit.isFailure(title) && Exit.isFailure(lookup));
      assert.deepEqual(cwds, ["/project", "/project"]);
    }).pipe(Effect.scoped, Effect.provide(driverLayer)),
  );

  it.effect("starts a copy of the session without project files too", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const dir = yield* fs.makeTempDirectoryScoped();
      const session = `${dir}/live.jsonl`;
      yield* fs.writeFileString(
        session,
        JSON.stringify({ type: "session", version: 3, id: "s", cwd: dir }) + "\n",
      );
      const fake = yield* makeFakePi({ initialSessionFile: session });
      const copy = yield* makeFakePi({
        onPrompt: (_record, emit) =>
          Effect.forEach(
            [
              pi.assistantStart,
              pi.textEnd("add tests for subtract"),
              pi.assistantEnd("add tests for subtract"),
              pi.settled(),
            ],
            (event) => emit(event),
            { discard: true },
          ),
      });
      const harness = yield* AdapterHarness.open(
        yield* makeFakePiAdapter(fake, { forkFake: copy }),
        {
          threadId: ThreadId.make("pi-copy"),
          model: "openai/model-a",
          promptSuggestions: Effect.succeed(true),
          folderPolicy: () => Effect.succeed({ limit: "ask", roots: [dir] }),
        },
      );
      const thread = yield* harness.ensureThread();
      yield* thread.startTurn("Review this change.");
      yield* fake.takeRequest("prompt");
      yield* fake.emitTurnEnd();
      yield* harness.awaitEventOf("prompt_suggestion.updated");
      assert.include(copy.lastSpawn().args, "--fork");
      assert.include(copy.lastSpawn().args, "--no-approve");
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );

  it.effect("says why Pi stopped when a saved limit cannot be read", () =>
    Effect.gen(function* () {
      const error = yield* AdapterHarness.open(yield* makeFakePiAdapter(yield* makeFakePi()), {
        folderPolicy: () =>
          Effect.succeed({ limit: "only", roots: [], stopped: "settings.json: piFolderLimit" }),
      }).pipe(Effect.flip);
      assert.include(error.message, "settings.json: piFolderLimit");
    }).pipe(Effect.scoped, Effect.provide(AdapterHarness.testLayer())),
  );
});
