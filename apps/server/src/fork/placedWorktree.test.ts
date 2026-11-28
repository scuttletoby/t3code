/**
 * Fork (placement P7): a worktree child on a linked machine starts from the parent's pushed
 * commit. Real Git in temp folders: a bare remote, the parent's clone, a second clone that pushes
 * or force-pushes, and the receiving machine's clone. Upstream's launch there: placedWorktree.remote.test.ts.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  DEFAULT_PLACEMENT_SETTINGS,
  DEFAULT_SERVER_SETTINGS,
  EnvironmentId,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";
import * as PlacedWorktree from "./placedWorktree.ts";

const layerTest = Layer.mergeAll(GitVcsDriver.layerVcs, GitVcsDriver.layer).pipe(
  Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-fork-placed-worktree-" })),
  Layer.provideMerge(VcsProcess.layer),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);

const git = (cwd: string, args: ReadonlyArray<string>) =>
  Effect.flatMap(GitVcsDriver.GitVcsDriver, (driver) =>
    driver.execute({ operation: "placedWorktree.test.git", cwd, args, timeoutMs: 20_000 }),
  ).pipe(Effect.map((result) => result.stdout.trim()));

const hasCommit = (cwd: string, sha: string) =>
  Effect.flatMap(GitVcsDriver.GitVcsDriver, (driver) =>
    driver.execute({
      operation: "placedWorktree.test.has",
      cwd,
      args: ["cat-file", "-e", `${sha}^{commit}`],
      allowNonZeroExit: true,
    }),
  ).pipe(Effect.map((result) => result.exitCode === 0));

const USER = "[user]\n\temail = test@test.com\n\tname = Test\n[maintenance]\n\tauto = false\n";

const configure = (cwd: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    yield* fs.writeFileString(path.join(cwd, ".git", "config"), USER, { flag: "a" });
  });

const commit = (cwd: string, file: string, text: string) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    yield* fs.writeFileString(path.join(cwd, file), text);
    yield* git(cwd, ["add", "."]);
    yield* git(cwd, ["commit", "-m", `${file}: ${text}`]);
    return yield* git(cwd, ["rev-parse", "HEAD"]);
  });

/** A bare remote, the parent's clone with `main` pushed (tracking `origin/main`), and a clone. */
const makeRepos = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const root = yield* fs
    .makeTempDirectoryScoped({ prefix: "t3-fork-placed-worktree-" })
    .pipe(Effect.flatMap(fs.realPath));
  const remote = path.join(root, "remote.git");
  const parent = path.join(root, "parent");
  yield* fs.makeDirectory(remote);
  yield* fs.makeDirectory(parent);
  yield* git(remote, ["init", "--bare", "--initial-branch=main"]);
  yield* git(parent, ["init", "--initial-branch=main"]);
  yield* configure(parent);
  const first = yield* commit(parent, "README.md", "one");
  yield* git(parent, ["remote", "add", "origin", remote]);
  yield* git(parent, ["push", "-u", "origin", "main"]);
  /** Another clone of the remote: someone else's checkout, or the receiving machine's. */
  const cloneOf = (name: string) =>
    Effect.gen(function* () {
      const cwd = path.join(root, name);
      yield* git(root, ["clone", "--quiet", remote, cwd]);
      yield* configure(cwd);
      return cwd;
    });
  return { root, remote, parent, first, cloneOf };
});

const check = (cwd: string) =>
  Effect.flatMap(GitVcsDriver.GitVcsDriver, (driver) => PlacedWorktree.checkPushed(driver, cwd));

const refusedWith = (result: PlacedWorktree.PushedCheck, says: string) => {
  assert.isFalse(result.pushed, JSON.stringify(result));
  if (!result.pushed) assert.include(result.reason, says);
};

/** The remote-branch check of `delegate_task`, with placement in `mode` and the parent at `cwd`. */
const remoteWorktree = (mode: "off" | "advise" | "enforce", cwd: string) =>
  PlacedWorktree.makeRemoteWorktree().pipe(
    Effect.provide(
      Layer.mergeAll(
        Layer.mock(ServerSettings.ServerSettingsService)({
          getSettings: Effect.succeed({
            ...DEFAULT_SERVER_SETTINGS,
            placement: { ...DEFAULT_PLACEMENT_SETTINGS, mode },
          }),
        }),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: () =>
            Effect.succeed({
              worktreePath: cwd,
              projectId: ProjectId.make("project:here"),
            }) as never,
        }),
        Layer.mock(ProjectService.ProjectService)({}),
      ),
    ),
  );

