// oxlint-disable effecttsgo/node-builtin-import -- Builds hostile repositories and reads T3's own source.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeUtil from "node:util";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CheckpointRef, type GitCommandError, type VcsError } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as ForkOwnGit from "./forkOwnGit.ts";
import { gitSubcommandIndex, parseGitPrograms, startsNothing } from "./forkOwnGitRules.ts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ServerConfig from "../config.ts";
import * as GitVcsDriver from "./GitVcsDriver.ts";
import * as VcsProcess from "./VcsProcess.ts";

const layer = Layer.mergeAll(GitVcsDriver.layerVcs, GitVcsDriver.layer).pipe(
  Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-own-git-" })),
  Layer.provideMerge(VcsProcess.layer),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);

const execFile = NodeUtil.promisify(NodeChildProcess.execFile);
const checkpoint = (name: string) => CheckpointRef.make(`refs/t3/checkpoints/own/${name}`);

/** A temporary folder, a `git` a person would type, and programs that write down that they ran. */
const fixture = Effect.acquireRelease(
  Effect.sync(() => {
    const root = NodeFS.realpathSync(
      NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-own-git-")),
    );
    const log = NodePath.join(root, "ran.log");
    const slashes = (file: string) => file.replaceAll("\\", "/");
    return {
      root,
      git: (cwd: string, ...args: string[]) =>
        Effect.promise(() =>
          execFile("git", ["-c", "user.name=T", "-c", "user.email=t@example.com", ...args], {
            cwd,
          }),
        ).pipe(Effect.map(({ stdout }) => stdout)),
      write: (cwd: string, file: string, text: string) => {
        NodeFS.mkdirSync(NodePath.dirname(NodePath.join(cwd, file)), { recursive: true });
        NodeFS.writeFileSync(NodePath.join(cwd, file), text);
      },
      read: (cwd: string, file: string) => NodeFS.readFileSync(NodePath.join(cwd, file), "utf8"),
      program: (name: string, body = "cat", folder = "programs") => {
        const file = NodePath.join(root, folder, name);
        NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
        NodeFS.writeFileSync(file, `#!/bin/sh\necho ${name} >> '${slashes(log)}'\n${body}\n`, {
          mode: 0o755,
        });
        return slashes(file);
      },
      /** What ran since the last call. */
      ran: () => {
        const names = NodeFS.existsSync(log)
          ? NodeFS.readFileSync(log, "utf8").trim().split("\n")
          : [];
        NodeFS.rmSync(log, { force: true });
        return [...new Set(names)].sort();
      },
    };
  }),
  ({ root }) => Effect.sync(() => NodeFS.rmSync(root, { recursive: true, force: true })),
);

