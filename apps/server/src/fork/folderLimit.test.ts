// Fork (issue 3229): "Only the project". One test per behaviour; the real Codex and Claude run the
// same paths on Linux, Mac and Windows in fork-kit/small-folder-switch.
// oxlint-disable effecttsgo/node-builtin-import -- real folders and links on this computer
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { ProjectId, ProviderDriverKind } from "@t3tools/contracts";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { afterAll, beforeAll } from "vite-plus/test";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettingsModule from "../serverSettings.ts";
import { claudeToolDecision, loosensSandbox } from "./claudeFolderLimit.ts";
import { limitedCodexPolicy } from "./codexFolderLimit.ts";
import { canSandboxCommands, folderLimitRefusal, folderLimitPart } from "./folderLimit.ts";
import { filePlace } from "./folderLimitPaths.ts";
import * as McpFolderLimit from "./mcpFolderLimit.ts";

const PROJECT = ProjectId.make("limited");
const OTHER = ProjectId.make("other");
const CODEX = ProviderDriverKind.make("codex");
const PI = ProviderDriverKind.make("pi");

let base = "";
let project = "";
let outside = "";
beforeAll(() => {
  base = NodeFS.realpathSync(NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "folder-limit-")));
  project = NodePath.join(base, "project");
  outside = NodePath.join(base, "outside");
  NodeFS.mkdirSync(NodePath.join(project, ".git"), { recursive: true });
  NodeFS.mkdirSync(outside);
  NodeFS.writeFileSync(NodePath.join(project, "a.txt"), "a");
  NodeFS.writeFileSync(NodePath.join(outside, "hard.txt"), "a");
  NodeFS.linkSync(NodePath.join(outside, "hard.txt"), NodePath.join(project, "hard.txt"));
  // A junction: Windows makes those without extra rights.
  NodeFS.symlinkSync(outside, NodePath.join(project, "link"), "junction");
  NodeFS.symlinkSync(NodePath.join(base, "gone"), NodePath.join(project, "dangling"), "junction");
});
afterAll(() => NodeFS.rmSync(base, { recursive: true, force: true }));

const policyFor = (cwd: string | null) =>
  ProviderAdapter.ProviderAdapterRuntimePolicy.make({
    runtimeMode: "full-access",
    interactionMode: "default",
    cwd,
  });
const settingsLayer = (folderLimit?: "only" | "anywhere") =>
  ServerSettingsModule.layerTest({
    projectSettingsOverrides: folderLimit === undefined ? {} : { [PROJECT]: { folderLimit } },
  });
const resolve = Effect.fnUntraced(function* (projectId: ProjectId, cwd: string | null) {
  const server = yield* ServerSettingsModule.ServerSettingsService;
  const policy = policyFor(cwd);
  return { ...policy, ...(yield* folderLimitPart(server, { projectId }, policy, undefined)) };
});
const layerConfig = ServerConfig.layerTest(process.cwd(), { prefix: "folder-limit-" }).pipe(
  Layer.provideMerge(Layer.merge(NodeServices.layer, NodeCrypto.layer)),
);