const threadId = ThreadId.make("thread:parent");

it.layer(layerTest)("fork placement P7: the parent's commit is pushed", (it) => {
  it.effect(
    "a commit at the remote branch's tip is pushed, and that commit is the one checked",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { parent, first } = yield* makeRepos;
          assert.deepStrictEqual(yield* check(parent), { pushed: true, commitSha: first });
        }),
      ),
  );

  it.effect("a local commit the remote lacks is not pushed, with the reason", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent } = yield* makeRepos;
        const local = yield* commit(parent, "README.md", "two");
        refusedWith(yield* check(parent), `${local.slice(0, 12)} is not on origin/main`);
      }),
    ),
  );

  it.effect(
    "a commit behind the tip (others pushed on top) is pushed: the checked one, not the tip",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { parent, first, cloneOf } = yield* makeRepos;
          const other = yield* cloneOf("other");
          yield* commit(other, "OTHER.md", "on top");
          yield* git(other, ["push", "origin", "main"]);
          assert.deepStrictEqual(yield* check(parent), { pushed: true, commitSha: first });
        }),
      ),
  );

  it.effect(
    "a force-pushed rewrite is seen though this clone's tracking ref still names the commit",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { parent, first, cloneOf } = yield* makeRepos;
          const other = yield* cloneOf("other");
          yield* git(other, ["commit", "--amend", "-m", "rewritten"]);
          yield* git(other, ["push", "--force", "origin", "main"]);
          // Stale here: the tracking ref still says the commit is on the remote.
          assert.strictEqual(yield* git(parent, ["rev-parse", "origin/main"]), first);
          refusedWith(yield* check(parent), "or the branch there was rewritten");
        }),
      ),
  );

  it.effect("a detached checkout, a branch never pushed and an unreadable remote are refused", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent, root } = yield* makeRepos;
        yield* git(parent, ["checkout", "--quiet", "--detach"]);
        refusedWith(yield* check(parent), "is on no branch");
        yield* git(parent, ["checkout", "--quiet", "-b", "feature"]);
        refusedWith(yield* check(parent), "origin/feature is not on the remote");
        yield* git(parent, ["checkout", "--quiet", "main"]);
        yield* git(parent, ["remote", "set-url", "origin", `${root}/gone.git`]);
        refusedWith(yield* check(parent), "origin could not be read now");
      }),
    ),
  );
});

it.layer(layerTest)("fork placement P7: delegate_task's check before a linked machine", (it) => {
  it.effect("a shared child, or placement off, gets nothing: upstream's own answer stands", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent } = yield* makeRepos;
        const advise = yield* remoteWorktree("advise", parent);
        assert.deepStrictEqual(yield* advise(threadId, {}), {});
        assert.deepStrictEqual(yield* advise(threadId, { isolation: "shared" }), {});
        const off = yield* remoteWorktree("off", parent);
        assert.deepStrictEqual(yield* off(threadId, { isolation: "worktree" }), {});
      }),
    ),
  );

  it.effect("pushed: the call goes on as shared, with the commit pinned for the launch there", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent, first } = yield* makeRepos;
        const pin = yield* remoteWorktree("enforce", parent);
        const spread = yield* pin(threadId, { isolation: "worktree" });
        const call = { task: "work", isolation: "worktree" as const, ...spread };
        assert.strictEqual(call.isolation, "shared");
        assert.deepStrictEqual(PlacedWorktree.launchWorkspace(call), {
          workspaceStrategy: { type: "worktree", baseRef: first, startFromOrigin: false },
        });
        // The parent pushes again: the child still starts at the commit that was checked.
        yield* commit(parent, "README.md", "later");
        yield* git(parent, ["push", "origin", "main"]);
        assert.deepStrictEqual(PlacedWorktree.launchWorkspace(call), {
          workspaceStrategy: { type: "worktree", baseRef: first, startFromOrigin: false },
        });
      }),
    ),
  );

  it.effect("not pushed: refused parent_not_pushed, with the reason and what to do", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent } = yield* makeRepos;
        yield* commit(parent, "README.md", "unpushed");
        const pin = yield* remoteWorktree("advise", parent);
        const refused = yield* Effect.flip(pin(threadId, { isolation: "worktree" }));
        assert.strictEqual(refused.code, "parent_not_pushed");
        assert.include(refused.message, PlacedWorktree.REFUSED_PREFIX);
        assert.include(refused.message, "has commits the remote lacks");
        assert.include(refused.message, PlacedWorktree.REFUSED_HINT);
      }),
    ),
  );

  it.effect("an input decoded from an agent cannot carry a pin", () =>
    Effect.sync(() => {
      const forged = JSON.parse(
        '{"isolation":"shared","pinned":{"commitSha":"0123456789012345678901234567890123456789"}}',
      ) as object;
      assert.deepStrictEqual(PlacedWorktree.launchWorkspace(forged), {});
      assert.deepStrictEqual(PlacedWorktree.launchWorkspace({ ...forged }), {});
    }),
  );
});

