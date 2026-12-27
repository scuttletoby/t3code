/**
 * Fork (placement P7): a worktree child on a linked machine starts from the parent's pushed
 * commit. Real Git in temp folders: a bare remote, the parent's clone, a second clone that pushes
 * or force-pushes, and the receiving machine's clone. Upstream's launch there: placedWorktree.remote.test.ts.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { DEFAULT_PLACEMENT_SETTINGS, DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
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

/** The settings service with placement in `mode`. */
const placementIn = (mode: "off" | "advise" | "enforce") =>
  Layer.mock(ServerSettings.ServerSettingsService)({
    getSettings: Effect.succeed({
      ...DEFAULT_SERVER_SETTINGS,
      placement: { ...DEFAULT_PLACEMENT_SETTINGS, mode },
    }),
  });

/**
 * The remote-branch check of `delegate_task`, with placement in `mode` and the parent at `cwd`.
 * Its pins go to the state folder under `baseDir`, or to a new one kept for the call's scope.
 */
const remoteWorktree = (mode: "off" | "advise" | "enforce", cwd: string, baseDir?: string) =>
  PlacedWorktree.makeRemoteWorktree().pipe(
    Effect.provide(
      Layer.mergeAll(
        ServerConfig.layerTest(
          process.cwd(),
          baseDir ?? { prefix: "t3-fork-placed-worktree-state-" },
        ),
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
/** The parent's call: its thread and its provider session (the retry key's scope). */
const caller = { threadId, requestNamespace: "provider-session:parent" };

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

  it.effect(
    "a branch pushed only to a second remote is refused: the machine there fetches from its primary remote",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { parent, root } = yield* makeRepos;
          const fork = `${root}/fork.git`;
          yield* git(root, ["init", "--quiet", "--bare", "--initial-branch=main", fork]);
          yield* git(parent, ["remote", "add", "fork", fork]);
          yield* git(parent, ["checkout", "--quiet", "-b", "feature"]);
          const local = yield* commit(parent, "README.md", "on the fork only");
          yield* git(parent, ["push", "--quiet", "-u", "fork", "feature"]);
          refusedWith(yield* check(parent), "origin/feature is not on the remote");
          refusedWith(
            yield* check(parent),
            "branch feature tracks fork/feature, but the machine there fetches from its primary remote, origin",
          );
          // Pushed to the primary remote too: it is the commit the machine there can fetch.
          yield* git(parent, ["push", "--quiet", "origin", "feature"]);
          assert.deepStrictEqual(yield* check(parent), { pushed: true, commitSha: local });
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
        assert.deepStrictEqual(yield* advise(caller, {}), {});
        assert.deepStrictEqual(yield* advise(caller, { isolation: "shared" }), {});
        const off = yield* remoteWorktree("off", parent);
        assert.deepStrictEqual(yield* off(caller, { isolation: "worktree" }), {});
      }),
    ),
  );

  it.effect("pushed: the call goes on as shared, with the commit pinned for the launch there", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { parent, first } = yield* makeRepos;
        const pin = yield* remoteWorktree("enforce", parent);
        const spread = yield* pin(caller, { isolation: "worktree" });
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
        const refused = yield* Effect.flip(pin(caller, { isolation: "worktree" }));
        assert.strictEqual(refused.code, "parent_not_pushed");
        assert.include(refused.message, PlacedWorktree.REFUSED_PREFIX);
        assert.include(refused.message, "has commits the remote lacks");
        assert.include(refused.message, PlacedWorktree.REFUSED_HINT);
      }),
    ),
  );

  it.effect(
    "a retry with the same clientRequestId sends the first pin, unchecked: a later local commit or an unreadable remote never refuses it",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { parent, first, root } = yield* makeRepos;
          const pin = yield* remoteWorktree("enforce", parent);
          const launchOf = (spread: PlacedWorktree.RemoteWorktreeSpread) =>
            PlacedWorktree.launchWorkspace({ isolation: "worktree", ...spread });
          const atFirst = {
            workspaceStrategy: { type: "worktree", baseRef: first, startFromOrigin: false },
          } as const;
          const call = { isolation: "worktree", clientRequestId: "build-on-box" } as const;
          assert.deepStrictEqual(launchOf(yield* pin(caller, call)), atFirst);
          // The parent keeps working: its HEAD is now a commit the remote lacks.
          yield* commit(parent, "README.md", "parent keeps working");
          assert.deepStrictEqual(launchOf(yield* pin(caller, call)), atFirst);
          yield* git(parent, ["remote", "set-url", "origin", `${root}/gone.git`]);
          assert.deepStrictEqual(launchOf(yield* pin(caller, call)), atFirst);
          // A new key, or another session's same key, is a new task: checked, and refused.
          const fresh = yield* Effect.flip(pin(caller, { ...call, clientRequestId: "another" }));
          assert.strictEqual(fresh.code, "parent_not_pushed");
          const otherSession = yield* Effect.flip(
            pin({ ...caller, requestNamespace: "provider-session:other" }, call),
          );
          assert.strictEqual(otherSession.code, "parent_not_pushed");
          // No key: nothing to replay, so it is checked every time.
          const keyless = yield* Effect.flip(pin(caller, { isolation: "worktree" }));
          assert.strictEqual(keyless.code, "parent_not_pushed");
        }),
      ),
  );

  it.effect(
    "a pins file this version cannot read gives no pins: the retry is checked again, and the next pin replaces the file",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          const { parent, first, root } = yield* makeRepos;
          const baseDir = path.join(root, "state");
          const { stateDir } = yield* ServerConfig.ServerConfig.pipe(
            Effect.provide(ServerConfig.layerTest(process.cwd(), baseDir)),
          );
          const file = path.join(stateDir, "placed-worktree-pins.json");
          yield* fs.writeFileString(file, "{ not json");
          const pin = yield* remoteWorktree("enforce", parent, baseDir);
          const call = { isolation: "worktree", clientRequestId: "build-on-box" } as const;
          yield* pin(caller, call);
          const written = JSON.parse(yield* fs.readFileString(file)) as {
            readonly version: number;
            readonly pins: Record<string, { readonly commitSha: string }>;
          };
          assert.strictEqual(written.version, 1);
          assert.deepStrictEqual(
            Object.values(written.pins).map((entry) => entry.commitSha),
            [first],
          );
          // Runs again after a restart (a new store on the same file): the first pin stands.
          yield* commit(parent, "README.md", "after a restart");
          const again = yield* remoteWorktree("enforce", parent, baseDir);
          assert.deepStrictEqual(
            PlacedWorktree.launchWorkspace({
              isolation: "worktree",
              ...(yield* again(caller, call)),
            }),
            { workspaceStrategy: { type: "worktree", baseRef: first, startFromOrigin: false } },
          );
        }),
      ),
  );

  it.effect(
    "a pin older than 7 days is not sent, even before the next write: the retry is checked again",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const path = yield* Path.Path;
          const { parent, first, root } = yield* makeRepos;
          const baseDir = path.join(root, "state");
          const { stateDir } = yield* ServerConfig.ServerConfig.pipe(
            Effect.provide(ServerConfig.layerTest(process.cwd(), baseDir)),
          );
          const file = path.join(stateDir, "placed-worktree-pins.json");
          const keyOf = (clientRequestId: string) =>
            [caller.requestNamespace, caller.threadId, clientRequestId]
              .map(encodeURIComponent)
              .join(":");
          const now = yield* DateTime.now;
          const daysAgo = (days: number) =>
            DateTime.formatIso(DateTime.subtractDuration(now, Duration.days(days)));
          const stale = "a".repeat(40);
          const recent = "b".repeat(40);
          yield* fs.writeFileString(
            file,
            JSON.stringify({
              version: 1,
              pins: {
                [keyOf("old")]: { commitSha: stale, recordedAt: daysAgo(8) },
                [keyOf("recent")]: { commitSha: recent, recordedAt: daysAgo(6) },
              },
            }),
          );
          const pin = yield* remoteWorktree("enforce", parent, baseDir);
          const launchOf = (spread: PlacedWorktree.RemoteWorktreeSpread) =>
            PlacedWorktree.launchWorkspace({ isolation: "worktree", ...spread });
          const at = (baseRef: string) => ({
            workspaceStrategy: { type: "worktree", baseRef, startFromOrigin: false } as const,
          });
          // A pin within 7 days stands, unchecked.
          assert.deepStrictEqual(
            launchOf(yield* pin(caller, { isolation: "worktree", clientRequestId: "recent" })),
            at(recent),
          );
          // The 8-day-old one is checked again as a new call and gets today's pushed commit.
          assert.deepStrictEqual(
            launchOf(yield* pin(caller, { isolation: "worktree", clientRequestId: "old" })),
            at(first),
          );
          const written = JSON.parse(yield* fs.readFileString(file)) as {
            readonly pins: Record<string, { readonly commitSha: string }>;
          };
          assert.deepStrictEqual(
            Object.fromEntries(
              Object.entries(written.pins).map(([key, entry]) => [key, entry.commitSha]),
            ),
            { [keyOf("recent")]: recent, [keyOf("old")]: first },
          );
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
  /** Who makes the launch call there: the parent machine's peer link, or a caller there. */
  const callers = {
    link: { sessionId: "link-session", label: "parent", access: "full-access", linked: true },
    "outside client": { sessionId: "client-session", label: "an app", access: "full-access" },
    "agent there": undefined,
  } as const;
  /** The receiving machine's clone, made before the parent's commit was pushed. */
  const behind = Effect.gen(function* () {
    const repos = yield* makeRepos;
    const receiver = yield* repos.cloneOf("receiver");
    const pinned = yield* commit(repos.parent, "README.md", "pushed after the clone");
    yield* git(repos.parent, ["push", "origin", "main"]);
    assert.isFalse(yield* hasCommit(receiver, pinned));
    return { ...repos, receiver, pinned };
  });
  type FetchArgs = Parameters<typeof PlacedWorktree.fetchPinnedBase>[0];
  /** The launch there, by `caller` (the parent machine's link), with placement in `mode` there. */
  const fetchThere = (
    receiver: string,
    args: Partial<Omit<FetchArgs, "projectId">> & Pick<FetchArgs, "strategy">,
    mode: "off" | "advise" | "enforce" = "advise",
    caller: keyof typeof callers = "link",
  ) =>
    PlacedWorktree.fetchPinnedBase({
      projectId: ProjectId.make("project:there"),
      input: { delegatedFrom },
      replaying: false,
      ...args,
    }).pipe(
      Effect.provide(
        Layer.mergeAll(
          Layer.succeed(McpInvocationContext.McpInvocationContext, {
            environmentId: EnvironmentId.make("environment-there"),
            capabilities: new Set(["orchestration"] as const),
            issuedAt: 1,
            requestNamespace: "there",
            thread:
              caller === "agent there"
                ? {
                    threadId: ThreadId.make("thread:there"),
                    providerSessionId: "provider-session:there",
                    providerInstanceId: "claude" as never,
                  }
                : undefined,
            client: callers[caller],
          }),
          placementIn(mode),
          Layer.mock(ProjectService.ProjectService)({
            getById: () => Effect.succeedSome({ workspaceRoot: receiver }) as never,
          }),
        ),
      ),
    );
  const at = (baseRef: string, startFromOrigin = false) =>
    ({ type: "worktree", baseRef, startFromOrigin }) as const;
  const packResidue = (cwd: string) =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const pack = yield* fs.readDirectory(path.join(cwd, ".git", "objects", "pack"));
      const quarantines = yield* fs.readDirectory(path.join(cwd, ".git"));
      return [
        ...pack.filter((name) => name.startsWith("tmp_")),
        ...quarantines.filter((name) => name.startsWith("t3-placed-fetch-")),
      ];
    });

  it.effect("a launch from a linked machine at a full commit it lacks fetches it first", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { receiver, pinned } = yield* behind;
        yield* fetchThere(receiver, { strategy: at(pinned) });
        assert.isTrue(yield* hasCommit(receiver, pinned));
        // Runs again (a retry, or a second child at the same commit): it has it, nothing fetched.
        yield* fetchThere(receiver, { strategy: at(pinned) });
        assert.isTrue(yield* hasCommit(receiver, pinned));
        assert.deepStrictEqual(yield* packResidue(receiver), []);
      }),
    ),
  );

  it.effect(
    "nothing is fetched for a launch no linked machine sent, a replay, or a branch base",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned } = yield* behind;
          yield* fetchThere(receiver, { strategy: at(pinned), input: {} });
          yield* fetchThere(receiver, { strategy: at(pinned), replaying: true });
          yield* fetchThere(receiver, { strategy: at(pinned, true) });
          yield* fetchThere(receiver, { strategy: at("main") });
          yield* fetchThere(receiver, { strategy: { type: "root" } });
          assert.isFalse(yield* hasCommit(receiver, pinned));
        }),
      ),
  );

  it.effect(
    "a launch that names delegatedFrom but comes from no peer link (an agent or app there) fetches nothing",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned } = yield* behind;
          // Any caller's t3_thread_launch input keeps delegatedFrom as it decodes.
          yield* fetchThere(receiver, { strategy: at(pinned) }, "advise", "agent there");
          yield* fetchThere(receiver, { strategy: at(pinned) }, "advise", "outside client");
          assert.isFalse(yield* hasCommit(receiver, pinned));
        }),
      ),
  );

  it.effect(
    "placement off on the receiving machine fetches nothing: upstream's check decides",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned } = yield* behind;
          yield* fetchThere(receiver, { strategy: at(pinned) }, "off");
          assert.isFalse(yield* hasCommit(receiver, pinned));
        }),
      ),
  );

  it.effect(
    "an unborn checkout there is refused, never left to fall back to the default branch",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const fs = yield* FileSystem.FileSystem;
          const { remote, root, first } = yield* makeRepos;
          const unborn = `${root}/unborn`;
          yield* fs.makeDirectory(unborn);
          yield* git(unborn, ["init", "--quiet", "--initial-branch=main"]);
          yield* git(unborn, ["remote", "add", "origin", remote]);
          yield* git(unborn, ["fetch", "--quiet", "origin"]);
          const refused = yield* Effect.flip(fetchThere(unborn, { strategy: at(first) }));
          assert.strictEqual(refused.code, "invalid_request");
          assert.include(refused.message, first);
          assert.include(refused.message, "its HEAD is unborn");
          assert.include(refused.message, "No thread was created.");
        }),
      ),
  );

  it.effect(
    "a remote there that cannot serve the commit is refused, naming the commit and the remote",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const { receiver, pinned, parent } = yield* behind;
          // Others push on top, so the pinned commit is behind the tip: a protocol v0 server
          // serves only tips, and refuses a fetch by its id.
          yield* commit(parent, "OTHER.md", "on top");
          yield* git(parent, ["push", "--quiet", "origin", "main"]);
          yield* git(receiver, ["config", "protocol.version", "0"]);
          const refused = yield* Effect.flip(fetchThere(receiver, { strategy: at(pinned) }));
          assert.strictEqual(refused.code, "invalid_request");
          assert.include(refused.message, pinned);
          assert.include(refused.message, "fetching it from origin failed");
          assert.include(refused.message, "Git protocol v0");
          assert.include(refused.message, "No thread was created.");
          // A retry with that key sends the same pin, so the refusal names the way to a new one.
          assert.include(refused.message, "retry with a new clientRequestId");
          assert.isFalse(yield* hasCommit(receiver, pinned));
          // Gone remote: the same refusal, with the remote named.
          yield* git(receiver, ["config", "--unset", "protocol.version"]);
          yield* git(receiver, ["remote", "set-url", "origin", `${parent}/gone.git`]);
          const gone = yield* Effect.flip(fetchThere(receiver, { strategy: at(pinned) }));
          assert.include(gone.message, "fetching it from origin failed");
          assert.deepStrictEqual(yield* packResidue(receiver), []);
        }),
      ),
  );

  it.effect(
    "a fetch stopped by its time limit leaves no tmp_pack, and a fetch never writes FETCH_HEAD",
    () =>
      // Live: the time limit runs on the real clock, as in the server.
      TestClock.withLive(
        Effect.scoped(
          Effect.gen(function* () {
            const fs = yield* FileSystem.FileSystem;
            const path = yield* Path.Path;
            const { receiver, parent, root } = yield* behind;
            // A large commit, so its pack is still arriving when the time limit ends the fetch.
            // xorshift digits: too little repetition for zlib to shrink much.
            let state = 0x9e3779b9;
            const big = Array.from({ length: 4096 }, (_, index) => {
              const digits = Array.from({ length: 4 }, () => {
                state ^= state << 13;
                state ^= state >>> 17;
                state ^= state << 5;
                return (state >>> 0).toString(36);
              });
              return `${index}:${digits.join("")}`;
            }).join("\n");
            yield* fs.writeFileString(path.join(parent, "BIG.txt"), big.repeat(8));
            yield* git(parent, ["add", "BIG.txt"]);
            yield* git(parent, ["commit", "--quiet", "-m", "a large file"]);
            const large = yield* git(parent, ["rev-parse", "HEAD"]);
            yield* git(parent, ["push", "--quiet", "origin", "main"]);
            const slow = path.join(root, "slow-upload-pack.sh");
            yield* fs.writeFileString(
              slow,
              // dd writes each read at once (head would hold it in a buffer): the pack stops part way.
              '#!/bin/sh\ngit upload-pack "$@" | { dd bs=4096 count=12 status=none; sleep 3; }\n',
            );
            yield* fs.chmod(slow, 0o755);
            yield* git(receiver, [
              "config",
              "remote.origin.uploadpack",
              slow.replaceAll("\\", "/"),
            ]);
            const fetchHead = path.join(receiver, ".git", "FETCH_HEAD");
            yield* fs.writeFileString(fetchHead, "the user's own FETCH_HEAD\n");
            const refused = yield* Effect.flip(
              fetchThere(receiver, { strategy: at(large), fetchSeconds: 1 }),
            );
            assert.include(refused.message, large);
            assert.include(refused.message, "took longer than");
            assert.isFalse(yield* hasCommit(receiver, large));
            assert.deepStrictEqual(yield* packResidue(receiver), []);
            // A fetch that succeeds leaves FETCH_HEAD as it was.
            yield* git(receiver, ["config", "--unset", "remote.origin.uploadpack"]);
            yield* fetchThere(receiver, { strategy: at(large) });
            assert.isTrue(yield* hasCommit(receiver, large));
            assert.strictEqual(yield* fs.readFileString(fetchHead), "the user's own FETCH_HEAD\n");
            assert.deepStrictEqual(yield* packResidue(receiver), []);
          }),
        ),
      ),
  );
});