describe("the choice, read before every message", () => {
  it.effect("limits only the project that has it, to its folder and Git", () =>
    Effect.gen(function* () {
      assert.isUndefined((yield* resolve(OTHER, project)).folderLimit);
      const { folderLimit: limit, environment } = yield* resolve(PROJECT, project);
      assert.deepEqual(limit?.roots, [project]);
      assert.deepEqual(limit?.git, [NodePath.join(project, ".git")]);
      assert.isUndefined(limit?.stopped);
      // A changed choice or mode changes this, and with it the process that Claude reuses.
      assert.isDefined(environment?.T3CODE_FOLDER_LIMIT);
      assert.isUndefined(folderLimitRefusal({ folderLimit: limit }, CODEX));
      assert.include(
        folderLimitRefusal({ folderLimit: limit }, PI)?.reason,
        "cannot stay inside a project, so it does not start here. Choose another agent or Anywhere.",
      );
    }).pipe(Effect.provide(Layer.merge(settingsLayer("only"), layerConfig))),
  );

  it.effect("stops every agent when the folder is gone or holds T3 Code's own settings", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      for (const cwd of [null, NodePath.join(base, "gone"), NodePath.dirname(config.settingsPath)])
        assert.isDefined(folderLimitRefusal(yield* resolve(PROJECT, cwd), CODEX), String(cwd));
    }).pipe(Effect.provide(Layer.merge(settingsLayer("only"), layerConfig))),
  );

  it.effect.each([
    { text: '{"projectSettingsOverrides":{"limited":{"folderLimit":"only"}', stops: true },
    { text: '{"projectSettingsOverrides":{"limited":{', stops: false },
    { text: '{"projectSettingsOverrides":{"limited":{"folderLimit":"later"}}}', stops: false },
  ])("reads the settings file $text", ({ text, stops }) =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      NodeFS.mkdirSync(NodePath.dirname(config.settingsPath), { recursive: true });
      NodeFS.writeFileSync(config.settingsPath, text);
      const limited = yield* resolve(PROJECT, project);
      assert.equal(folderLimitRefusal(limited, CODEX) !== undefined, stops);
      // A value of a newer version is a limit, never none.
      assert.equal(limited.folderLimit !== undefined, text.includes("folderLimit"));
    }).pipe(
      Effect.provide(
        ServerSettingsModule.layer.pipe(
          Layer.provide(ServerSecretStore.layer),
          Layer.provide(ManagedPolicy.layerTest()),
          Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
          Layer.provideMerge(Layer.fresh(layerConfig)),
        ),
      ),
    ),
  );

  it("counts a worktree's Git folder only when that folder points back", async () => {
    const tree = NodePath.join(base, "tree");
    const own = NodePath.join(base, "main", ".git", "worktrees", "tree");
    NodeFS.mkdirSync(tree);
    NodeFS.mkdirSync(own, { recursive: true });
    NodeFS.writeFileSync(NodePath.join(tree, ".git"), `gitdir: ${own}\n`);
    const git = () =>
      resolve(PROJECT, tree).pipe(
        Effect.map((policy) => policy.folderLimit?.git),
        Effect.provide(Layer.merge(settingsLayer("only"), layerConfig)),
        Effect.runPromise,
      );
    NodeFS.writeFileSync(NodePath.join(own, "gitdir"), NodePath.join(project, ".git"));
    assert.deepEqual(await git(), []);
    NodeFS.writeFileSync(NodePath.join(own, "gitdir"), `${NodePath.join(tree, ".git")}\n`);
    assert.deepEqual(await git(), [NodePath.join(base, "main", ".git"), own]);
  });
});

describe("files", () => {
  const place = (written: string) => filePlace(written, project, [project]);

  it("is inside only when the real path is", async () => {
    for (const inside of ["a.txt", "new/folder/b.txt", NodePath.join(project, "a.txt")])
      assert.deepEqual(await place(inside), { place: "inside", runsLater: false, linked: false });
    for (const out of [
      NodePath.join(outside, "b.txt"),
      "../outside/b.txt",
      "link/b.txt",
      "dangling",
      "dangling/b.txt",
      `${project}-2/b.txt`,
    ])
      assert.equal((await place(out)).place, "outside", out);
  });

  it("marks what acts later and what has a second name", async () => {
    assert.deepInclude(await place("sub/.GIT/hooks/pre-commit"), { runsLater: true });
    assert.deepInclude(await place("t3.json"), { runsLater: true });
    assert.deepInclude(await place("hard.txt"), { linked: true });
  });
});

describe("Claude", () => {
  const places = { configDir: "/claude", attachmentsDir: "/attachments", t3Servers: ["t3-code"] };
  const decide = async (tool: string, input: Record<string, unknown>, sandboxed = true) => {
    const limit = { mode: "full-access" as const, roots: [project], git: [] };
    const call = { tool, input, cwd: project };
    return (await claudeToolDecision(limit, places, sandboxed, call))?.decision;
  };

  it("keeps file tools inside, lets commands run only in the sandbox, and asks for the rest", async () => {
    const file = NodePath.join(outside, "b.txt");
    assert.equal(await decide("Write", { file_path: file }), "deny");
    assert.equal(await decide("Edit", { file_path: "link/b.txt" }), "deny");
    assert.equal(await decide("Read", { file_path: file }), "deny");
    assert.equal(await decide("Glob", { pattern: "../**" }), "deny");
    assert.isUndefined(await decide("Write", { file_path: "new.txt" }));
    assert.equal(await decide("Write", { file_path: ".claude/settings.json" }), "ask");
    assert.equal(await decide("Write", { file_path: "hard.txt" }), "ask");
    assert.isUndefined(await decide("Bash", { command: "ls" }));
    assert.equal(await decide("Bash", { command: "ls", dangerouslyDisableSandbox: true }), "ask");
    assert.equal(await decide("Bash", { command: "ls" }, false), "ask");
    assert.equal(await decide("mcp__other__write", {}), "ask");
    assert.isUndefined(await decide("mcp__t3-code__t3_thread_list", {}));
    assert.equal(await decide("ANewTool", {}), "ask");
    assert.equal(await decide("constructor", {}), "ask");
  });

  it("sees settings that open the sandbox", () => {
    assert.isFalse(
      loosensSandbox({ sandbox: { enabled: true }, permissions: { allow: ["Bash"] } }),
    );
    assert.isTrue(loosensSandbox({ sandbox: { excludedCommands: ["git"] } }));
    assert.isTrue(loosensSandbox({ sandbox: { filesystem: { allowWrite: ["~/"] } } }));
    assert.isTrue(loosensSandbox({ permissions: { allow: ["Edit(//tmp/**)"] } }));
    assert.isTrue(loosensSandbox({ permissions: { additionalDirectories: ["../other"] } }));
  });
});

