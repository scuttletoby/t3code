// Fork: a worktree removal and a checkpoint restore stop the new worktree's background index
// refresh first (worktreeIndexRefreshes.ts).
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CheckpointRef } from "@t3tools/contracts/baseSchemas";
import * as Clock from "effect/Clock";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Scheduler from "effect/Scheduler";
import * as Sink from "effect/Sink";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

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

const makeSuccessfulHandle = (onExit: () => void = () => {}) =>
  ChildProcessSpawner.makeHandle({
    pid: ChildProcessSpawner.ProcessId(1),
    exitCode: Effect.sync(onExit).pipe(Effect.as(ChildProcessSpawner.ExitCode(0))),
    exitStatus: Effect.sync(onExit).pipe(
      Effect.as({ _tag: "Exited", code: ChildProcessSpawner.ExitCode(0) } as const),
    ),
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

// The first refresh ends inside the checkout's second (stamped half a second before the test
// clock), so the driver refreshes a copy in the background once that second is over. The copy's
// refresh runs for real, then keeps writing beside the index as Git's does (its lock file, renamed
// onto the copy) until something stops it.
const makeHeldRefreshDriver = (
  cwd: string,
  name: string,
  options: { readonly afterFirstRefresh?: () => void } = {},
) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const worktreePath = path.join(yield* makeTmpDir("t3-fork-index-refreshes-wt-"), name);
    const gitDir = path.join(cwd, ".git", "worktrees", name);
    const checkoutSecond = 1_000_000_000;
    yield* TestClock.setTime(checkoutSecond * 1000 + 500);
    const copyRefreshRunning = yield* Deferred.make<void>();
    const copyRefreshStopped = yield* Deferred.make<void>();
    const lockPath = path.join(gitDir, "index.t3-refresh.lock");
    const keepWriting = fs
      .writeFileString(lockPath, "")
      .pipe(
        Effect.andThen(fs.rename(lockPath, path.join(gitDir, "index.t3-refresh"))),
        Effect.ignore,
        Effect.forever,
      );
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
        if (command.options.env?.GIT_INDEX_FILE === undefined)
          return makeSuccessfulHandle(options.afterFirstRefresh);
        const handle = yield* delegate.spawn(command);
        return ChildProcessSpawner.makeHandle({
          ...handle,
          exitCode: handle.exitCode.pipe(
            Effect.andThen(Deferred.succeed(copyRefreshRunning, undefined)),
            Effect.andThen(keepWriting),
            Effect.onInterrupt(() => Deferred.succeed(copyRefreshStopped, undefined)),
          ),
        });
      }),
    );
    const driver = yield* makeGitVcsDriverCore().pipe(
      Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner),
      Effect.provide(layerServerConfig),
    );
    const create = driver.createWorktree({
      cwd,
      path: worktreePath,
      refName: "main",
      newRefName: `feature/${name}`,
    });
    // The removal must stop the refresh: with it still writing, Git fails to delete its folder.
    const removeAndCheck = Effect.gen(function* () {
      yield* driver.removeWorktree({ cwd, path: worktreePath, force: true });
      assert.isTrue(yield* Deferred.isDone(copyRefreshStopped));
      assert.isFalse(yield* fs.exists(gitDir));
      assert.isFalse(yield* fs.exists(worktreePath));
      assert.notInclude(yield* git(cwd, ["worktree", "list", "--porcelain"]), worktreePath);
    });
    // A checkpoint restore runs in another service: only the fork's tracking lets it stop the refresh.
    const restoreAndCheck = Effect.gen(function* () {
      const checkpoints = (yield* GitVcsDriver.makeVcsDriverShape()).checkpoints;
      yield* fs.writeFileString(path.join(worktreePath, "README.md"), "# changed\n");
      const restored = yield* checkpoints.restoreCheckpoint({
        cwd: worktreePath,
        checkpointRef: CheckpointRef.make("refs/t3/checkpoints/missing"),
        fallbackToHead: true,
      });
      assert.isTrue(restored);
      assert.isTrue(yield* Deferred.isDone(copyRefreshStopped));
      assert.strictEqual(
        yield* fs.readFileString(path.join(worktreePath, "README.md")),
        "# test\n",
      );
      assert.strictEqual(yield* git(worktreePath, ["status", "--porcelain"]), "");
    });
    return { create, removeAndCheck, restoreAndCheck, gitDir, copyRefreshRunning };
  });

