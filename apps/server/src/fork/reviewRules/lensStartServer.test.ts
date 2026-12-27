/**
 * Fork: lens_start's reads on a server (lensStartServer.ts), over a fake `gh`/`git` runner: files at the base ref and
 * a 404, GraphQL pages (missing, capped, pending reviews and comments), GitHub's compare (its cap, a missing or
 * nameless file list), whether a stored child still runs, the after-CI start waiting for its thread's run, and
 * lens_report's post (once, also for a repeat, two at once or a post whose answer was lost), and lens_arm's gh calls.
 */
import * as NodeOS from "node:os";

import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { WaitRecord } from "@t3tools/contracts/waitFor";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import { ServerConfig } from "../../config.ts";
import * as McpInvocationContext from "../../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as ProcessRunner from "../../processRunner.ts";
import * as ProjectEnrichmentService from "../../project/ProjectEnrichmentService.ts";
import * as ProjectService from "../../project/ProjectService.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import type { WaitMessage } from "../../waits/WaitService.ts";
import type { LensStartChild } from "./lensStart.ts";
import { lensStartNamespace, runLensStart, type StartAnswer } from "./lensStartRun.ts";
import {
  installLensStartServer,
  makeLensStartServer,
  type LensStartRounds,
} from "./lensStartServer.ts";

const THREAD = ThreadId.make("thread-orchestrator");
const CHILD_THREAD = "thread-lens-child";
const PROJECT = ProjectId.make("project-a");
const HEAD = "a".repeat(40);

type Answer = Partial<Omit<ProcessRunner.ProcessRunOutput, "code">> & { readonly code?: number };
type Script = (command: string, args: ReadonlyArray<string>, stdin?: string) => Answer;

const output = (answer: Answer) =>
  ({
    stdout: "",
    stderr: "",
    code: 0,
    timedOut: false,
    stdoutTruncated: false,
    stderrTruncated: false,
    stdoutInvalidUtf8: false,
    stderrInvalidUtf8: false,
    ...answer,
  }) as ProcessRunner.ProcessRunOutput;

/** The project as ProjectService gives it, and the settings file: a GitHub remote and rules on by default. */
interface SceneSetup {
  readonly project?: Record<string, unknown>;
  readonly settings?: Record<string, unknown>;
  /** What the workspace's git remote reads as when the project record has none (default: none). */
  readonly identity?: Record<string, unknown>;
}

/** The server's dependencies, with `gh`/`git` answered by `script` and thread shells by `shells`. */
const scene = (script: { current: Script }, shells: Map<string, unknown>, setup: SceneSetup = {}) =>
  Layer.mergeAll(
    Layer.mock(ProcessRunner.ProcessRunner)({
      // A few turns before each answer, as a real process takes: two calls at once interleave.
      run: (input) =>
        Effect.yieldNow.pipe(
          Effect.repeat({ times: 3 }),
          Effect.andThen(
            Effect.sync(() => output(script.current(input.command, input.args, input.stdin))),
          ),
        ),
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: (threadId) => Effect.succeed((shells.get(threadId) ?? null) as never),
      getShellSnapshot: () =>
        Effect.succeed({
          schemaVersion: 1,
          snapshotSequence: 0,
          threads: [...shells.values()],
          archivedThreads: [],
        } as never),
    }),
    Layer.mock(ProjectService.ProjectService)({
      getShell: () =>
        Effect.succeed(
          Option.some(
            setup.project ?? {
              workspaceRoot: "/nowhere/repo",
              repositoryIdentity: { provider: "github", owner: "owner", name: "repo" },
            },
          ) as never,
        ),
    }),
    Layer.mock(ProjectEnrichmentService.ProjectEnrichmentService)({
      // Default: a workspace with no remote, no identity.
      readRepositoryIdentity: () => Effect.succeed((setup.identity ?? null) as never),
    }),
    ServerSettingsService.layerTest(
      (setup.settings ?? { reviewRules: { preset: "recommended" } }) as never,
    ),
    ServerConfig.layerTest(process.cwd(), { prefix: "lens-start-server-" }),
  );

const make = (
  script: Script,
  shells = new Map<string, unknown>(),
  rounds?: LensStartRounds,
  setup?: SceneSetup,
) => {
  const current = { current: script };
  return {
    current,
    // The scene lives for the caller's scope: its temp folder goes after the server's work ends, never before it.
    server: Layer.build(scene(current, shells, setup)).pipe(
      Effect.flatMap((services) =>
        makeLensStartServer(rounds).pipe(Effect.provideContext(services)),
      ),
    ),
  };
};

const worldOf = (server: Effect.Success<ReturnType<typeof make>["server"]>) =>
  server.worldFor({
    threadId: THREAD,
    projectId: PROJECT,
    start: () => Effect.succeed({ type: "refused", code: "x", message: "unused" }),
  });

/** One GraphQL page answer: the pull request with `connection`'s nodes. */
const page = (connection: string, nodes: unknown[], next = false, head = HEAD) =>
  JSON.stringify({
    data: {
      repository: {
        pullRequest: {
          state: "OPEN",
          isDraft: false,
          headRefOid: head,
          baseRefName: "main",
          headRefName: "feat/x",
          [connection]: {
            pageInfo: { hasNextPage: next, endCursor: next ? "cursor" : null },
            nodes,
          },
        },
      },
    },
  });

const connectionOf = (args: ReadonlyArray<string>) =>
  (args.find((arg) => arg.startsWith("query=")) ?? "").includes("reviews(")
    ? "reviews"
    : "comments";

const node = (body: string, extra: Record<string, unknown> = {}) => ({
  body,
  url: `https://example.test/${body}`,
  authorAssociation: "OWNER",
  includesCreatedEdit: false,
  isMinimized: false,
  author: { login: "owner", __typename: "User" },
  ...extra,
});