it.effect("Git that T3 starts on its own starts no program that the settings name", () =>
  Effect.gen(function* () {
    const { root, git, write, program, ran } = yield* fixture;
    const repo = NodePath.join(root, "repo");
    const inner = NodePath.join(root, "inner");
    const remote = NodePath.join(root, "remote.git");
    for (const folder of [repo, inner]) {
      NodeFS.mkdirSync(folder);
      yield* git(folder, "init", "-q");
    }
    yield* git(root, "init", "-q", "--bare", remote);
    write(inner, ".gitattributes", "*.y filter=inner\n");
    write(inner, "b.y", "1\n");
    yield* git(inner, "add", ".");
    yield* git(inner, "commit", "-qm", "inner");
    write(repo, ".gitattributes", "*.x filter=a.b=c diff=named merge=named\n");
    write(repo, "a.x", "1\n");
    yield* git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", inner, "sub");
    // A second one that `.gitmodules` does not name.
    yield* git(repo, "clone", "-q", inner, "embedded");
    yield* git(repo, "add", ".");
    yield* git(repo, "commit", "-qm", "one");
    yield* git(repo, "remote", "add", "origin", remote);
    yield* git(repo, "push", "-qu", "origin", "HEAD");

    // Each setting names a program. Nothing of it is in `.git` of a fresh clone.
    for (const event of [
      "post-checkout",
      "post-index-change",
      "pre-auto-gc",
      "reference-transaction",
    ])
      program(event, "cat >/dev/null", "hooks");
    const settings: ReadonlyArray<readonly [string, string]> = [
      ["core.fsmonitor", program("fsmonitor", "exit 1")],
      ["core.alternateRefsCommand", program("alternate-refs")],
      ["core.hooksPath", NodePath.join(root, "hooks").replaceAll("\\", "/")],
      ["diff.external", program("external-diff")],
      ["diff.named.command", program("diff-driver")],
      ["diff.named.textconv", program("textconv", 'cat "$1"')],
      ["merge.named.driver", program("merge-driver", "exit 1")],
      ["filter.a.b=c.clean", program("clean")],
      ["filter.a.b=c.smudge", program("smudge")],
      ["filter.a.b=c.required", "true"],
      ["gpg.program", program("gpg")],
      ["log.showSignature", "true"],
    ];
    // Written as a file: `git config` cannot name a section with a `=` on older versions.
    NodeFS.appendFileSync(
      NodePath.join(repo, ".git", "config"),
      settings
        .map(([key, value]) => {
          const [section, name, setting] = [
            key.slice(0, key.indexOf(".")),
            key.slice(key.indexOf(".") + 1, key.lastIndexOf(".")),
            key.slice(key.lastIndexOf(".") + 1),
          ];
          const head =
            name === "" || key.split(".").length === 2 ? section : `${section} "${name}"`;
          return `[${head}]\n\t${setting} = "${value}"\n`;
        })
        .join(""),
    );
    NodeFS.writeFileSync(
      NodePath.join(repo, ".git", "objects", "info", "alternates"),
      `${NodePath.join(inner, ".git", "objects").replaceAll("\\", "/")}\n`,
    );
    for (const folder of ["sub", "embedded"])
      yield* git(
        NodePath.join(repo, folder),
        "config",
        "filter.inner.clean",
        program(`clean-${folder}`),
      );

    const driver = yield* GitVcsDriver.makeVcsDriverShape();
    const core = yield* GitVcsDriver.GitVcsDriver;
    const { checkpoints } = driver;
    // Git reads a file again, through its filter, when only its time changed.
    let seconds = 1_000_000_000;
    const touch = Effect.sync(() => {
      seconds++;
      for (const file of ["a.x", "sub/b.y", "embedded/b.y"])
        NodeFS.utimesSync(NodePath.join(repo, file), seconds, seconds);
    });

    // The settings work: what a person types does start the programs.
    yield* touch;
    yield* git(repo, "status");
    const typed = ran();
    for (const name of ["fsmonitor", "clean", "clean-sub", "clean-embedded"])
      assert.include(typed, name);

    const own: ReadonlyArray<
      readonly [string, Effect.Effect<unknown, VcsError | GitCommandError>]
    > = [
      ["prepare", checkpoints.prepareCheckpoint?.(repo) ?? Effect.void],
      ["clean head", checkpoints.resolveCleanHead(repo)],
      ["capture", checkpoints.captureCheckpoint({ cwd: repo, checkpointRef: checkpoint("0") })],
      [
        "capture again",
        Effect.suspend(() => {
          write(repo, "a.x", "2\n");
          write(repo, "new.x", "new\n");
          return checkpoints.captureCheckpoint({
            cwd: repo,
            checkpointRef: checkpoint("1"),
            previousCheckpointRef: checkpoint("0"),
          });
        }),
      ],
      [
        "diff",
        checkpoints.diffCheckpoints({
          cwd: repo,
          fromCheckpointRef: checkpoint("0"),
          toCheckpointRef: checkpoint("1"),
          ignoreWhitespace: false,
        }),
      ],
      ["status", core.statusDetails(repo)],
      ["fetch for the status", core.statusDetailsRemote(repo)],
      ["review", core.getReviewDiffPreview({ cwd: repo })],
      ["ignored files", driver.filterIgnoredPaths(repo, ["a.x"])],
      ["file list", driver.listWorkspaceFiles(repo)],
      ["restore", checkpoints.restoreCheckpoint({ cwd: repo, checkpointRef: checkpoint("0") })],
      [
        "merge again",
        driver.execute({
          operation: "test",
          cwd: repo,
          args: ["merge-tree", "--write-tree", "HEAD", "HEAD"],
          allowNonZeroExit: true,
        }),
      ],
      [
        "delete",
        checkpoints.deleteCheckpointRefs({
          cwd: repo,
          checkpointRefs: [checkpoint("0"), checkpoint("1")],
        }),
      ],
    ];
    for (const [name, step] of own) {
      yield* touch;
      yield* step;
      assert.deepEqual(ran(), [], `${name} started a program`);
    }

    // What someone asked for keeps its hooks and filters.
    write(repo, "a.x", "3\n");
    yield* core.execute({
      operation: "test",
      cwd: repo,
      args: ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qam", "two"],
    });
    assert.includeMembers(ran(), ["clean", "reference-transaction"]);
  }).pipe(Effect.scoped, Effect.provide(layer)),
);

