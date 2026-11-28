// Fork: a worktree removal and a checkpoint restore stop the new worktree's background index
// refresh first (worktreeIndexRefreshes.ts).
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CheckpointRef } from "@t3tools/contracts";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Sink from "effect/Sink";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import { ChildProcess, ChildProcessSpawner } from "effect/process";

import * as ServerConfig from "../config.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import { makeGitVcsDriverCore } from "../vcs/GitVcsDriverCore.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";

const layerServerConfig = ServerConfig.layerTest(process.cwd(), {
  prefix: "t3-fork-index-refreshes-test-",
});
const layerTest = Layer.mergeAll(GitVcsDriver.layerVcs, GitVcsDriver.layer).pipe(
  Layer.provide(layerServerConfig),
  Layer.provideMerge(VcsProcess.layer),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);

const makeSuccessfulHandle = () =>
  ChildProcessSpawner.makeHandle({
    pid: ChildProcessSpawner.ProcessId(1),
    exitCode: Effect.succeed(ChildProcessSpawner.ExitCode(0)),
    isRunning: Effect.succeed(false),
    kill: () => Effect.void,
    unref: Effect.succeed(Effect.void),
    stdin: Sink.drain,
    stdout: Stream.empty,
    stderr: Stream.empty,
    all: Stream.empty,
    getInputFd: () => Sink.drain,
    getOutputFd: () => Stream.empty,
  });

const git = (cwd: string, args: ReadonlyArray<string>) =>
  Effect.flatMap(GitVcsDriver.GitVcsDriver, (driver) =>
    driver.execute({ operation: "worktreeIndexRefreshes.test.git", cwd, args, timeoutMs: 10_000 }),
  ).pipe(Effect.map((result) => result.stdout.trim()));

const makeTmpDir = (prefix: string) =>
  Effect.flatMap(FileSystem.FileSystem, (fileSystem) =>
    fileSystem.makeTempDirectoryScoped({ prefix }).pipe(Effect.flatMap(fileSystem.realPath)),
  );

const makeRepo = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const cwd = yield* makeTmpDir("t3-fork-index-refreshes-repo-");
  yield* git(cwd, ["init", "--initial-branch=main"]);
  yield* fs.writeFileString(
    path.join(cwd, ".git", "config"),
    "[user]\n\temail = test@test.com\n\tname = Test\n[maintenance]\n\tauto = false\n",
    { flag: "a" },
  );
  yield* fs.writeFileString(path.join(cwd, "README.md"), "# test\n");
  yield* git(cwd, ["add", "."]);
  yield* git(cwd, ["commit", "-m", "initial commit"]);
  return cwd;
});

