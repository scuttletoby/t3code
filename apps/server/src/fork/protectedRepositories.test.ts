/**
 * Fork: git and the tools that call it start only where a protected project's settings decide, with
 * real git. That the server's one spawner has this gate is workAdmission.startPaths.test.ts.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { type ProtectedSide, ProviderInstanceId } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Latch from "effect/Latch";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import * as SubscriptionRef from "effect/SubscriptionRef";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import { isWithinRoot } from "../workspace/KnownWorkspaces.ts";
import * as VcsDriverRegistry from "../vcs/VcsDriverRegistry.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";
import { makeDesk } from "./freeTimePass.ts";
import type { ProtectedRecord, Protection } from "./protectedRecord.ts";
import {
  gatedSpawner,
  knowRecord,
  type KnownRecord,
  refusedStart,
  RepositoryGate,
  repositoryStart,
} from "./protectedRepositories.ts";

const OTHER = "Only protected projects start here: this is not one.";
const NOWHERE = "This folder belongs to no project.";

/** `app` is protected, `game` is not, and every other folder belongs to no project. */
const recordIn = (root: string, path: Path.Path): ProtectedRecord => {
  const protectionAt = (folder: string) =>
    Effect.succeed<Protection>(
      isWithinRoot(path, folder, path.join(root, "app"))
        ? { kind: "protected", account: { instanceId: ProviderInstanceId.make("codex") } }
        : isWithinRoot(path, folder, path.join(root, "game"))
          ? { kind: "refused", reason: OTHER }
          : { kind: "refused", reason: NOWHERE, noProject: true },
    );
  return {
    kind: "recorded",
    accounts: [],
    protectionAt,
    protectionOf: protectionAt,
    usesProjects: () => Effect.void,
  };
};

interface World {
  readonly root: string;
  readonly at: (...parts: ReadonlyArray<string>) => string;
  /** Runs it as upstream's code would, and says how it ended. */
  readonly run: (
    command: string,
    args: ReadonlyArray<string>,
    cwd?: string,
    env?: Record<string, string>,
  ) => Effect.Effect<string>;
  /** Which of the programs the repositories name have run since the last look. */
  readonly ran: Effect.Effect<ReadonlyArray<string>>;
  readonly spawner: Layer.Layer<ChildProcessSpawner.ChildProcessSpawner>;
}

/** Two real repositories whose settings name a program of their own: fsmonitor and a hook. */
const inWorld = <A, E, R>(
  record: (root: string, path: Path.Path) => ProtectedRecord,
  use: (world: World) => Effect.Effect<A, E, R>,
) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const native = yield* ChildProcessSpawner.ChildProcessSpawner;
    const root = yield* fs.realPath(yield* fs.makeTempDirectoryScoped({ prefix: "t3-gate-" }));
    const at = (...parts: ReadonlyArray<string>) => path.join(root, ...parts);
    const git = (...args: ReadonlyArray<string>) =>
      native.string(ChildProcess.make("git", args, { cwd: root }));
    yield* fs.makeDirectory(at("ran"));
    for (const name of ["app", "game"]) {
      yield* git("init", "-q", name);
      yield* git(
        "-C",
        name,
        "-c",
        "user.name=a",
        "-c",
        "user.email=a@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "first",
      );
      for (const program of ["fsmonitor", "post-checkout"]) {
        const file = at(name, ".git", "hooks", program);
        yield* fs.writeFileString(file, `#!/bin/sh\ntouch "${at("ran", `${name}-${program}`)}"\n`);
        yield* fs.chmod(file, 0o755);
      }
      yield* git("-C", name, "config", "core.fsmonitor", at(name, ".git", "hooks", "fsmonitor"));
    }
    const gate: KnownRecord = { read: Latch.makeUnsafe(false), refusal: undefined };
    yield* knowRecord(record(root, path)).pipe(Effect.provideService(RepositoryGate, gate));
    const spawner = gatedSpawner(native, gate);
    return yield* use({
      root,
      at,
      run: (command, args, cwd = root, env) =>
        spawner
          .exitCode(
            ChildProcess.make(command, args, {
              cwd,
              env,
              extendEnv: true,
              stdout: "ignore",
              stderr: "ignore",
            }),
          )
          .pipe(
            Effect.match({
              onSuccess: (code) => `exit ${code}`,
              onFailure: (error) => refusedStart(error) ?? `failed: ${error.message}`,
            }),
          ),
      ran: Effect.gen(function* () {
        const found = yield* fs.readDirectory(at("ran"));
        for (const name of found) yield* fs.remove(at("ran", name));
        return found.toSorted();
      }).pipe(Effect.orDie),
      spawner: Layer.succeed(ChildProcessSpawner.ChildProcessSpawner, spawner),
    });
  }).pipe(Effect.scoped, Effect.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)));