it.layer(layerTest)("fork: worktree index refreshes", (it) => {
  // regression: a cancelled launch kept its worktree when `git worktree remove` met the files the
  // refresh writes beside the index ("failed to delete '.git/worktrees/web': Directory not empty").
  it.effect("stops a new worktree's background index refresh before removing the worktree", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const cwd = yield* makeRepo;
      const held = yield* makeHeldRefreshDriver(cwd, "held");
      yield* held.create;
      // It waits out the checkout's second, then refreshes a copy beside the index.
      yield* TestClock.adjust("1 second");
      yield* Deferred.await(held.copyRefreshRunning);
      // The held refresh keeps writing beside the index: its lock file or its copy.
      const copies = (yield* fs.readDirectory(held.gitDir)).filter((name) =>
        name.startsWith("index.t3-refresh"),
      );
      assert.isNotEmpty(copies);

      yield* held.removeAndCheck;
    }),
  );

  // regression: a cancel landing between the refresh's fork (upstream's FiberMap.run) and the fork's
  // tracking left a refresh that no checkpoint restore could stop.
  it.effect(
    "a launch cancelled right after its refresh forks still has it stopped by a checkpoint restore",
    () =>
      Effect.gen(function* () {
        const cwd = yield* makeRepo;
        let armed = false;
        let launcher: Fiber.Fiber<unknown, unknown> | undefined;
        const held = yield* makeHeldRefreshDriver(cwd, "cancelled", {
          afterFirstRefresh: () => {
            armed = true;
          },
        });
        // After the first refresh the launch yields before each step, so the refresh it forks runs
        // before the launch's next step, and its first wait (out the checkout's second) cancels it.
        // This relies on Effect asking shouldYield between the launch's pipe steps: after an Effect
        // upgrade, check the test still fails without the Effect.uninterruptible line.
        const scheduler = yield* Scheduler.Scheduler;
        const yieldingLaunch: Scheduler.Scheduler = {
          executionMode: scheduler.executionMode,
          makeDispatcher: () => scheduler.makeDispatcher(),
          shouldYield: (fiber) => (armed && fiber === launcher) || scheduler.shouldYield(fiber),
        };
        const clock = yield* Clock.Clock;
        const cancellingClock: Clock.Clock = Object.assign(Object.create(clock), {
          sleep: (duration: Parameters<Clock.Clock["sleep"]>[0]) =>
            Effect.suspend(() => {
              if (armed) {
                armed = false;
                launcher?.interruptUnsafe();
              }
              return clock.sleep(duration);
            }),
        });
        const launch = yield* Effect.forkChild(
          Effect.withFiber((fiber) => {
            launcher = fiber;
            return held.create;
          }).pipe(
            Effect.provideService(Scheduler.Scheduler, yieldingLaunch),
            Effect.provideService(Clock.Clock, cancellingClock),
          ),
        );
        assert.isTrue(Exit.hasInterrupts(yield* Fiber.await(launch)));
        yield* TestClock.adjust("1 second");
        yield* Deferred.await(held.copyRefreshRunning);

        yield* held.restoreAndCheck;
        yield* held.removeAndCheck;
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

  it.effect("stops a new worktree's background index refresh before restoring a checkpoint", () =>
    Effect.gen(function* () {
      const cwd = yield* makeRepo;
      const held = yield* makeHeldRefreshDriver(cwd, "rewound");
      yield* held.create;
      yield* TestClock.adjust("1 second");
      yield* Deferred.await(held.copyRefreshRunning);

      yield* held.restoreAndCheck;
    }),
  );
});