it.effect("a checkpoint of files with an unknown filter restores every byte", () =>
  Effect.gen(function* () {
    const { root, git, write, read, program, ran } = yield* fixture;
    const repo = NodePath.join(root, "repo");
    NodeFS.mkdirSync(repo);
    yield* git(repo, "init", "-q");
    // Loses what follows `#`, as a filter that strips notebook output does.
    yield* git(repo, "config", "filter.strip.clean", program("clean", "sed 's/#.*//'"));
    yield* git(repo, "config", "filter.strip.smudge", program("smudge", "sed 's/$/@/'"));
    write(repo, ".gitattributes", "*.nb filter=strip\n*.eq filter=a=b\n");
    NodeFS.appendFileSync(
      NodePath.join(repo, ".git", "config"),
      `[filter "a=b"]\n\tclean = "${program("clean-eq", "sed 's/#.*//'")}"\n`,
    );
    write(repo, "a.nb", "one#kept\n");
    write(repo, "ü.nb", "two#kept\r\n");
    write(repo, "a.eq", "three#kept\n");
    write(repo, "crlf.txt", "a\r\nb\n");
    yield* git(repo, "add", ".");
    yield* git(repo, "commit", "-qm", "one");
    const { checkpoints } = yield* GitVcsDriver.makeVcsDriverShape();
    const files = ["a.nb", "ü.nb", "a.eq", "crlf.txt"];
    const capture = (name: string) =>
      checkpoints.captureCheckpoint({ cwd: repo, checkpointRef: checkpoint(name) });
    const restore = (name: string) =>
      checkpoints.restoreCheckpoint({ cwd: repo, checkpointRef: checkpoint(name) });
    ran();

    // Git calls the folder clean, and HEAD does not hold these files as they are.
    assert.isNull(yield* checkpoints.resolveCleanHead(repo));
    yield* capture("0");
    const first = files.map((file) => read(repo, file));
    write(repo, "a.nb", "one#changed\n");
    // The next one of a thread starts from the index the first one kept.
    yield* capture("1");
    for (const file of files) write(repo, file, "gone\n");
    yield* restore("1");
    assert.deepEqual(
      files.map((file) => read(repo, file)),
      ["one#changed\n", ...first.slice(1)],
    );
    yield* restore("0");
    assert.deepEqual(
      files.map((file) => read(repo, file)),
      first,
    );
    assert.deepEqual(ran(), []);

    // One from before this rule holds what the filter made, so restoring it needs the filter.
    const tree = (yield* git(repo, "rev-parse", "HEAD^{tree}")).trim();
    const old = (yield* git(repo, "commit-tree", tree, "-p", "HEAD", "-m", "t3 checkpoint")).trim();
    yield* git(repo, "update-ref", checkpoint("old"), old);
    NodeFS.rmSync(NodePath.join(repo, "a.nb"));
    yield* restore("old");
    assert.strictEqual(read(repo, "a.nb"), "one@\n");
  }).pipe(Effect.scoped, Effect.provide(layer)),
);

it.effect("nobody can put a hook where T3 says there is none", () =>
  Effect.gen(function* () {
    const folder = yield* ForkOwnGit.noHooksPath;
    // On Windows this worked for `/dev/null`.
    assert.throws(() => NodeFS.mkdirSync(NodePath.join(folder, "x"), { recursive: true }));

    // A caller's own `/dev/null` is replaced too, also in a command someone asked for.
    const env = { GIT_CONFIG_COUNT: "1", GIT_CONFIG_KEY_0: "core.hooksPath" };
    const guarded = yield* ForkOwnGit.guardProcess(
      {
        operation: "test",
        command: "git",
        cwd: NodeOS.tmpdir(),
        args: ["-c", "core.hooksPath=/dev/null", "worktree", "add", "a"],
        env: { ...env, GIT_CONFIG_VALUE_0: "/dev/null" },
      },
      () => Effect.succeed({ code: 1, stdout: "" }),
      VcsProcess.gitConfigEnv,
    ).pipe(
      Effect.provideService(HostProcess.Platform, "win32"),
      Effect.provideService(HostProcess.Environment, { SystemRoot: "D:\\Windows" }),
    );
    const none = "D:/Windows/System32/ntdll.dll";
    assert.deepEqual(guarded.args.slice(0, 2), ["-c", `core.hooksPath=${none}`]);
    assert.deepEqual(guarded.env, { ...env, GIT_CONFIG_VALUE_0: none });
  }),
);