it.layer(layerTest)("fork placement P7: the receiving machine fetches the pinned commit", (it) => {
  const delegatedFrom = {
    environmentId: EnvironmentId.make("environment-parent"),
    threadId: "thread:parent",
    title: "Parent",
  };
  /** The receiving machine's clone, made before the parent's commit was pushed. */
  const behind = Effect.gen(function* () {
    const repos = yield* makeRepos;
    const receiver = yield* repos.cloneOf("receiver");
    const pinned = yield* commit(repos.parent, "README.md", "pushed after the clone");
    yield* git(repos.parent, ["push", "origin", "main"]);
    assert.isFalse(yield* hasCommit(receiver, pinned));
    return { ...repos, receiver, pinned };
  });
  const fetchThere = (
    receiver: string,
    args: Omit<Parameters<typeof PlacedWorktree.fetchPinnedBase>[0], "projectId">,
  ) =>
    PlacedWorktree.fetchPinnedBase({ projectId: ProjectId.make("project:there"), ...args }).pipe(
      Effect.provide(
        Layer.mock(ProjectService.ProjectService)({
          getById: () => Effect.succeedSome({ workspaceRoot: receiver }) as never,
        }),
      ),
    );
  const at = (baseRef: string, startFromOrigin = false) =>
    ({ type: "worktree", baseRef, startFromOrigin }) as const;

  it.effect("a launch from a linked machine at a full commit it lacks fetches it first", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { receiver, pinned } = yield* behind;
        yield* fetchThere(receiver, {
          strategy: at(pinned),
          input: { delegatedFrom },
          replaying: false,
        });
        assert.isTrue(yield* hasCommit(receiver, pinned));
        // Runs again (a retry, or a second child at the same commit): it has it, nothing fetched.
        yield* fetchThere(receiver, {
          strategy: at(pinned),
          input: { delegatedFrom },
          replaying: false,
        });
        assert.isTrue(yield* hasCommit(receiver, pinned));
      }),
    ),
  );

  it.effect(
    "nothing is fetched for a launch no linked machine sent, a replay, or a branch base",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned } = yield* behind;
          yield* fetchThere(receiver, { strategy: at(pinned), input: {}, replaying: false });
          yield* fetchThere(receiver, {
            strategy: at(pinned),
            input: { delegatedFrom },
            replaying: true,
          });
          yield* fetchThere(receiver, {
            strategy: at(pinned, true),
            input: { delegatedFrom },
            replaying: false,
          });
          yield* fetchThere(receiver, {
            strategy: at("main"),
            input: { delegatedFrom },
            replaying: false,
          });
          yield* fetchThere(receiver, {
            strategy: { type: "root" },
            input: { delegatedFrom },
            replaying: false,
          });
          assert.isFalse(yield* hasCommit(receiver, pinned));
        }),
      ),
  );

  it.effect(
    "a remote that cannot be read there fails nothing: the base check refuses it later",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned, root } = yield* behind;
          yield* git(receiver, ["remote", "set-url", "origin", `${root}/gone.git`]);
          yield* fetchThere(receiver, {
            strategy: at(pinned),
            input: { delegatedFrom },
            replaying: false,
          });
          assert.isFalse(yield* hasCommit(receiver, pinned));
        }),
      ),
  );
});