it("gives Codex its sandbox where that holds, and asks elsewhere", () => {
  const folderLimit = {
    mode: "full-access" as const,
    roots: ["/p"],
    git: ["/p/.git"],
    scratch: "/s",
  };
  const policy = { ...policyFor("/p"), folderLimit };
  const held = limitedCodexPolicy(policy, true);
  assert.equal(held.runtimeMode, "auto-accept-edits");
  assert.deepInclude(held.sandboxPolicy, {
    type: "workspaceWrite",
    writableRoots: ["/p", "/p/.git", "/s"],
    excludeSlashTmp: true,
    excludeTmpdirEnvVar: true,
  });
  const asks = limitedCodexPolicy(policy, false);
  assert.equal(asks.runtimeMode, "approval-required");
  assert.isUndefined(asks.sandboxPolicy);
  // WSL's commands can start Windows programs, which no Linux sandbox holds.
  assert.isFalse(canSandboxCommands("linux", "6.6.87-microsoft-standard-WSL2"));
  assert.isFalse(canSandboxCommands("win32", "10.0.26100"));
  assert.isTrue(canSandboxCommands("linux", "6.8.0-generic"));
});

describe("T3's own tools", () => {
  const projects: Record<string, string> = { sibling: PROJECT, foreign: OTHER, task: PROJECT };
  /** Whether the call reaches the tool. */
  const runs = (tool: string, args: object) =>
    McpFolderLimit.outsideProject(
      {
        projectId: PROJECT,
        environmentId: Effect.succeed("here"),
        projectOfThread: (id) => Effect.succeed(projects[id]),
        projectOfTask: (id) => Effect.succeed(projects[id]),
        repositories: Effect.succeed(["github.com/me/app"]),
        roots: Effect.sync(() => [project]),
      },
      tool,
      args,
    ).pipe(Effect.map((reason) => reason === undefined));

  it.effect("stay with this project's threads, tasks, pull requests and files", () =>
    Effect.gen(function* () {
      const url = (repository: string) => `https://github.com/${repository}/pull/1`;
      const open: ReadonlyArray<readonly [string, object]> = [
        ["t3_thread_send", { threadId: "sibling", message: "a" }],
        ["delegate_task", { task: "a", projectId: PROJECT, environmentId: "here" }],
        ["run_scheduled_task_now", { taskId: "task" }],
        ["pull_request_read", { repository: "me/app", number: 1 }],
        ["link_pull_request", { url: url("me/app") }],
        ["html_render", { path: "a.html" }],
        ["preview_open", { path: "/settings" }],
      ];
      const closed: ReadonlyArray<readonly [string, object]> = [
        ["t3_thread_send", { threadId: "foreign", message: "a" }],
        ["t3_thread_send", { threadId: "unknown", message: "a" }],
        ["t3_thread_launch", { projectId: OTHER }],
        ["t3_thread_launch", { worktreePath: outside }],
        ["create_threads", { threads: [{ prompt: "a", projectId: OTHER }] }],
        ["delegate_task", { task: "a", environmentId: "there" }],
        ["t3_thread_list", { allProjects: true }],
        ["run_scheduled_task_now", { taskId: "foreign-task" }],
        ["pull_request_merge", { repository: "me/other", number: 1 }],
        ["pull_request_read", { repository: "app", number: 1 }],
        ["link_pull_requests", { urls: [url("me/app"), url("me/app-2")] }],
        ["html_render", { path: NodePath.join(outside, "a.html") }],
        // Its own limit, the project's folder, tool servers, other machines, and what is new.
        ["t3_project_update", { projectId: PROJECT }],
        ["t3_mcp_server_update", {}],
        ["t3_environment_link", {}],
        ["t3_thread_handoff", {}],
        ["a_new_tool", {}],
      ];
      for (const [tool, args] of open) assert.isTrue(yield* runs(tool, args), tool);
      for (const [tool, args] of closed)
        assert.isFalse(yield* runs(tool, args), `${tool} ${Object.keys(args).join()}`);
    }),
  );
});