it("only the exact commands of Git LFS and git-crypt are known filters", () => {
  const unknown = (...settings: string[]) =>
    parseGitPrograms(settings.map((setting) => setting.replace("=", "\n")).join("\0")).filters;
  const lfs = [
    "filter.lfs.clean=git-lfs clean -- %f",
    "filter.lfs.smudge=git-lfs smudge -- %f",
    "filter.lfs.process=git-lfs filter-process",
  ];
  assert.deepEqual(unknown(...lfs, 'filter.git-crypt.clean="/usr/bin/git-crypt" clean'), []);
  for (const clean of [
    "./git-lfs clean -- %f",
    "git-lfs clean -- %f; tools/x",
    "git lfs clean -- %f",
    '"/home/a/project/git-crypt" clean',
    "python -m nbstripout",
  ])
    assert.deepEqual(unknown(`filter.a.clean=${clean}`), ["a"], clean);
  // Git LFS starts these itself.
  assert.deepEqual(unknown(...lfs, "lfs.extension.x.clean=tools/x"), ["lfs"]);
});

/**
 * Files that start Git without `VcsProcess` or the Git driver, so without the guard. They may only
 * use commands that start nothing, or `ownGitArgs`.
 */
const DIRECT = [
  "apps/server/src/cli/thread.ts",
  "apps/server/src/fork/reviewRules/lensStartServer.ts",
  "apps/server/src/project/AgentSessionScanner.ts",
  "apps/server/src/project/RepositoryIdentityResolver.ts",
  "apps/server/src/project/worktreeContainer.ts",
  "packages/provider-cursor/src/server/workspaceMcpServers.ts",
];

/** Where the guard is. */
const GUARD = new Set([
  "apps/server/src/vcs/GitVcsDriverCore.ts",
  "apps/server/src/vcs/forkOwnGit.ts",
]);

/** `["a", ...b, c]`. Each item ends before a comma, so a list that never closes is given up at once. */
const LIST =
  /(?<![\w>\])])\[\s*((?:"[^"]*"|(?:\.{3})?\w+\b)(?:\s*,\s*(?:"[^"]*"|(?:\.{3})?\w+\b))*)\s*,?\s*\]/g;

it("every place in the source that starts Git is guarded, or starts nothing", () => {
  const top = NodePath.resolve(import.meta.dirname, "../../../..");
  const folders = [
    "apps/server/src",
    "apps/desktop/src",
    ...NodeFS.readdirSync(NodePath.join(top, "packages")).map((name) => `packages/${name}/src`),
  ];
  const direct = new Set<string>();
  const unsafe: string[] = [];
  for (const folder of folders) {
    if (!NodeFS.existsSync(NodePath.join(top, folder))) continue;
    for (const name of NodeFS.readdirSync(NodePath.join(top, folder), { recursive: true })) {
      const file = `${folder}/${String(name).replaceAll("\\", "/")}`;
      if (
        !/\.tsx?$/.test(file) ||
        /\.(?:test|testkit)\.|[/-]test(?:ing|s|Utils)?\/|\/_generated\//i.test(file)
      )
        continue;
      const text = NodeFS.readFileSync(NodePath.join(top, file), "utf8");
      const starts = [
        ...text.matchAll(/(?:\bcommand: |\b(?:make|\w*[sS]pawn\w*|exec\w*)\(\s*)["'`]git["'`]/g),
      ].some(({ 0: found, index }) => {
        // An error that only names the command.
        if (
          /^[^}]*\b(?:detail|argumentCount)\b/.test(text.slice(index, index + 400)) &&
          !/\bargs\b/.test(text.slice(index, index + 200))
        )
          return false;
        if (!found.startsWith("command")) return true;
        const receiver = [
          ...text.slice(0, index).matchAll(/(\w+)\s*\.run\(\{|(\w+)\([^()]*\{/g),
        ].at(-1);
        return !/^(?:vcsProcess|process|processes)$/.test(receiver?.[1] ?? "");
      });
      if (!starts || GUARD.has(file)) continue;
      direct.add(file);
      if (text.includes("ownGitArgs(")) continue;
      for (const [, list] of text.matchAll(LIST)) {
        const args = [...list!.matchAll(/"([^"]*)"|(\.{3})?\w+/g)].map((part) => part[1] ?? "-");
        const command = args[gitSubcommandIndex(args)];
        if (
          /^(?:add|branch|checkout|diff\S*|fetch|log|ls-\S+|read-tree|reset|show|status|update-\S+|worktree)$/.test(
            command ?? "",
          ) &&
          !startsNothing(args)
        )
          unsafe.push(`${file}: git ${args.join(" ")}`);
      }
    }
  }
  assert.deepEqual([...direct].sort(), DIRECT);
  assert.deepEqual(unsafe, []);
});