it.layer(layerTest)("fork: worktree index refreshes", (it) => {
  // regression: a cancelled launch kept its worktree when `git worktree remove` met the files the
  // refresh writes beside the index ("failed to delete '.git/worktrees/web': Directory not empty").
  it.effect("stops a new worktree's background index refresh before removing the worktree", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const cwd = yield* makeRepo;
      const worktreePath = path.join(yield* makeTmpDir("t3-fork-index-refreshes-wt-"), "held");
      const gitDir = path.join(cwd, ".git", "worktrees", "held");
      // The checkout stamps the index half a second before the test clock's time, and the first
      // refresh leaves it there, as one that ends inside the checkout's second does.
      const checkoutSecond = 1_000_000_000;
      yield* TestClock.setTime(checkoutSecond * 1000 + 500);
      const copyRefreshRunning = yield* Deferred.make<void>();
      const copyRefreshStopped = yield* Deferred.make<void>();
      const delegate = yield* ChildProcessSpawner.ChildProcessSpawner;
      const spawner = ChildProcessSpawner.make((command) =>
        Effect.gen(function* () {
          if (!ChildProcess.isStandardCommand(command)) return yield* delegate.spawn(command);
          const args = command.args.map(String);
          if (args.join(" ") === "rev-parse --git-path index") {
            const handle = yield* delegate.spawn(command);
            return ChildProcessSpawner.makeHandle({
              ...handle,
              exitCode: handle.exitCode.pipe(
                Effect.tap(() =>
                  fs.utimes(path.join(gitDir, "index"), checkoutSecond, checkoutSecond),
                ),
                Effect.orDie,
              ),
            });
          }
          if (args[0] !== "update-index" || !args.includes("--force-write-index"))
            return yield* delegate.spawn(command);
          if (command.options.env?.GIT_INDEX_FILE === undefined) return makeSuccessfulHandle();
          // The copy's refresh runs for real, and is held until something stops it.
          const handle = yield* delegate.spawn(command);
          return ChildProcessSpawner.makeHandle({
            ...handle,
            exitCode: handle.exitCode.pipe(
              Effect.andThen(Deferred.succeed(copyRefreshRunning, undefined)),
              Effect.andThen(Effect.never),
              Effect.onInterrupt(() => Deferred.succeed(copyRefreshStopped, undefined)),
            ),
          });
        }),
      );
      const driver = yield* makeGitVcsDriverCore().pipe(
        Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner),
        Effect.provide(layerServerConfig),
      );
      yield* driver.createWorktree({
        cwd,
        path: worktreePath,
        refName: "main",
        newRefName: "feature/held",
      });
      // It waits out the checkout's second, then refreshes a copy beside the index.
      yield* TestClock.adjust("1 second");
      yield* Deferred.await(copyRefreshRunning);
      assert.isTrue(yield* fs.exists(path.join(gitDir, "index.t3-refresh")));

      yield* driver.removeWorktree({ cwd, path: worktreePath, force: true });

      assert.isTrue(yield* Deferred.isDone(copyRefreshStopped));
      assert.isFalse(yield* fs.exists(path.join(gitDir, "index.t3-refresh")));
      assert.isFalse(yield* fs.exists(gitDir));
      assert.isFalse(yield* fs.exists(worktreePath));
      assert.notInclude(yield* git(cwd, ["worktree", "list", "--porcelain"]), worktreePath);
    }),
  );

  // Removing it again, or a worktree that never had a refresh, finds nothing to stop.
  it.effect("removes a worktree again after its refresh was stopped", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const cwd = yield* makeRepo;
      const worktreePath = path.join(yield* makeTmpDir("t3-fork-index-refreshes-wt-"), "again");
      const driver = yield* makeGitVcsDriverCore().pipe(Effect.provide(layerServerConfig));
      yield* driver.createWorktree({
        cwd,
        path: worktreePath,
        refName: "main",
        newRefName: "feature/again",
      });
      yield* driver.removeWorktree({ cwd, path: worktreePath, force: true });
      yield* driver.removeWorktree({ cwd, path: worktreePath, force: true });
      assert.isFalse(yield* fs.exists(worktreePath));
      assert.notInclude(yield* git(cwd, ["worktree", "list", "--porcelain"]), worktreePath);
    }),
  );

  // regression: a rewind right after its task folder was recreated failed with "Git's index is
  // locked" when the restore met the refresh swapping its copy in through index.lock.
  it.effect("stops a new worktree's background index refresh before restoring a checkpoint", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const cwd = yield* makeRepo;
      const worktreePath = path.join(yield* makeTmpDir("t3-fork-index-refreshes-wt-"), "rewound");
      const gitDir = path.join(cwd, ".git", "worktrees", "rewound");
      const indexPath = path.join(gitDir, "index");
      // As above, the first refresh ends inside the checkout's second.
      const checkoutSecond = 1_000_000_000;
      yield* TestClock.setTime(checkoutSecond * 1000 + 500);
      const delegate = yield* ChildProcessSpawner.ChildProcessSpawner;
      const spawner = ChildProcessSpawner.make((command) =>
        Effect.gen(function* () {
          if (!ChildProcess.isStandardCommand(command)) return yield* delegate.spawn(command);
          const args = command.args.map(String);
          if (args.join(" ") === "rev-parse --git-path index") {
            const handle = yield* delegate.spawn(command);
            return ChildProcessSpawner.makeHandle({
              ...handle,
              exitCode: handle.exitCode.pipe(
                Effect.tap(() => fs.utimes(indexPath, checkoutSecond, checkoutSecond)),
                Effect.orDie,
              ),
            });
          }
          if (
            args[0] === "update-index" &&
            args.includes("--force-write-index") &&
            command.options.env?.GIT_INDEX_FILE === undefined
          )
            return makeSuccessfulHandle();
          return yield* delegate.spawn(command);
        }),
      );
      // The swap holds index.lock until something stops the refresh; it then completes.
      const lockHeld = yield* Deferred.make<void>();
      const heldSwap: FileSystem.FileSystem = {
        ...fs,
        link: (from, to) =>
          to !== `${indexPath}.lock`
            ? fs.link(from, to)
            : fs.link(from, to).pipe(
                Effect.andThen(Deferred.succeed(lockHeld, undefined)),
                Effect.andThen(Effect.interruptible(Effect.never)),
                Effect.onInterrupt(() => fs.rename(to, indexPath).pipe(Effect.orDie)),
              ),
      };
      const driver = yield* makeGitVcsDriverCore().pipe(
        Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner),
        Effect.provideService(FileSystem.FileSystem, heldSwap),
        Effect.provide(layerServerConfig),
      );
      yield* driver.createWorktree({
        cwd,
        path: worktreePath,
        refName: "main",
        newRefName: "feature/rewound",
      });
      yield* TestClock.adjust("1 second");
      yield* Deferred.await(lockHeld);
      assert.isTrue(yield* fs.exists(`${indexPath}.lock`));
      yield* fs.writeFileString(path.join(worktreePath, "README.md"), "# changed\n");

      const checkpoints = (yield* GitVcsDriver.makeVcsDriverShape()).checkpoints;
      const restored = yield* checkpoints.restoreCheckpoint({
        cwd: worktreePath,
        checkpointRef: CheckpointRef.make("refs/t3/checkpoints/missing"),
        fallbackToHead: true,
      });

      assert.isTrue(restored);
      assert.isFalse(yield* fs.exists(`${indexPath}.lock`));
      assert.strictEqual(
        yield* fs.readFileString(path.join(worktreePath, "README.md")),
        "# test\n",
      );
      assert.strictEqual(yield* git(worktreePath, ["status", "--porcelain"]), "");
    }),
  );
});