const SWITCH = ["checkout", "-q", "-b", "next"];
// The programs here are shell scripts; git on Windows runs them too, but not within a test's time.
const posix = it.live.skipIf(HostProcess.Platform.defaultValue() === "win32");

describe("git with a protected project", () => {
  posix("without a record a repository's own programs run as the person: the hole", () =>
    inWorld(
      () => ({ kind: "none" }),
      ({ at, run, ran }) =>
        Effect.gen(function* () {
          assert.strictEqual(yield* run("git", ["status"], at("game")), "exit 0");
          assert.deepStrictEqual(yield* ran, ["game-fsmonitor"]);
          assert.strictEqual(yield* run("git", SWITCH, at("game")), "exit 0");
          assert.include(yield* ran, "game-post-checkout");
        }),
    ),
  );

  posix("starts for the protected project only, however the other repository is named", () =>
    inWorld(recordIn, ({ root, at, run, ran }) =>
      Effect.gen(function* () {
        for (const [args, cwd, env] of [
          [["status"], at("game")],
          [SWITCH, at("game")],
          [["-C", at("game"), "status"], root],
          [["-c", "core.quotePath=false", "-C", "..", "-C", "game", "status"], at("app")],
          [["--git-dir", at("game", ".git"), "status"], at("app")],
          [[`--git-dir=${at("game", ".git")}`, "--work-tree", at("app"), "status"], at("app")],
          [["status"], at("app"), { GIT_DIR: at("game", ".git") }],
        ] as ReadonlyArray<[ReadonlyArray<string>, string, Record<string, string>?]>) {
          const said = yield* run("git", args, cwd, env);
          assert.include([OTHER, NOWHERE], said, args.join(" "));
          assert.deepStrictEqual(yield* ran, [], args.join(" "));
        }
        assert.strictEqual(yield* run("git", ["status"], root), NOWHERE);
        // As GitVcsDriverCore starts it, to raise git's memory score.
        const wrapped = ["-c", 'exec "$@"', "git", "git", "status"];
        assert.strictEqual(yield* run("/bin/sh", wrapped, at("game")), OTHER);
        assert.deepStrictEqual(yield* ran, []);

        assert.strictEqual(yield* run("git", ["status"], at("app")), "exit 0");
        assert.deepStrictEqual(yield* ran, ["app-fsmonitor"]);
        assert.strictEqual(yield* run("git", ["--version"], at("game")), "exit 0");
        // Other programs are not its business.
        assert.strictEqual(yield* run("true", [], at("game")), "exit 0");
      }),
    ),
  );

  posix("judges a worktree and a folder in a bigger repository by where the settings are", () =>
    inWorld(recordIn, ({ at, run, ran }) =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        // T3 makes a worktree before any thread names it, so its folder belongs to no project yet.
        assert.strictEqual(
          yield* run("git", ["worktree", "add", "-q", at("new")], at("app")),
          "exit 0",
        );
        assert.strictEqual(yield* run("git", ["status"], at("new")), "exit 0");
        yield* ran;
        // A protected folder whose repository is somebody else's.
        yield* fs.writeFileString(at("app", "x"), "");
        yield* fs.makeDirectory(at("app", "inner"));
        yield* fs.writeFileString(at("app", "inner", ".git"), `gitdir: ${at("game", ".git")}\n`);
        assert.strictEqual(yield* run("git", ["status"], at("app", "inner")), OTHER);
        assert.deepStrictEqual(yield* ran, []);
      }),
    ),
  );

  posix("a git host's tool runs where there is no repository, and git itself does not", () =>
    inWorld(recordIn, ({ root, at, run }) =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        yield* fs.writeFileString(at("gh"), "#!/bin/sh\nexit 0\n");
        yield* fs.chmod(at("gh"), 0o755);
        assert.strictEqual(yield* run(at("gh"), ["api", "user"], root), "exit 0");
        assert.strictEqual(yield* run(at("gh"), ["pr", "list"], at("app")), "exit 0");
        assert.strictEqual(yield* run(at("gh"), ["pr", "list"], at("game")), OTHER);
        assert.strictEqual(yield* run("git", ["clone", "x", "y"], root), NOWHERE);
      }),
    ),
  );

  posix("with a record T3 cannot use, or a setup that was cut off, git starts nowhere", () =>
    inWorld(
      () => ({ kind: "unreadable", reason: "damaged" }),
      ({ at, run, ran }) =>
        Effect.gen(function* () {
          for (const name of ["app", "game"])
            assert.strictEqual(yield* run("git", ["status"], at(name)), "damaged");
          assert.deepStrictEqual(yield* ran, []);
        }),
    ),
  );

  posix("in Free time git starts anywhere, but like everything there only with Work's pass", () =>
    Effect.gen(function* () {
      const side = yield* SubscriptionRef.make<ProtectedSide | undefined>(undefined);
      let waits: string | undefined = "no pass yet";
      return yield* inWorld(
        () => ({
          kind: "free-time",
          desk: {
            ...makeDesk({ publicKey: "", thumbprint: "" }),
            refusal: Effect.sync(() => waits),
          },
          side,
        }),
        ({ root, at, run, ran }) =>
          Effect.gen(function* () {
            const fs = yield* FileSystem.FileSystem;
            yield* fs.writeFileString(at("gh"), "#!/bin/sh\nexit 0\n");
            yield* fs.chmod(at("gh"), 0o755);
            const nothingStarts = Effect.gen(function* () {
              assert.strictEqual(yield* run("git", ["status"], at("game")), waits);
              assert.strictEqual(yield* run("git", ["clone", "x", "y"], root), waits);
              assert.strictEqual(yield* run(at("gh"), ["pr", "list"], at("game")), waits);
              assert.deepStrictEqual(yield* ran, []);
            });
            yield* nothingStarts;
            assert.strictEqual(yield* run("git", ["--version"], at("game")), "exit 0");
            assert.strictEqual(yield* run(at("gh"), ["api", "user"], root), "exit 0");

            waits = undefined;
            assert.strictEqual(yield* run("git", ["status"], at("game")), "exit 0");
            assert.deepStrictEqual(yield* ran, ["game-fsmonitor"]);
            // No answer from before counts when the pass has run out.
            waits = "too old";
            yield* nothingStarts;
          }),
      );
    }),
  );

  posix("refreshes stay quiet, and a person's own action gets the sentence", () =>
    inWorld(recordIn, ({ at, spawner }) => {
      const logged: Array<unknown> = [];
      const processes = VcsProcess.layer.pipe(Layer.provide(spawner));
      return Effect.gen(function* () {
        const registry = yield* VcsDriverRegistry.VcsDriverRegistry;
        const identities = yield* RepositoryIdentityResolver.RepositoryIdentityResolver;
        assert.isNotNull(yield* registry.detect({ cwd: at("app") }));
        assert.isNull(yield* registry.detect({ cwd: at("game") }));
        assert.isNull(yield* identities.resolve(at("game")));
        assert.deepStrictEqual(logged, []);
        const error = yield* Effect.flip(registry.resolve({ cwd: at("game") }));
        assert.strictEqual(
          error._tag === "VcsRepositoryDetectionError" ? error.detail : error._tag,
          OTHER,
        );
      }).pipe(
        Effect.provide(
          Layer.mergeAll(
            VcsDriverRegistry.layer.pipe(Layer.provide(processes)),
            RepositoryIdentityResolver.layer.pipe(Layer.provide(spawner)),
            Logger.layer([Logger.make(({ message }) => void logged.push(message))]),
          ),
        ),
      );
    }),
  );

  it.live("waits until the policy was read, and then the start goes on untouched", () =>
    Effect.gen(function* () {
      const gate: KnownRecord = { read: Latch.makeUnsafe(false), refusal: undefined };
      const started = yield* Deferred.make<ChildProcess.Command>();
      const native = ChildProcessSpawner.make((command) =>
        Effect.andThen(Deferred.succeed(started, command), Effect.never),
      );
      const command = ChildProcess.make("git", ["status"], { cwd: "/anywhere" });
      const start = yield* gatedSpawner(native, gate)
        .spawn(command)
        .pipe(Effect.forkScoped({ startImmediately: true }));
      assert.isFalse(yield* Deferred.isDone(started));
      yield* knowRecord({ kind: "none" }).pipe(Effect.provideService(RepositoryGate, gate));
      assert.strictEqual(yield* Deferred.await(started), command);
      yield* Fiber.interrupt(start);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );
});

describe("what counts as a start of git", () => {
  const programOf = (command: string, args: ReadonlyArray<string> = [], shell = false) =>
    repositoryStart(ChildProcess.make(command, args, { shell }))?.program;
  it("is found behind a full path, Windows' endings and its shell", () => {
    assert.strictEqual(programOf("/usr/bin/git"), "git");
    assert.strictEqual(programOf("C:\\Program Files\\Git\\cmd\\GIT.EXE"), "git");
    assert.strictEqual(programOf('^"C:\\tools\\gh.cmd^"', ['^"pr^"'], true), "gh");
    assert.isUndefined(programOf("node", ["git"]));
    assert.isUndefined(programOf("sh", ["-c", "true"]));
  });
});