it.layer(NodeServices.layer)("lens_start's server reads", (it) => {
  it.effect(
    "the helper's temp folder lives for its caller's scope: there after setup, gone once it closes",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const folders = fs
          .readDirectory(NodeOS.tmpdir())
          .pipe(
            Effect.map(
              (names) => names.filter((name) => name.startsWith("lens-start-server-")).length,
            ),
          );
        const before = yield* folders;
        yield* Effect.scoped(
          Effect.gen(function* () {
            yield* make(() => ({})).server;
            // A folder removed here would be made again by a later round step's save, and then nothing removes it.
            assert.strictEqual(yield* folders, before + 1, "the folder is there after setup");
          }),
        );
        assert.strictEqual(yield* folders, before, "the folder is gone once the scope closes");
      }),
  );

  describe("the repo the lens tools act on", () => {
    const NO_REMOTE = { workspaceRoot: "/nowhere/notes" };
    const KEY = `projectSettingsOverrides.${PROJECT}.reviewRulesRepo`;
    const RUNNER = { driver: "codex", model: "gpt-review", effort: "medium" };
    const projectRepo = (
      reviewRulesRepo: string,
      reviewRules: unknown = { preset: "recommended" },
    ) => ({
      reviewRules,
      projectSettingsOverrides: { [PROJECT]: { reviewRulesRepo } },
    });
    /** The world for `setup`, whether its checkout read git, what lens_start answered, and the log. */
    const lookup = (setup: SceneSetup) =>
      Effect.gen(function* () {
        const asked: Array<ReadonlyArray<string>> = [];
        const logged: Array<unknown> = [];
        const built = yield* make(
          (command, args) => {
            asked.push([command, ...args]);
            return { stdout: "" };
          },
          undefined,
          undefined,
          setup,
        ).server;
        const ciAsked: Array<unknown> = [];
        const world = yield* built
          .worldFor({
            threadId: THREAD,
            projectId: PROJECT,
            start: () => Effect.succeed({ type: "refused", code: "x", message: "unused" }),
            waitForCi: (ask) => {
              ciAsked.push(ask);
              return Effect.succeed({ type: "waiting", waitId: "w_aaaaaaaaaa" });
            },
          })
          .pipe(
            Effect.provide(
              Logger.layer([Logger.make(({ message }) => logged.push(message))], {
                mergeWithExisting: false,
              }),
            ),
          );
        yield* world.waitForCi!({ number: 7, head: HEAD, checks: ["ci-result"] });
        yield* world.checkout(HEAD);
        const gitAsked = asked.some((call) => call[0] === "git");
        const started: Array<unknown> = [];
        const lensStart = yield* runLensStart(
          {
            ...world,
            start: (child) => {
              started.push(child);
              return Effect.succeed({ type: "refused", code: "x", message: "unused" });
            },
          },
          { pr: 7 },
        );
        return { world, gitAsked, ciAsked, lensStart, started, log: JSON.stringify(logged), built };
      });

    it.effect(
      "a remote naming another repo than the project's: none, and the tools refuse naming both",
      () =>
        Effect.gen(function* () {
          const found = yield* lookup({ settings: projectRepo("other/x") });
          assert.strictEqual(found.world.repo, null);
          assert.strictEqual(found.lensStart.state, "refused");
          assert.strictEqual(found.started.length, 0);
          const refused = found.lensStart.refused.join(" | ");
          for (const part of ["other/x", "owner/repo", KEY, "remove the workspace's remote"]) {
            assert.include(refused, part);
          }
          assert.include(found.log, KEY);
        }),
    );

    it.effect("a remote that shows up later in a project that names its repo: none, refused", () =>
      Effect.gen(function* () {
        const found = yield* lookup({
          project: NO_REMOTE,
          identity: { provider: "github", owner: "other", name: "x" },
          settings: projectRepo("code-owner/code"),
        });
        assert.strictEqual(found.world.repo, null);
        assert.strictEqual(found.started.length, 0);
        assert.include(found.lensStart.refused.join(" | "), "code-owner/code");
        assert.include(found.lensStart.refused.join(" | "), "other/x");
      }),
    );

    it.effect("a remote naming the same repo in another case: the remote, read as a checkout", () =>
      Effect.gen(function* () {
        const found = yield* lookup({ settings: projectRepo("OWNER/Repo") });
        assert.deepStrictEqual([found.world.repo, found.gitAsked], ["owner/repo", true]);
        // The CI wait reads the remote itself.
        assert.deepStrictEqual(found.ciAsked, [{ number: 7, head: HEAD, checks: ["ci-result"] }]);
      }),
    );

    it.effect("no remote: the project's own repo, and the workspace is no checkout of it", () =>
      Effect.gen(function* () {
        const found = yield* lookup({
          project: NO_REMOTE,
          settings: projectRepo("code-owner/code"),
        });
        assert.deepStrictEqual([found.world.repo, found.gitAsked], ["code-owner/code", false]);
        // No remote to give the CI wait its pull request: the repo and its host are named.
        assert.deepStrictEqual(found.ciAsked, [
          {
            number: 7,
            head: HEAD,
            checks: ["ci-result"],
            repository: "code-owner/code",
            host: "github.com",
          },
        ]);
      }),
    );

    it.effect("naming the repo keeps the environment's review rules for the project", () =>
      Effect.gen(function* () {
        const found = yield* lookup({
          project: NO_REMOTE,
          settings: projectRepo("code-owner/code", {
            preset: "recommended",
            secondReviewers: { critical: RUNNER },
          }),
        });
        assert.strictEqual(found.world.repo, "code-owner/code");
        assert.deepStrictEqual(
          found.world.rules.preset === "recommended"
            ? found.world.rules.secondReviewers.critical
            : null,
          RUNNER,
        );
      }),
    );

    it.effect(
      "a bad hand-edited value: none, the log names the project and the key, rules stay on",
      () =>
        Effect.gen(function* () {
          const found = yield* lookup({ settings: projectRepo("owner/repo.git") });
          assert.strictEqual(found.world.repo, null);
          assert.strictEqual(found.world.rules.preset, "recommended");
          assert.include(found.log, KEY);
          assert.include(found.lensStart.refused.join(" | "), `${KEY} is "owner/repo.git"`);
        }),
    );

    it.effect("no remote and no project repo: none, and the refusal names this project's key", () =>
      Effect.gen(function* () {
        const found = yield* lookup({ project: NO_REMOTE });
        assert.strictEqual(found.world.repo, null);
        assert.include(found.lensStart.refused.join(" | "), `${KEY} = "owner/name"`);
      }),
    );

    it.effect("lens_report refuses a disagreement too, naming both, and posts nothing", () =>
      Effect.gen(function* () {
        const found = yield* lookup({ settings: projectRepo("other/x") });
        const answer = yield* found.built.report({
          threadId: ThreadId.make(CHILD_THREAD),
          projectId: PROJECT,
          reviewer: "model-x",
          pr: 7,
          body: "state: fine\nblocker: none\nmajor: none",
        });
        assert.strictEqual(answer.type, "refused");
        assert.include(answer.type === "refused" ? answer.reason : "", "other/x");
        assert.include(answer.type === "refused" ? answer.reason : "", "owner/repo");
      }),
    );
  });

  it.effect("reads a file at the base ref; a 404 is a missing file, other failures refuse", () =>
    Effect.gen(function* () {
      const asked: Array<ReadonlyArray<string>> = [];
      const { current, server } = make((_, args) => {
        asked.push(args);
        return { stdout: "config text" };
      });
      const world = yield* worldOf(yield* server);
      assert.strictEqual(yield* world.readFile("main", ".github/pr-queue.json"), "config text");
      assert.include(
        asked[0]!.join(" "),
        "repos/owner/repo/contents/.github/pr-queue.json?ref=main",
      );
      current.current = () => ({ code: 1, stderr: "gh: Not Found (HTTP 404)" });
      assert.isNull(yield* world.readFile("main", "lenses/missing.md"));
      current.current = () => ({ code: 1, stderr: "gh: Server Error (HTTP 502)" });
      const failed = yield* world.readFile("main", "lenses/code.md").pipe(Effect.flip);
      assert.include(failed.message, "could not be read");
    }),
  );

  it.effect("reads comments, then submitted reviews, then their published inline comments", () =>
    Effect.gen(function* () {
      const { server } = make((_, args) =>
        connectionOf(args) === "comments"
          ? { stdout: page("comments", [node("comment", { createdAt: "2026-11-01T00:00:00Z" })]) }
          : {
              stdout: page("reviews", [
                node("review", {
                  state: "COMMENTED",
                  submittedAt: "2026-11-02T00:00:00Z",
                  comments: {
                    totalCount: 2,
                    nodes: [
                      node("inline", {
                        state: "SUBMITTED",
                        createdAt: "2026-11-01T12:00:00Z",
                        publishedAt: "2026-11-02T00:00:00Z",
                      }),
                      node("draft inline", { state: "PENDING", createdAt: "2026-11-03T00:00:00Z" }),
                    ],
                  },
                }),
                node("pending review", {
                  state: "PENDING",
                  submittedAt: null,
                  comments: { totalCount: 0, nodes: [] },
                }),
              ]),
            },
      );
      const world = yield* worldOf(yield* server);
      const pull = yield* world.readPull(7);
      assert.deepStrictEqual(
        pull?.posts.map((post) => [post.body, post.when]),
        [
          ["comment", "2026-11-01T00:00:00Z"],
          ["review", "2026-11-02T00:00:00Z"],
          // Published with its review, not drafted: the gate's time.
          ["inline", "2026-11-02T00:00:00Z"],
        ],
      );
      assert.strictEqual(pull?.head, HEAD);
      assert.strictEqual(pull?.base, "main");
    }),
  );

  it.effect("a pull request GitHub does not know is none; a missing later page refuses", () =>
    Effect.gen(function* () {
      const { current, server } = make(() => ({
        code: 1,
        stderr: "GraphQL: Could not resolve to a PullRequest with the number of 7.",
      }));
      const world = yield* worldOf(yield* server);
      assert.isNull(yield* world.readPull(7));
      let pages = 0;
      current.current = () =>
        (pages += 1) === 1
          ? { stdout: page("comments", [node("one", { createdAt: "x" })], true) }
          : { stdout: JSON.stringify({ data: { repository: null } }) };
      const missing = yield* world.readPull(7).pipe(Effect.flip);
      assert.include(missing.message, "missing from GitHub's answer");
    }),
  );

  it.effect(
    "the comments and the reviews must read one pull request: a lost or moved one refuses",
    () =>
      Effect.gen(function* () {
        // The reviews query no longer finds the pull request the comments query read.
        const { current, server } = make((_, args) =>
          connectionOf(args) === "comments"
            ? { stdout: page("comments", []) }
            : {
                code: 1,
                stderr: "GraphQL: Could not resolve to a PullRequest with the number of 7.",
              },
        );
        const world = yield* worldOf(yield* server);
        const lost = yield* world.readPull(7).pipe(Effect.flip);
        assert.include(lost.message, "reviews could not be read");
        // A push between the two queries: the reviews are of another head.
        current.current = (_, args) =>
          connectionOf(args) === "comments"
            ? { stdout: page("comments", []) }
            : { stdout: page("reviews", [], false, "c".repeat(40)) };
        const moved = yield* world.readPull(7).pipe(Effect.flip);
        assert.include(moved.message, "changed between reading its comments and its reviews");
        // Marked a draft between two pages of one connection.
        let pages = 0;
        current.current = (_, args) => {
          if (connectionOf(args) === "reviews") return { stdout: page("reviews", []) };
          pages += 1;
          const answer = JSON.parse(page("comments", [], pages === 1));
          if (pages > 1) answer.data.repository.pullRequest.isDraft = true;
          return { stdout: JSON.stringify(answer) };
        };
        const torn = yield* world.readPull(7).pipe(Effect.flip);
        assert.include(torn.message, "changed while its comments were read");
      }),
  );

  it.effect("a review with more than 100 inline comments refuses rather than read part", () =>
    Effect.gen(function* () {
      const { server } = make((_, args) =>
        connectionOf(args) === "comments"
          ? { stdout: page("comments", []) }
          : {
              stdout: page("reviews", [
                node("review", {
                  state: "COMMENTED",
                  submittedAt: "2026-11-02T00:00:00Z",
                  comments: { totalCount: 101, nodes: [] },
                }),
              ]),
            },
      );
      const world = yield* worldOf(yield* server);
      const capped = yield* world.readPull(7).pipe(Effect.flip);
      assert.include(capped.message, "more than 100 inline comments: not all read");
    }),
  );

  it.effect("more than 20 pages refuses rather than read part", () =>
    Effect.gen(function* () {
      let pages = 0;
      const { server } = make(() => {
        pages += 1;
        return { stdout: page("comments", [], true) };
      });
      const world = yield* worldOf(yield* server);
      const capped = yield* world.readPull(7).pipe(Effect.flip);
      assert.include(capped.message, "more than 2000 comments");
      assert.strictEqual(pages, 20);
    }),
  );

  it.effect("the compare: names mapped; 300 files, no list or a nameless file refuse", () =>
    Effect.gen(function* () {
      const compare = (files: unknown) => () => ({ stdout: JSON.stringify(files) });
      const { current, server } = make(
        compare({
          files: [
            { filename: "a.ts", status: "added" },
            { filename: "b.ts", previous_filename: "old.ts", status: "renamed" },
            { filename: "c.ts", status: "modified" },
          ],
        }),
      );
      const world = yield* worldOf(yield* server);
      const read = yield* world.readChanges("main", HEAD);
      assert.deepStrictEqual(
        [...read],
        [
          ["A", "a.ts"],
          ["R100", "old.ts", "b.ts"],
          ["M", "c.ts"],
        ],
      );
      // No patch on a file (a rename, a binary file): the line count is unknown, so never small.
      assert.strictEqual(read.lines, null);
      const patched = (filename: string, additions: number, deletions: number) => ({
        filename,
        status: "modified",
        additions,
        deletions,
        patch: "@@",
      });
      current.current = compare({ files: [patched("a.ts", 3, 2), patched("b.ts", 10, 0)] });
      assert.strictEqual((yield* world.readChanges("main", HEAD)).lines, 15);
      // GitHub counts only a moved file's edits (the gate the whole file), and a submodule move as 2 lines.
      const submodule = `@@ -1 +1 @@\n-Subproject commit ${"1".repeat(40)}\n+Subproject commit ${"2".repeat(40)}`;
      for (const hides of [
        { ...patched("b.ts", 1, 1), status: "renamed", previous_filename: "b.test.ts" },
        { ...patched("vendor/lib", 1, 1), patch: submodule },
      ]) {
        current.current = compare({ files: [patched("a.ts", 3, 2), hides] });
        assert.strictEqual((yield* world.readChanges("main", HEAD)).lines, null);
      }
      const many = Array.from({ length: 300 }, (_, i) => ({ filename: `f${i}`, status: "added" }));
      current.current = compare({ files: many });
      assert.include(
        (yield* world.readChanges("main", HEAD).pipe(Effect.flip)).message,
        "300 files",
      );
      current.current = compare({ status: "ahead" });
      assert.include(
        (yield* world.readChanges("main", HEAD).pipe(Effect.flip)).message,
        "lists no files",
      );
      current.current = compare({ files: [{ status: "added" }] });
      assert.include(
        (yield* world.readChanges("main", HEAD).pipe(Effect.flip)).message,
        "a file without a name",
      );
    }),
  );

  it.effect("a red head's failed checks: an Actions job's steps and errors; an issue's state", () =>
    Effect.gen(function* () {
      const asked: string[] = [];
      const runs = {
        total_count: 4,
        check_runs: [
          {
            id: 11,
            name: "Test Web 1",
            status: "completed",
            conclusion: "failure",
            app: { slug: "github-actions" },
          },
          {
            id: 12,
            name: "Lint",
            status: "completed",
            conclusion: "success",
            app: { slug: "github-actions" },
          },
          {
            id: 13,
            name: "Test 2",
            status: "in_progress",
            conclusion: null,
            app: { slug: "github-actions" },
          },
          {
            id: 14,
            name: "outside",
            status: "completed",
            conclusion: "failure",
            app: { slug: "other" },
          },
        ],
      };
      const { current, server } = make((_, args) => {
        const url = args[1] ?? "";
        asked.push(url);
        if (url.includes("/check-runs?")) return { stdout: JSON.stringify(runs) };
        if (url.endsWith("/actions/jobs/11")) {
          return {
            stdout: JSON.stringify({
              steps: [{ conclusion: "success" }, { conclusion: "failure" }],
            }),
          };
        }
        if (url.includes("/check-runs/11/annotations")) {
          return {
            stdout: JSON.stringify([
              {
                annotation_level: "failure",
                path: "a.test.ts",
                title: "a.test.ts > t",
                message: "x",
              },
            ]),
          };
        }
        if (url.endsWith("/issues/5")) return { stdout: JSON.stringify({ state: "open" }) };
        if (url.endsWith("/issues/6"))
          return { stdout: JSON.stringify({ state: "open", pull_request: {} }) };
        return { code: 1, stderr: "gh: Not Found (HTTP 404)" };
      });
      const world = yield* worldOf(yield* server);
      assert.deepStrictEqual(yield* world.readRedChecks!(HEAD), [
        {
          name: "Test Web 1",
          conclusion: "failure",
          steps: ["success", "failure"],
          annotations: [
            { level: "failure", path: "a.test.ts", title: "a.test.ts > t", message: "x" },
          ],
        },
        { name: "outside", conclusion: "failure", steps: null, annotations: [] },
      ]);
      assert.include(asked[0]!, `repos/owner/repo/commits/${HEAD}/check-runs?filter=latest`);
      assert.strictEqual(yield* world.readIssue!(5), "open");
      assert.strictEqual(yield* world.readIssue!(6), "pull");
      assert.isNull(yield* world.readIssue!(7));
      current.current = () => ({ stdout: JSON.stringify({ ...runs, total_count: 101 }) });
      assert.include((yield* world.readRedChecks!(HEAD).pipe(Effect.flip)).message, "not all read");
    }),
  );

  it.effect("each check counts by its newest run: an old red beside a newer green is no red", () =>
    Effect.gen(function* () {
      const run = (id: number, workflowRun: number, name: string, conclusion: string | null) => ({
        id,
        name,
        status: conclusion === null ? "in_progress" : "completed",
        conclusion,
        app: { slug: "github-actions" },
        details_url: `https://github.com/owner/repo/actions/runs/${workflowRun}/job/${id}`,
      });
      const check_runs = [
        // Workflow 1 ran twice (the description was edited): the newer run is green.
        run(21, 101, "Issues named", "failure"),
        run(22, 102, "Issues named", "success"),
        // Its newer run is still going: the older red stands.
        run(23, 101, "Slow", "cancelled"),
        run(24, 102, "Slow", null),
        // Two workflows with one check name: the newer green one is another check.
        run(25, 103, "Outside", "failure"),
        run(26, 104, "Outside", "success"),
        // Newer and red.
        run(27, 101, "Turned red", "success"),
        run(28, 102, "Turned red", "timed_out"),
      ];
      const workflow_runs = [
        { id: 101, workflow_id: 1, status: "completed" },
        { id: 102, workflow_id: 1, status: "in_progress" },
        { id: 103, workflow_id: 2, status: "completed" },
        { id: 104, workflow_id: 3, status: "completed" },
      ];
      let total = workflow_runs.length;
      const { server } = make((_, args) => {
        const url = args[1] ?? "";
        if (url.includes("/annotations")) return { stdout: "[]" };
        if (url.includes("/check-runs?"))
          return { stdout: JSON.stringify({ total_count: check_runs.length, check_runs }) };
        if (url.includes(`/actions/runs?head_sha=${HEAD}`))
          return { stdout: JSON.stringify({ total_count: total, workflow_runs }) };
        return { stdout: JSON.stringify({ steps: [] }) };
      });
      const world = yield* worldOf(yield* server);
      assert.deepStrictEqual(
        (yield* world.readRedChecks!(HEAD)).map(({ name, conclusion }) => [name, conclusion]),
        [
          ["Slow", "cancelled"],
          ["Outside", "failure"],
          ["Turned red", "timed_out"],
        ],
      );
      total = 101;
      assert.include((yield* world.readRedChecks!(HEAD).pipe(Effect.flip)).message, "whole page");
    }),
  );

  it.effect(
    "the wait's action starts the lenses on a green end, and on a really red one none",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const config = {
            required_checks: ["test", "head_check"],
            merge_method: "squash",
            bot_logins: [],
            lens_author_associations: ["OWNER"],
            override: { prefix: "override for head", author_association: "OWNER" },
            head_check: "head_check",
            review: {
              version: 1,
              mode: "enforce",
              rules: [
                { name: "gate", weight: "critical", paths: [".github/**"], lenses: ["code"] },
                { name: "code", weight: "normal", paths: ["**"], lenses: ["code"] },
              ],
              lenses: { code: { prompt: "lenses/code.md" } },
              min_lenses: { critical: 1, normal: 1, light: 0 },
              rounds: { approach_at: 3, max: 4, approach_lens: "code" },
              findings: true,
              override_authors: [],
              state_line: false,
            },
          };
          const { server } = make(
            (_, args) => {
              const url = args.find((arg) => arg.startsWith("repos/")) ?? "";
              if (args.includes("graphql")) return { stdout: page(connectionOf(args), []) };
              if (url.includes("fork-known-flakes.json")) {
                const flakes = [{ test: "a.test.ts", issue: 5 }];
                return { stdout: JSON.stringify({ version: 1, flakes }) };
              }
              if (url.includes("review-kit.json")) {
                return { code: 1, stderr: "gh: Not Found (HTTP 404)" };
              }
              if (url.includes("/contents/lenses/")) return { stdout: "Read the code." };
              if (url.includes("/contents/")) return { stdout: JSON.stringify(config) };
              if (url.includes("/compare/"))
                return {
                  stdout: JSON.stringify({ files: [{ filename: "x.ts", status: "modified" }] }),
                };
              if (url.includes("/check-runs?")) {
                const lint = { id: 1, name: "Lint", status: "completed", conclusion: "failure" };
                return { stdout: JSON.stringify({ total_count: 1, check_runs: [lint] }) };
              }
              return { code: 1, stderr: "gh: Not Found (HTTP 404)" };
            },
            new Map<string, unknown>([[THREAD, { providerInstanceId: "claude" }]]),
          );
          const built = yield* server;
          let calls = 0;
          yield* installLensStartServer(
            {
              callTool: () =>
                Effect.sync(() => {
                  calls += 1;
                  return {
                    content: [],
                    structuredContent: { taskId: "t-1", childThreadId: "c-1" },
                  };
                }) as never,
            },
            undefined,
          );
          const ended = (outcome: string) =>
            ({
              id: "w_aaaaaaaaaa",
              kind: "pr",
              threadId: THREAD,
              projectId: PROJECT,
              spec: { number: 7, head: HEAD },
              result: { outcome },
            }) as unknown as WaitRecord;
          assert.isNull(
            yield* built.action.run(ended("failed")),
            "a real red: the wake said it all",
          );
          assert.strictEqual(calls, 0, "no lens on a really red head");
          assert.isNull(yield* built.action.run(ended("passed")));
          assert.strictEqual(calls, 1);
        }),
      ),
  );

  it.effect("a stored child runs while new, or while its thread has a run", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(Date.parse("2026-11-22T12:00:00Z"));
      const shells = new Map<string, unknown>([
        [CHILD_THREAD, { deletedAt: null, archivedAt: null, activeRunId: null }],
      ]);
      const { server } = make(() => ({}), shells);
      const world = yield* worldOf(yield* server);
      const child = {
        requestId: "lens/x",
        key: "code",
        prs: [{ number: 7, head: HEAD }],
        taskId: "task-1",
        childThreadId: CHILD_THREAD,
        parentThreadId: THREAD,
        startedAt: "2026-11-22T11:59:30Z",
      };
      // Just started: its thread shows no run yet, and it still counts as running.
      assert.isTrue(yield* world.childRunning(child), "just started");
      const old = { ...child, startedAt: "2026-11-22T11:00:00Z" };
      assert.isFalse(yield* world.childRunning(old), "its thread has no run");
      shells.set(CHILD_THREAD, { deletedAt: null, archivedAt: null, activeRunId: "run-1" });
      assert.isTrue(yield* world.childRunning(old), "its thread runs");
      assert.isFalse(yield* world.childRunning({ ...old, childThreadId: null }), "no thread known");
    }),
  );

  it.effect("the after-CI start waits for its thread's run, once per action", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const shells = new Map<string, unknown>([[THREAD, { providerInstanceId: "claude" }]]);
        const { server } = make(() => ({}), shells);
        const built = yield* server;
        let calls = 0;
        let runs = 2;
        /** The request namespace each delegate_task call ran in. */
        const namespaces: Array<string | undefined> = [];
        yield* installLensStartServer(
          {
            callTool: () =>
              Effect.gen(function* () {
                const scope = yield* Effect.serviceOption(
                  McpInvocationContext.McpInvocationContext,
                );
                namespaces.push(Option.getOrUndefined(scope)?.requestNamespace);
                calls += 1;
                return (runs -= 1) >= 0
                  ? {
                      content: [],
                      isError: true,
                      structuredContent: { code: "parent_not_active", message: "no run" },
                    }
                  : { content: [], structuredContent: { taskId: "task-1", childThreadId: "c-1" } };
              }) as never,
          },
          undefined,
        );
        const wait = { id: "w_aaaaaaaaaa", threadId: THREAD } as unknown as WaitRecord;
        const child = {
          requestId: "lens/x",
          key: "code",
          lens: "code",
          title: "lens code #7",
          prompt: "p",
          attempt: 1,
          replaces: [],
          runner: { driver: "claudeAgent", model: "m", effort: "high" },
          prs: [{ number: 7, head: HEAD, round: 1 }],
        } as unknown as LensStartChild;
        const start = built.startForWait(wait);
        const first = yield* Effect.forkChild(start(child));
        for (let second = 0; second < 10; second += 1) {
          yield* TestClock.adjust(1_000);
          for (let turn = 0; turn < 5; turn += 1) yield* Effect.yieldNow;
        }
        const answer: StartAnswer = yield* Fiber.join(first);
        assert.deepStrictEqual(answer, { type: "started", taskId: "task-1", childThreadId: "c-1" });
        assert.strictEqual(calls, 3);
        // Still no run for the next child of the same action: asked once, not waited for again.
        runs = 100;
        calls = 0;
        const second = yield* start(child);
        assert.strictEqual(second.type, "refused");
        assert.strictEqual(calls, 1);

        // Both start paths run delegate_task in the thread's own namespace, not the session's: a repeat
        // from a new session or from the after-CI wait is the same command, so it returns the same task.
        runs = 0;
        namespaces.length = 0;
        const inRequest = yield* built.startInRequest({
          environmentId: "environment-a" as never,
          requestNamespace: "provider-session-1",
          thread: {
            threadId: THREAD,
            providerSessionId: "provider-session-1",
            providerInstanceId: "claude" as never,
          },
          client: undefined,
          capabilities: new Set(["orchestration"]),
          issuedAt: 1,
        })(child);
        assert.strictEqual(inRequest.type, "started");
        yield* built.startForWait(wait)(child);
        assert.deepStrictEqual(namespaces, [
          lensStartNamespace(THREAD),
          lensStartNamespace(THREAD),
        ]);
        assert.strictEqual(lensStartNamespace(THREAD), "lens_start:thread-orchestrator");
      }),
    ),
  );

  describe("lens_report posts a lens child's report", () => {
    const BODY = "state: fine\nblocker: none\nmajor: none";
    const COMMENT = `lens: code · reviewer: model-x · read at: ${HEAD}\n\n${BODY}`;
    const child = {
      requestId: "lens/owner/repo#7/aaaaaaa/code",
      key: "code",
      prs: [{ number: 7, head: HEAD }],
      taskId: "task-1",
      childThreadId: CHILD_THREAD,
      parentThreadId: THREAD,
      startedAt: "2026-11-22T11:59:30Z",
    };
    /** GitHub with the comments posted so far; `failPost` drops the answer of a post GitHub took. */
    const github = () => {
      const comments: Array<string> = [];
      const posts: Array<{ args: ReadonlyArray<string>; stdin: string | undefined }> = [];
      const state = { failPost: false };
      const script: Script = (_, args, stdin) => {
        if (args.includes("POST")) {
          posts.push({ args, stdin });
          comments.push((JSON.parse(stdin ?? "{}") as { body: string }).body);
          return state.failPost
            ? { code: 1, stderr: "connection reset" }
            : { stdout: JSON.stringify({ html_url: "https://example.test/pull/7#c9" }) };
        }
        return connectionOf(args) === "comments"
          ? {
              stdout: page(
                "comments",
                comments.map((body) => node(body, { createdAt: "2026-11-22T12:00:00Z" })),
              ),
            }
          : { stdout: page("reviews", []) };
      };
      return { comments, posts, state, script };
    };
    const reportOf = (
      built: Effect.Success<ReturnType<typeof make>["server"]>,
      threadId = CHILD_THREAD,
    ) =>
      built.report({
        threadId: ThreadId.make(threadId),
        projectId: PROJECT,
        reviewer: "model-x",
        pr: 7,
        body: BODY,
      });

    it.effect("posts T3's first line and the report once; a repeat posts nothing new", () =>
      Effect.gen(function* () {
        const gh = github();
        const built = yield* make(gh.script).server;
        yield* (yield* worldOf(built)).children.add(child);
        const first = yield* reportOf(built);
        assert.deepStrictEqual(first, {
          type: "posted",
          head: HEAD,
          lens: "code",
          url: "https://example.test/pull/7#c9",
        });
        assert.deepStrictEqual(gh.posts, [
          {
            args: ["api", "--method", "POST", "repos/owner/repo/issues/7/comments", "--input", "-"],
            stdin: JSON.stringify({ body: COMMENT }),
          },
        ]);
        const again = yield* reportOf(built);
        assert.strictEqual(again.type, "already");
        assert.strictEqual(gh.posts.length, 1);
      }),
    );

    it.effect("two calls at once post one comment", () =>
      Effect.gen(function* () {
        const gh = github();
        const built = yield* make(gh.script).server;
        yield* (yield* worldOf(built)).children.add(child);
        const answers = yield* Effect.all([reportOf(built), reportOf(built)], {
          concurrency: "unbounded",
        });
        assert.deepStrictEqual(answers.map((a) => a.type).toSorted(), ["already", "posted"]);
        assert.strictEqual(gh.comments.length, 1);
      }),
    );

    it.effect("a post whose answer was lost is failed; the retry finds it, not a second post", () =>
      Effect.gen(function* () {
        const gh = github();
        gh.state.failPost = true;
        const built = yield* make(gh.script).server;
        yield* (yield* worldOf(built)).children.add(child);
        const lost = yield* reportOf(built);
        assert.strictEqual(lost.type, "failed");
        assert.include(lost.type === "failed" ? lost.reason : "", "connection reset");
        gh.state.failPost = false;
        assert.strictEqual((yield* reportOf(built)).type, "already");
        assert.strictEqual(gh.comments.length, 1);
      }),
    );

    it.effect("a thread no stored child has, or an empty store, posts nothing", () =>
      Effect.gen(function* () {
        const gh = github();
        const built = yield* make(gh.script).server;
        const empty = yield* reportOf(built);
        assert.strictEqual(empty.type, "refused");
        yield* (yield* worldOf(built)).children.add(child);
        const other = yield* reportOf(built, "thread-someone-else");
        assert.strictEqual(other.type, "refused");
        assert.include(other.type === "refused" ? other.reason : "", "no lens child");
        assert.strictEqual(gh.posts.length, 0);
      }),
    );
  });
  describe("lens_arm arms a reviewed head (review rules T5 part 2)", () => {
    const POSTER = "agent-login";
    const OLD = "b".repeat(40);
    const CONFIG = JSON.stringify({
      required_checks: ["test", "head_check"],
      head_check: "head_check",
      bot_logins: [],
      lens_author_associations: ["OWNER"],
      override: { prefix: "override for head", author_association: "OWNER" },
      merge_method: "squash",
      review: {
        version: 1,
        mode: "enforce",
        rules: [
          {
            name: "data",
            weight: "critical",
            paths: ["src/storage/**"],
            lenses: ["data-1", "data-2"],
          },
          { name: "code", weight: "normal", paths: ["**"], lenses: ["code"] },
        ],
        lenses: {
          "data-1": { prompt: ".github/lenses/data.md" },
          "data-2": { prompt: ".github/lenses/data.md" },
          code: { prompt: ".github/lenses/code.md" },
          approach: { prompt: ".github/lenses/approach.md" },
        },
        min_lenses: { critical: 2, normal: 1, light: 0 },
        rounds: { approach_at: 3, max: 4, approach_lens: "approach" },
        findings: true,
        state_line: true,
      },
    });
    /** GitHub with a code lens read of `read`, the comments T3 posted, and what each gh call asked. */
    const github = (
      read: string,
      required = ["test", "head_check"],
      bypass: string = "never",
      classic: Record<string, unknown> | null = null,
    ) => {
      const comments: Array<string> = [];
      const posts: Array<ReadonlyArray<string>> = [];
      const merges: Array<ReadonlyArray<string>> = [];
      const asked: Array<ReadonlyArray<string>> = [];
      /** The head check's runs GitHub lists on the head, and the jobs T3 re-ran. */
      const checkRuns: Array<Record<string, unknown>> = [];
      const reruns: Array<ReadonlyArray<string>> = [];
      /** The workflow of each workflow run (absent: its own), all completed, every job its latest attempt. */
      const workflowOf = new Map<number, number>();
      const script: Script = (_, args, stdin) => {
        asked.push(args);
        if (args[0] === "api" && args[1] === "user") return { stdout: `${POSTER}\n` };
        if (args[1]?.includes("/check-runs?")) {
          return {
            stdout: JSON.stringify({ total_count: checkRuns.length, check_runs: checkRuns }),
          };
        }
        const workflowRunIds = () => [
          ...new Set(
            checkRuns.map((run) =>
              Number(/\/actions\/runs\/(\d+)\//u.exec(String(run.details_url))?.[1]),
            ),
          ),
        ];
        if (args[0] === "api" && args[1]?.startsWith("repos/owner/repo/actions/runs?head_sha=")) {
          const ids = workflowRunIds();
          return {
            stdout: JSON.stringify({
              total_count: ids.length,
              workflow_runs: ids.map((id) => ({
                id,
                workflow_id: workflowOf.get(id) ?? id,
                status: "completed",
                run_attempt: 1,
              })),
            }),
          };
        }
        const latestJobs = /^repos\/owner\/repo\/actions\/runs\/(\d+)\/jobs\?/u.exec(args[1] ?? "");
        if (args[0] === "api" && latestJobs !== null) {
          const jobs = checkRuns
            .filter((run) =>
              String(run.details_url).includes(`/actions/runs/${latestJobs[1]}/job/`),
            )
            .map((run) => ({ id: run.id }));
          return { stdout: JSON.stringify({ total_count: jobs.length, jobs }) };
        }
        if (args[0] === "api" && args[1] === "repos/owner/repo/pulls/7") {
          return { stdout: JSON.stringify({ number: 7, head: { sha: HEAD } }) };
        }
        if (args.includes("POST") && args.some((arg) => arg.includes("/actions/jobs/"))) {
          reruns.push(args);
          return { stdout: "" };
        }
        if (args[1]?.startsWith("repos/owner/repo/rules/branches/")) {
          return {
            stdout: JSON.stringify([
              {
                type: "required_status_checks",
                ruleset_source_type: "Repository",
                ruleset_id: 41,
                parameters: { required_status_checks: required.map((context) => ({ context })) },
              },
            ]),
          };
        }
        if (args[1] === "repos/owner/repo/rulesets/41") {
          return { stdout: JSON.stringify({ id: 41, current_user_can_bypass: bypass }) };
        }
        if (args[1] === "repos/owner/repo/branches/main") {
          return {
            stdout: JSON.stringify({
              name: "main",
              protected: true,
              ...(classic === null ? {} : { protection: { required_status_checks: classic } }),
            }),
          };
        }
        if (args[0] === "pr" && args[1] === "merge") {
          merges.push(args);
          return {};
        }
        if (args.includes("POST")) {
          posts.push(args);
          comments.push((JSON.parse(stdin ?? "{}") as { body: string }).body);
          return {
            stdout: JSON.stringify({
              id: 9,
              node_id: "IC_9",
              html_url: "https://example.test/pull/7#c9",
            }),
          };
        }
        const path = args.find((arg) => arg.startsWith("repos/")) ?? "";
        if (path.includes("/contents/")) return { stdout: CONFIG };
        if (path.includes("/compare/")) {
          return {
            stdout: JSON.stringify({ files: [{ filename: "src/x.ts", status: "modified" }] }),
          };
        }
        if (connectionOf(args) === "reviews") return { stdout: page("reviews", []) };
        const answer = JSON.parse(
          page("comments", [
            node(
              `lens: code · reviewer: x · read at: ${read}\nstate: fine\nblocker: none\nmajor: none`,
              {
                createdAt: "2026-11-22T12:00:00Z",
              },
            ),
            ...comments.map((body) =>
              node(body, {
                createdAt: "2026-11-22T12:05:00Z",
                author: { login: POSTER, __typename: "User" },
              }),
            ),
          ]),
        );
        return { stdout: JSON.stringify(answer) };
      };
      return { comments, posts, merges, asked, checkRuns, reruns, workflowOf, script };
    };
    /** The orchestrator's own thread: a top-level one no other agent drives. */
    const orchestrator = () =>
      new Map<string, unknown>([
        [
          THREAD,
          {
            id: THREAD,
            lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: THREAD },
          },
        ],
      ]);
    const MERGE = ["pr", "merge", "7", "--repo", "owner/repo", "--auto", "--squash"];

    it.effect("a head the lens read: auto-merge pinned to it with gh, nothing posted", () =>
      Effect.gen(function* () {
        const gh = github(HEAD);
        const built = yield* make(gh.script, orchestrator()).server;
        const result = yield* built.arm({ threadId: THREAD, projectId: PROJECT, pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(gh.merges, [[...MERGE, "--match-head-commit", HEAD]]);
        assert.deepStrictEqual(gh.posts, []);
        // It asked GitHub what the base requires: the rulesets and the classic protection of main.
        assert.deepStrictEqual(
          gh.asked.filter((args) => /\/(rules\/)?branches\//u.test(args[1] ?? "")).map((a) => a[1]),
          ["repos/owner/repo/rules/branches/main?per_page=100", "repos/owner/repo/branches/main"],
        );
        // And the ruleset that requires the checks, for whether T3's login may bypass it.
        assert.isTrue(gh.asked.some((args) => args[1] === "repos/owner/repo/rulesets/41"));
      }),
    );

    // A pull request's own green run is enough: lens_arm does not read which tests the run chose, so a
    // run that tested only the chosen tooling tests arms as a full one does.
    it.effect("fork-ci-result required: a green run arms, whichever tests it chose", () =>
      Effect.gen(function* () {
        for (const scope of ["all", "chosen"] as const) {
          const gh = github(HEAD);
          const notices: Array<string> = [];
          const script: Script = (command, args, stdin) => {
            if (args[1] === "repos/owner/repo/check-runs/31/annotations?per_page=100") {
              notices.push(args[1]);
              return { stdout: JSON.stringify([{ title: "tooling tests", message: scope }]) };
            }
            if (args[1]?.includes("/check-runs?check_name=fork-ci-result&")) {
              const run = { id: 31, name: "fork-ci-result", status: "completed" };
              const green = { ...run, conclusion: "success", app: { slug: "github-actions" } };
              return { stdout: JSON.stringify({ total_count: 1, check_runs: [green] }) };
            }
            if (args.some((arg) => arg.includes("/contents/"))) {
              return { stdout: CONFIG.replace('["test",', '["fork-ci-result",') };
            }
            return gh.script(command, args, stdin);
          };
          const built = yield* make(script, orchestrator()).server;
          const result = yield* built.arm({ threadId: THREAD, projectId: PROJECT, pr: 7 });
          assert.strictEqual(result.state, "armed", `${scope}: ${result.next}`);
          assert.deepStrictEqual(gh.merges, [[...MERGE, "--match-head-commit", HEAD]]);
          assert.deepStrictEqual(notices, []);
        }
      }),
    );

    it.effect(
      "the project names another repo than its remote: refused naming both, nothing armed",
      () =>
        Effect.gen(function* () {
          const gh = github(HEAD);
          const built = yield* make(gh.script, orchestrator(), undefined, {
            settings: {
              reviewRules: { preset: "recommended" },
              projectSettingsOverrides: { [PROJECT]: { reviewRulesRepo: "code-owner/code" } },
            },
          }).server;
          const result = yield* built.arm({
            threadId: THREAD,
            projectId: PROJECT,
            pr: 7,
            why: "x",
          });
          assert.strictEqual(result.state, "refused");
          assert.include(result.next, "code-owner/code");
          assert.include(result.next, "owner/repo");
          assert.include(result.next, `projectSettingsOverrides.${PROJECT}.reviewRulesRepo`);
          assert.deepStrictEqual([gh.merges, gh.posts], [[], []]);
        }),
    );

    it.effect("with a why: the override posted once as an issue comment, then armed", () =>
      Effect.gen(function* () {
        const gh = github(OLD);
        const built = yield* make(gh.script, orchestrator()).server;
        const call = { threadId: THREAD, projectId: PROJECT, pr: 7, why: "typo fix" };
        const [first, second] = yield* Effect.all([built.arm(call), built.arm(call)], {
          concurrency: "unbounded",
        });
        assert.strictEqual(first.state, "armed", first.next);
        assert.strictEqual(second.state, "armed", second.next);
        assert.deepStrictEqual(gh.comments, [`override for head ${HEAD}: typo fix`]);
        assert.deepStrictEqual(gh.posts, [
          ["api", "--method", "POST", "repos/owner/repo/issues/7/comments", "--input", "-"],
        ]);
        assert.deepStrictEqual(gh.merges[0], [...MERGE, "--match-head-commit", HEAD]);
      }),
    );

    it.effect(
      "after the override: each workflow's red head_check run on the head is re-run with gh (T5 part 3)",
      () =>
        Effect.gen(function* () {
          const gh = github(OLD);
          const job = (id: number, workflowRun: number, conclusion: string) => ({
            id,
            name: "head_check",
            status: "completed",
            conclusion,
            app: { slug: "github-actions" },
            check_suite: { id: workflowRun },
            details_url: `https://github.com/owner/repo/actions/runs/${workflowRun}/job/${id}`,
          });
          // Workflow runs 1 and 2 are two workflows; 3 and 4 are two runs of a third, the older one red.
          gh.checkRuns.push(
            job(501, 1, "failure"),
            job(601, 2, "failure"),
            job(701, 3, "cancelled"),
            job(801, 4, "success"),
          );
          gh.workflowOf.set(3, 300).set(4, 300);
          const built = yield* make(gh.script, orchestrator()).server;
          const result = yield* built.arm({
            threadId: THREAD,
            projectId: PROJECT,
            pr: 7,
            why: "typo fix",
          });
          assert.strictEqual(result.state, "armed", result.next);
          // It asked for every run of the config's head check on the armed head, one page.
          assert.isTrue(
            gh.asked.some(
              (args) =>
                args[1] ===
                `repos/owner/repo/commits/${HEAD}/check-runs?check_name=head_check&filter=all&per_page=100`,
            ),
          );
          // One list of the head's workflow runs, read again right before each of the two POSTs, and the latest
          // jobs of only each workflow's newest red run: none of the superseded or green ones.
          const listRead = `repos/owner/repo/actions/runs?head_sha=${HEAD}&per_page=100`;
          assert.strictEqual(gh.asked.filter((args) => args[1] === listRead).length, 3);
          assert.deepStrictEqual(
            gh.asked.filter((args) => args[1]?.includes("/jobs?")).map((args) => args[1]),
            [1, 2].map(
              (id) => `repos/owner/repo/actions/runs/${id}/jobs?filter=latest&per_page=100`,
            ),
          );
          assert.isFalse(
            gh.asked.some((args) =>
              /^repos\/owner\/repo\/actions\/runs\/\d+$/u.test(args[1] ?? ""),
            ),
          );
          // The head is read again with one REST call before the POSTs.
          assert.isTrue(gh.asked.some((args) => args[1] === "repos/owner/repo/pulls/7"));
          // The old red run of the third workflow is not re-run: its newer run passed.
          assert.deepStrictEqual(gh.reruns, [
            ["api", "--method", "POST", "repos/owner/repo/actions/jobs/501/rerun"],
            ["api", "--method", "POST", "repos/owner/repo/actions/jobs/601/rerun"],
          ]);
          // The re-runs happen only after the merge is armed, and only the override is posted as a comment.
          const order = gh.asked.map((args) => (args[1] === "merge" ? "merge" : (args[3] ?? "")));
          assert.isBelow(
            order.indexOf("merge"),
            order.indexOf("repos/owner/repo/actions/jobs/501/rerun"),
          );
          assert.strictEqual(gh.posts.length, 1);
        }),
    );

    it.effect(
      "a sub-agent's thread arms nothing, stored lens child or not; nor does a thread not found",
      () =>
        Effect.gen(function* () {
          const gh = github(OLD);
          const shells = orchestrator();
          // A lens delegate_task started: no lens_start record names it, its own lineage does.
          shells.set(CHILD_THREAD, {
            id: CHILD_THREAD,
            lineage: {
              parentThreadId: THREAD,
              relationshipToParent: "subagent",
              rootThreadId: THREAD,
            },
          });
          const built = yield* make(gh.script, shells).server;
          for (const threadId of [CHILD_THREAD, "thread-gone"]) {
            const result = yield* built.arm({
              threadId: ThreadId.make(threadId),
              projectId: PROJECT,
              pr: 7,
              why: "typo fix",
            });
            assert.strictEqual(result.state, "refused", threadId);
            assert.strictEqual(result.code, "call");
          }
          assert.deepStrictEqual([gh.posts, gh.merges], [[], []]);
        }),
    );

    it.effect("GitHub does not require head_check on main: nothing posted or armed", () =>
      Effect.gen(function* () {
        const gh = github(OLD, ["test"]);
        const built = yield* make(gh.script, orchestrator()).server;
        const result = yield* built.arm({
          threadId: THREAD,
          projectId: PROJECT,
          pr: 7,
          why: "typo fix",
        });
        assert.strictEqual(result.code, "gate", result.next);
        assert.deepStrictEqual([gh.posts, gh.merges], [[], []]);
      }),
    );

    it.effect(
      "head_check required only by a rule T3's login may bypass: nothing posted or armed",
      () =>
        Effect.gen(function* () {
          for (const [bypass, classic] of [
            ["always", null],
            ["pull_requests_only", null],
            // The ruleset binds no head_check; classic protection requires it, but not of admins.
            ["never", { enforcement_level: "non_admins", contexts: ["head_check"] }],
          ] as const) {
            const gh = github(OLD, bypass === "never" ? ["test"] : undefined, bypass, classic);
            const built = yield* make(gh.script, orchestrator()).server;
            const result = yield* built.arm({
              threadId: THREAD,
              projectId: PROJECT,
              pr: 7,
              why: "typo fix",
            });
            assert.strictEqual(result.code, "gate", `${bypass}: ${result.next}`);
            assert.include(result.next, "may bypass");
            assert.deepStrictEqual([gh.posts, gh.merges], [[], []]);
          }
        }),
    );

    it.effect("classic protection that includes administrators binds T3's login", () =>
      Effect.gen(function* () {
        const gh = github(HEAD, ["test"], "never", {
          enforcement_level: "everyone",
          contexts: ["head_check"],
        });
        const built = yield* make(gh.script, orchestrator()).server;
        const result = yield* built.arm({ threadId: THREAD, projectId: PROJECT, pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
      }),
    );

    it.effect("a deleted override is asked for by its id and never posted again", () =>
      Effect.gen(function* () {
        const gh = github(OLD);
        let deleted = false;
        const script: Script = (command, args, stdin) => {
          if (args[1] === "repos/owner/repo/issues/comments/9") {
            return deleted ? { code: 1, stderr: "gh: Not Found (HTTP 404)" } : { stdout: "9" };
          }
          if (args[1] === "graphql" && args.some((arg) => arg.includes("minimizeComment"))) {
            return {
              stdout: JSON.stringify({
                data: { minimizeComment: { minimizedComment: { isMinimized: true } } },
              }),
            };
          }
          // GitHub refuses the merge, so the override stays; then a person deletes it.
          if (args[0] === "pr" && args[1] === "merge") return { code: 1, stderr: "not allowed" };
          return gh.script(command, args, stdin);
        };
        const built = yield* make(script, orchestrator()).server;
        const call = { threadId: THREAD, projectId: PROJECT, pr: 7, why: "typo fix" };
        const first = yield* built.arm(call);
        assert.strictEqual(first.state, "failed", first.next);
        assert.strictEqual(gh.comments.length, 1);
        gh.comments.length = 0;
        deleted = true;
        const again = yield* built.arm(call);
        assert.strictEqual(again.code, "withdrawn", again.next);
        assert.strictEqual(gh.posts.length, 1);
      }),
    );

    describe("a lens report takes the round's next step (review rounds part 2)", () => {
      const lensChild = {
        requestId: "lens/owner/repo#7/aaaaaaa/code",
        key: "code",
        prs: [{ number: 7, head: HEAD }],
        taskId: "task-1",
        childThreadId: CHILD_THREAD,
        parentThreadId: THREAD,
        startedAt: "2026-11-22T11:59:30Z",
      };
      /** The round step's sends, and a signal once the first is made (the step runs after the report's answer). */
      const roundsOf = Effect.gen(function* () {
        const sent: Array<WaitMessage> = [];
        const first = yield* Deferred.make<void>();
        const rounds: LensStartRounds = {
          deliver: (message) =>
            Effect.sync(() => sent.push(message)).pipe(
              Effect.andThen(Deferred.succeed(first, undefined)),
              Effect.as({ type: "delivered" } as const),
            ),
        };
        return { sent, first, rounds };
      });
      const report = (built: Effect.Success<ReturnType<typeof make>["server"]>, body: string) =>
        built.report({
          threadId: ThreadId.make(CHILD_THREAD),
          projectId: PROJECT,
          reviewer: "model-x",
          pr: 7,
          body,
        });
      /** A thread that links #7 (before the round's lens started, by default): top-level, or a sub-agent of `parent`. */
      const linked = (
        id: string,
        parent: string | null = null,
        linkedAt = "2026-11-22T11:00:00Z",
      ) => ({
        id,
        lineage: {
          parentThreadId: parent,
          relationshipToParent: parent === null ? null : "subagent",
          rootThreadId: parent ?? id,
        },
        pullRequests: [
          {
            host: "github.com",
            repository: "owner/repo",
            number: 7,
            url: "https://github.com/owner/repo/pull/7",
            source: "agent",
            linkedAt,
          },
        ],
      });

      it.effect(
        "a clean head on green CI: T3 arms it for a full-access orchestrator, else tells it why to call lens_arm",
        () =>
          Effect.gen(function* () {
            const modes = (runtimeMode: string, linkOrigin?: object) => ({
              runtimeMode,
              interactionMode: "default",
              deletedAt: null,
              archivedAt: null,
              ...(linkOrigin === undefined ? {} : { linkOrigin }),
            });
            const cases: ReadonlyArray<[object, string | null]> = [
              [modes("full-access"), null],
              [
                modes("approval-required"),
                "runs in approval-required/default, and lens_arm needs full-access/default",
              ],
              [
                modes("full-access", {
                  sessionId: "s-1",
                  label: "the laptop",
                  access: "read-only",
                }),
                "was started through the laptop, a link below full access",
              ],
            ];
            for (const [own, why] of cases) {
              const gh = github(HEAD);
              gh.checkRuns.push({
                id: 801,
                name: "head_check",
                status: "completed",
                conclusion: "success",
                app: { slug: "github-actions" },
                check_suite: { id: 4 },
                details_url: "https://github.com/owner/repo/actions/runs/4/job/801",
              });
              const shells = orchestrator();
              shells.set(THREAD, { ...(shells.get(THREAD) as object), ...own });
              const { sent, first, rounds } = yield* roundsOf;
              // The step runs after the report's answer; an arm sends nothing, so its merge call is the milestone.
              const merged = yield* Deferred.make<void>();
              const script: Script = (command, args, stdin) => {
                const out = gh.script(command, args, stdin);
                if (args[0] === "pr" && args[1] === "merge")
                  Deferred.doneUnsafe(merged, Effect.void);
                return out;
              };
              const built = yield* make(script, shells, rounds).server;
              yield* (yield* worldOf(built)).children.add(lensChild);
              const answer = yield* report(built, "state: fine\nblocker: none\nmajor: none");
              assert.strictEqual(answer.type, "posted");
              if (why === null) {
                yield* Deferred.await(merged);
                assert.deepStrictEqual(gh.merges, [[...MERGE, "--match-head-commit", HEAD]]);
                assert.deepStrictEqual(sent, []);
                continue;
              }
              yield* Deferred.await(first);
              assert.deepStrictEqual(
                sent.map((message) => [message.threadId, message.messageId]),
                [[THREAD, `review-round-arm:7:${HEAD}:${THREAD}`]],
              );
              assert.include(sent[0]?.text, why);
              assert.include(sent[0]?.text, "so T3 did not run lens_arm; call it yourself to arm.");
              assert.deepStrictEqual(gh.merges, []);
            }
          }),
      );

      it.effect(
        "a major on this head: the orchestrator's one linked child gets the fix message",
        () =>
          Effect.gen(function* () {
            const gh = github(OLD);
            const shells = orchestrator();
            // The orchestrator and its lens child link the pull request too: neither is the writer.
            shells.set(THREAD, { ...linked(THREAD), ...(shells.get(THREAD) as object) });
            shells.set(CHILD_THREAD, linked(CHILD_THREAD, THREAD));
            shells.set("thread-writer", linked("thread-writer", THREAD));
            // Threads the orchestrator did not start never count: the lens's own sub-agent, another top-level one.
            shells.set("thread-lens-helper", linked("thread-lens-helper", CHILD_THREAD));
            shells.set("thread-elsewhere", linked("thread-elsewhere"));
            const { sent, first, rounds } = yield* roundsOf;
            const built = yield* make(gh.script, shells, rounds).server;
            yield* (yield* worldOf(built)).children.add(lensChild);
            const answer = yield* report(
              built,
              "state: not safe to merge\nblocker: none\nmajor: the cache never expires",
            );
            assert.strictEqual(answer.type, "posted");
            yield* Deferred.await(first);
            assert.deepStrictEqual(
              sent.map((message) => message.threadId),
              ["thread-writer"],
            );
            assert.include(sent[0]?.text, "the cache never expires");
            assert.match(sent[0]?.messageId ?? "", /^review-round-fix:7:a{40}:thread-writer$/u);
          }),
      );

      it.effect(
        "a lens started with plain delegate_task links it after the round began: never the writer",
        () =>
          Effect.gen(function* () {
            const gh = github(OLD);
            const shells = orchestrator();
            // The writer has settled (not open); the other lens linked #7 after the round's lens started.
            shells.set(
              "thread-plain-lens",
              linked("thread-plain-lens", THREAD, "2026-11-22T11:59:45Z"),
            );
            const { sent, first, rounds } = yield* roundsOf;
            const built = yield* make(gh.script, shells, rounds).server;
            yield* (yield* worldOf(built)).children.add(lensChild);
            const answer = yield* report(
              built,
              "state: not safe to merge\nblocker: none\nmajor: the cache never expires",
            );
            assert.strictEqual(answer.type, "posted");
            yield* Deferred.await(first);
            assert.deepStrictEqual(
              sent.map((message) => message.threadId),
              [THREAD],
            );
            assert.include(sent[0]?.text, "no open thread you started links this pull request");
          }),
      );

      it.effect(
        "only threads the orchestrator did not start link it: the orchestrator relays the fix",
        () =>
          Effect.gen(function* () {
            const gh = github(OLD);
            const shells = orchestrator();
            shells.set("thread-lens-helper", linked("thread-lens-helper", CHILD_THREAD));
            shells.set("thread-elsewhere", linked("thread-elsewhere"));
            const { sent, first, rounds } = yield* roundsOf;
            const built = yield* make(gh.script, shells, rounds).server;
            yield* (yield* worldOf(built)).children.add(lensChild);
            const answer = yield* report(
              built,
              "state: not safe to merge\nblocker: none\nmajor: the cache never expires",
            );
            assert.strictEqual(answer.type, "posted");
            yield* Deferred.await(first);
            assert.deepStrictEqual(
              sent.map((message) => message.threadId),
              [THREAD],
            );
            assert.include(sent[0]?.text, "no open thread you started links this pull request");
          }),
      );

      it.effect("a send a restart left pending goes out on start, with no further report", () =>
        Effect.gen(function* () {
          const gh = github(HEAD);
          const { sent, first, rounds } = yield* roundsOf;
          const key = `review-round-arm:7:${HEAD}`;
          const pending = {
            key,
            idKey: key,
            projectId: PROJECT,
            pr: 7,
            head: HEAD,
            reporter: CHILD_THREAD,
            parent: THREAD,
            role: "parent",
            to: THREAD,
            text: "Call lens_arm for #7",
            fix: null,
            state: "pending",
          };
          yield* Effect.gen(function* () {
            const config = yield* ServerConfig;
            const fs = yield* FileSystem.FileSystem;
            const path = yield* Path.Path;
            yield* fs.makeDirectory(config.stateDir, { recursive: true });
            yield* fs.writeFileString(
              path.join(config.stateDir, "review-round-sends.json"),
              JSON.stringify({ version: 1, sends: [pending] }),
            );
            // The server stops (its scope closes) before the state folder goes, as at a real shutdown.
            yield* Effect.scoped(
              makeLensStartServer(rounds).pipe(Effect.andThen(Deferred.await(first))),
            );
          }).pipe(Effect.provide(scene({ current: gh.script }, orchestrator())));
          assert.deepStrictEqual(
            sent.map((message) => [message.threadId, message.messageId]),
            [[THREAD, `${key}:${THREAD}`]],
          );
          // The head was read first: a send for a head that moved would be dropped.
          assert.isTrue(gh.asked.some((args) => args[1] === "repos/owner/repo/pulls/7"));
        }),
      );

      it.effect(
        "a server stopped half-way through a pending send leaves it pending; the next start sends it",
        () =>
          Effect.gen(function* () {
            const gh = github(HEAD);
            const key = `review-round-arm:7:${HEAD}`;
            const pending = {
              key,
              idKey: key,
              projectId: PROJECT,
              pr: 7,
              head: HEAD,
              reporter: CHILD_THREAD,
              parent: THREAD,
              role: "parent",
              to: THREAD,
              text: "Call lens_arm for #7",
              fix: null,
              state: "pending",
            };
            const { sent, first, rounds } = yield* roundsOf;
            // The first server's send never answers: it is under way when the server stops.
            const entered = yield* Deferred.make<void>();
            let stopped = false;
            const hanging: LensStartRounds = {
              deliver: () =>
                Deferred.succeed(entered, undefined).pipe(
                  Effect.andThen(Effect.never),
                  Effect.onInterrupt(() =>
                    Effect.sync(() => {
                      stopped = true;
                    }),
                  ),
                ),
            };
            const stored = yield* Effect.gen(function* () {
              const config = yield* ServerConfig;
              const fs = yield* FileSystem.FileSystem;
              const path = yield* Path.Path;
              const file = path.join(config.stateDir, "review-round-sends.json");
              yield* fs.makeDirectory(config.stateDir, { recursive: true });
              yield* fs.writeFileString(file, JSON.stringify({ version: 1, sends: [pending] }));
              yield* Effect.scoped(
                makeLensStartServer(hanging).pipe(Effect.andThen(Deferred.await(entered))),
              );
              // Stopped: its send ended with it, and the record still waits.
              assert.isTrue(stopped, "the stopped server's send was not stopped");
              const left = JSON.parse(yield* fs.readFileString(file)).sends;
              // It runs again on the same state folder: the send goes out, once.
              yield* Effect.scoped(
                makeLensStartServer(rounds).pipe(Effect.andThen(Deferred.await(first))),
              );
              return left;
            }).pipe(Effect.provide(scene({ current: gh.script }, orchestrator())));
            assert.deepStrictEqual(
              stored.map((record: { state: string }) => record.state),
              ["pending"],
            );
            assert.deepStrictEqual(
              sent.map((message) => [message.threadId, message.messageId]),
              [[THREAD, `${key}:${THREAD}`]],
            );
          }),
      );

      it.effect("a report no stored child made takes no step: nothing is read or sent", () =>
        Effect.gen(function* () {
          const gh = github(HEAD);
          const { sent, rounds } = yield* roundsOf;
          const built = yield* make(gh.script, orchestrator(), rounds).server;
          yield* (yield* worldOf(built)).children.add(lensChild);
          const answer = yield* built.report({
            threadId: ThreadId.make("thread-someone-else"),
            projectId: PROJECT,
            reviewer: "model-x",
            pr: 7,
            body: "state: fine\nblocker: none\nmajor: none",
          });
          assert.strictEqual(answer.type, "refused");
          yield* Effect.yieldNow.pipe(Effect.repeat({ times: 50 }));
          assert.deepStrictEqual(sent, []);
          assert.isFalse(gh.asked.some((args) => args[1]?.includes("/check-runs?")));
        }),
      );
    });
  });
});
