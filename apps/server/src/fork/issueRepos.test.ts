// oxlint-disable effecttsgo/node-builtin-import -- makes real workspace folders, as the server reads them.
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { describe, expect, it } from "@effect/vitest";
import { type ProjectId } from "@t3tools/contracts/baseSchemas";
import { IssueTrackerKind, type IssueTrackerProjectBinding } from "@t3tools/contracts/issue";
import { type OrchestrationProjectShell } from "@t3tools/contracts/orchestrationProject";
import { SourceControlProviderKind } from "@t3tools/contracts/sourceControl";
import type { IssueTrackerApi } from "@t3tools/source-control-core/server/IssueTracker";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import { afterAll, beforeEach } from "vite-plus/test";

import * as IssueService from "../issue/IssueService.ts";
import * as IssueTrackerRegistry from "../issue/IssueTrackerRegistry.ts";
import * as IssueTrackerBindings from "../persistence/IssueTrackerBindings.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import {
  __testing,
  applyIssuesConfig,
  failWhenFileHidHost,
  readIssuesConfig,
  unreadableFileFailure,
} from "./issueRepos.ts";

const roots: string[] = [];
afterAll(() =>
  Promise.all(roots.map((root) => NodeFSP.rm(root, { recursive: true, force: true }))),
);
// What a read remembers (what was logged, which file was unreadable) starts empty in each test,
// as after a server restart.
beforeEach(() => __testing.clear());

/** Rewrites the file in a workspace from `workspace`, as a person editing it would. */
const rewrite = (root: string, text: string) =>
  Effect.promise(() => NodeFSP.writeFile(NodePath.join(root, ".t3code", "issues.json"), text));

/** The warnings the server's logger receives while `effect` runs, about the file. */
const fileWarnings = <A, E, R>(effect: (count: () => number) => Effect.Effect<A, E, R>) => {
  const logs: Array<{ readonly level: string; readonly message: unknown }> = [];
  const serverLogger = Logger.layer(
    [Logger.make(({ logLevel, message }) => logs.push({ level: logLevel, message }))],
    { mergeWithExisting: false },
  );
  const count = () =>
    logs.filter(
      (log) => log.level === "Warn" && JSON.stringify(log.message).includes("issues.json"),
    ).length;
  return effect(count).pipe(Effect.provide(serverLogger));
};

/** A workspace root whose `.t3code/issues.json` is what `make` puts at that path. */
const inPlaceOfFile = (make: (file: string) => Promise<void>) =>
  Effect.promise(async () => {
    const root = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "fork-issue-repos-"));
    roots.push(root);
    await NodeFSP.mkdir(NodePath.join(root, ".t3code"));
    await make(NodePath.join(root, ".t3code", "issues.json"));
    return root;
  });

/** A workspace root holding `.t3code/issues.json` with `text`, or no file when `text` is null. */
const workspace = (text: string | null) =>
  Effect.promise(async () => {
    const root = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "fork-issue-repos-"));
    roots.push(root);
    if (text !== null) {
      await NodeFSP.mkdir(NodePath.join(root, ".t3code"));
      await NodeFSP.writeFile(NodePath.join(root, ".t3code", "issues.json"), text);
    }
    return root;
  });

const UPSTREAM = { tracker: "github", host: "github.com", scope: "acme/web" };
const OWN = { tracker: "github", host: "github.com", scope: "me/web" };
const LINEAR = { tracker: "linear", host: "linear.app", scope: "ENG" };
const STANDALONE = new Set(["linear"]);

// Which repositories does a project list for each state of its file?
describe("applyIssuesConfig", () => {
  const guessed = [LINEAR, UPSTREAM, OWN];
  const named = (repositories: ReadonlyArray<string> | undefined) =>
    ({ kind: "named", repositories, version: "v" }) as const;

  it("keeps upstream's guess without a file, or a file without repositories", () => {
    expect(applyIssuesConfig(guessed, STANDALONE, { kind: "absent" })).toEqual({
      bindings: guessed,
      ignored: [],
    });
    expect(applyIssuesConfig(guessed, STANDALONE, named(undefined))).toEqual({
      bindings: guessed,
      ignored: [],
    });
  });

  it("lists only the named repositories, so a fork's upstream drops out", () => {
    expect(applyIssuesConfig(guessed, STANDALONE, named(["Me/Web"]))).toEqual({
      bindings: [LINEAR, OWN],
      ignored: [],
    });
  });

  // The file comes with any clone or branch, so a name it adds must never
  // become a repository T3 writes to. It narrows the guess only.
  it("ignores a named repository git did not guess, so the file cannot add one", () => {
    expect(
      applyIssuesConfig(guessed, STANDALONE, named(["me/web", "victim/private", "Victim/Private"])),
    ).toEqual({ bindings: [LINEAR, OWN], ignored: ["victim/private"] });
  });

  it("lists no git-host repository for an empty list, or with nothing guessed to serve it", () => {
    expect(applyIssuesConfig(guessed, STANDALONE, named([]))).toEqual({
      bindings: [LINEAR],
      ignored: [],
    });
    expect(applyIssuesConfig([LINEAR], STANDALONE, named(["me/web"]))).toEqual({
      bindings: [LINEAR],
      ignored: ["me/web"],
    });
  });

  it("fails closed on an unreadable file: no git-host repository, the standalone tracker kept", () => {
    expect(
      applyIssuesConfig(guessed, STANDALONE, { kind: "unreadable", detail: "x", version: "v" }),
    ).toEqual({ bindings: [LINEAR], ignored: [] });
  });
});

// Does the server read the file as a person writes it, and tell a missing file from a broken one?
describe("readIssuesConfig", () => {
  it.effect("reads the named repositories, with a version that follows the content", () =>
    Effect.gen(function* () {
      const root = yield* workspace('{ "repositories": ["me/web"] }');
      const first = yield* readIssuesConfig(root);
      expect(first).toMatchObject({ kind: "named", repositories: ["me/web"] });
      expect(yield* readIssuesConfig(root)).toEqual(first);
      const other = yield* readIssuesConfig(yield* workspace('{ "repositories": ["me/app"] }'));
      expect(other).toMatchObject({ kind: "named" });
      expect((other as { version: string }).version).not.toBe(
        (first as { version: string }).version,
      );
    }),
  );

  it.effect("reads a missing file, or a missing folder, as absent", () =>
    Effect.gen(function* () {
      expect(yield* readIssuesConfig(yield* workspace(null))).toEqual({ kind: "absent" });
      expect(yield* readIssuesConfig("/nonexistent-fork-issue-repos")).toEqual({
        kind: "absent",
      });
    }),
  );

  it.effect("ignores keys it does not know, so a newer file still reads", () =>
    Effect.gen(function* () {
      const root = yield* workspace('{ "repositories": [], "later": true }');
      expect(yield* readIssuesConfig(root)).toMatchObject({ kind: "named", repositories: [] });
    }),
  );

  it.effect("reads broken JSON, a bad name or a folder in the file's place as unreadable", () =>
    Effect.gen(function* () {
      for (const text of [
        "{ nope",
        '{ "repositories": ["me web"] }',
        '{ "repositories": "me/web" }',
        // A file caught half-written.
        '{ "repositories": ["me/w',
        "",
      ]) {
        expect((yield* readIssuesConfig(yield* workspace(text))).kind, text).toBe("unreadable");
      }
      const root = yield* workspace(null);
      yield* Effect.promise(() =>
        NodeFSP.mkdir(NodePath.join(root, ".t3code", "issues.json"), { recursive: true }),
      );
      expect((yield* readIssuesConfig(root)).kind).toBe("unreadable");
    }),
  );

  // The file comes with any clone, and git keeps symbolic links: what a clone may put in the
  // file's place must neither crash the server (a link to /dev/zero reads until memory runs out)
  // nor hold one of the shared file threads (a FIFO's open waits for a writer).
  it.effect("reads a symbolic link to /dev/zero as unreadable, without reading it", () =>
    Effect.gen(function* () {
      const root = yield* inPlaceOfFile((file) => NodeFSP.symlink("/dev/zero", file));
      expect(yield* readIssuesConfig(root)).toMatchObject({ kind: "unreadable" });
    }),
  );

  // quarantine: #1838 Windows has no FIFOs among its files.
  it.effect.skipIf(HostProcess.Platform.defaultValue() === "win32")(
    "reads a FIFO as unreadable, without waiting for a writer",
    () =>
      Effect.gen(function* () {
        const root = yield* inPlaceOfFile(async (file) => {
          NodeChildProcess.execFileSync("mkfifo", [file]);
        });
        expect(yield* readIssuesConfig(root)).toMatchObject({ kind: "unreadable" });
      }),
  );

  it.effect("reads a file over 64 KiB as unreadable, and one of exactly 64 KiB", () =>
    Effect.gen(function* () {
      const text = '{ "repositories": ["me/web"] }';
      const atLimit = text + " ".repeat(64 * 1024 - text.length);
      expect(yield* readIssuesConfig(yield* workspace(atLimit))).toMatchObject({
        kind: "named",
        repositories: ["me/web"],
      });
      expect(yield* readIssuesConfig(yield* workspace(`${atLimit} `))).toMatchObject({
        kind: "unreadable",
      });
    }),
  );

  // A link to a regular file in the repository is refused too: a link may point anywhere, and
  // the file needs none.
  it.effect("reads a symbolic link to a regular file as unreadable", () =>
    Effect.gen(function* () {
      const root = yield* inPlaceOfFile(async (file) => {
        const target = NodePath.join(NodePath.dirname(file), "real.json");
        await NodeFSP.writeFile(target, '{ "repositories": ["me/web"] }');
        await NodeFSP.symlink("real.json", file);
      });
      expect(yield* readIssuesConfig(root)).toMatchObject({ kind: "unreadable" });
    }),
  );
});

// Through the seam in IssueService.ts: does a fork checkout that names its own repository stop
// listing and writing to its upstream, while still reading an upstream link ?
describe("IssueService with .t3code/issues.json", () => {
  const GITHUB = IssueTrackerKind.make("github");

  const forkProject = (workspaceRoot: string, id = "fork"): OrchestrationProjectShell => ({
    id: id as ProjectId,
    title: id,
    workspaceRoot,
    repositoryIdentity: {
      canonicalKey: "github.com/acme/web",
      locator: {
        source: "git-remote",
        remoteName: "upstream",
        remoteUrl: "https://github.com/acme/web.git",
      },
      provider: SourceControlProviderKind.make("github"),
      displayName: "acme/web",
      origin: { canonicalKey: "github.com/me/web" },
    },
    defaultModelSelection: null,
    scripts: [],
    createdAt: "2026-07-01T00:00:00Z",
    updatedAt: "2026-07-01T00:00:00Z",
  });

  const service = (
    projects: ReadonlyArray<OrchestrationProjectShell>,
    writes: string[],
    bindings = new Map<ProjectId, IssueTrackerProjectBinding>(),
    canonical?: string,
  ) => {
    const tracker = {
      kind: GITHUB,
      capabilities: {
        create: true,
        edit: true,
        comment: true,
        labels: true,
        assignees: true,
        reactions: false,
        templates: false,
        linkedPullRequests: true,
        events: true,
        search: true,
      },
      repositoryName: (scope) => Effect.succeed(canonical ?? scope),
      create: ({ scope }) =>
        Effect.sync(() => {
          writes.push(scope);
          return { key: "1", displayKey: "#1", url: `https://github.com/${scope}/issues/1` };
        }),
      getIssueLink: ({ scope }) =>
        Effect.succeed({
          title: "One",
          displayKey: "#1",
          url: `https://github.com/${canonical ?? scope}/issues/1`,
        }),
      getViewer: () => Effect.succeed("me"),
      listIssues: (input) =>
        Effect.succeed({
          items: [
            {
              key: "1",
              displayKey: "#1",
              title: `Issue of ${input.scope}`,
              url: `https://github.com/${input.scope}/issues/1`,
              author: null,
              state: { category: "open", name: "open" },
              createdAt: "2026-07-01T00:00:00Z",
              updatedAt: "2026-07-02T00:00:00Z",
              closedAt: null,
              assignees: [],
              labels: [],
              commentCount: 0,
            },
          ],
          nextCursor: null,
        }),
      getIssue: () => Effect.die("not read"),
      getComments: () => Effect.succeed({ comments: [], nextCursor: null }),
      comment: (input) => Effect.sync(() => void writes.push(input.scope)),
      update: () => Effect.void,
      setState: () => Effect.void,
    } as IssueTrackerApi;
    return IssueService.IssueService.pipe(
      Effect.provide(
        IssueService.layer.pipe(
          Layer.provide(
            Layer.mergeAll(
              Layer.mock(IssueTrackerBindings.IssueTrackerBindingsRepository)({
                list: () => Effect.succeed(bindings),
              }),
              Layer.succeed(
                IssueTrackerRegistry.IssueTrackerRegistry,
                IssueTrackerRegistry.fromTrackers([tracker]),
              ),
              Layer.mock(ProjectService.ProjectService)({
                listShells: () => Effect.succeed(projects),
                getShell: (projectId) =>
                  Effect.succeed(Option.fromNullishOr(projects.find((p) => p.id === projectId))),
              }),
              Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({
                resolve: () => Effect.succeed(null),
              }),
            ),
          ),
        ),
      ),
    );
  };

  const comment = (scope: string, projectId = "fork") => ({
    projectId: projectId as ProjectId,
    tracker: GITHUB,
    host: "github.com",
    scope,
    key: "1",
    body: "ok",
  });

  it.effect(
    "uses the Settings repository without git until removed, never one supplied by a file",
    () =>
      Effect.gen(function* () {
        const root = yield* workspace('{"repositories":["me/web","other/private"]}');
        const { repositoryIdentity: _, ...notes } = forkProject(root);
        const writes: string[] = [];
        const bindings = new Map<ProjectId, IssueTrackerProjectBinding>();
        const issues = yield* service([notes], writes, bindings);
        const url = "https://github.com/me/web/issues/1";
        const scope = () => issues.projectScope(notes.id);
        for (const failure of [
          yield* Effect.flip(scope()),
          yield* Effect.flip(issues.resolveUrl(url, notes.id)),
        ]) {
          expect(failure.message).toContain("GitHub repository");
          expect(failure.message).toContain("Retrying");
        }
        bindings.set(notes.id, { tracker: GITHUB, scope: "me/web" });
        expect((yield* issues.list({ state: "open" })).entries.map((row) => row.scope)).toEqual([
          "me/web",
        ]);
        const created = yield* issues.create({
          ...(yield* scope()),
          title: "One",
          body: "",
          labels: [],
          assignees: [],
        });
        const resolved = yield* issues.resolveUrl(created.url, notes.id);
        expect(resolved).toMatchObject({ projectId: notes.id, scope: "me/web", writable: true });
        const link = yield* issues.linkMetadata(resolved);
        expect(link.url).toBe(url);
        yield* Effect.flip(issues.comment(comment("other/private")));
        bindings.delete(notes.id);
        yield* Effect.flip(issues.comment(comment("me/web")));
        expect((yield* issues.list({ state: "open" })).entries).toEqual([]);
        expect(writes).toEqual(["me/web"]);
      }),
  );

  it.effect("refuses a renamed repository and gives a real remote precedence", () =>
    Effect.gen(function* () {
      const project = forkProject(yield* workspace(null));
      const { repositoryIdentity: _, ...notes } = project;
      const writes: string[] = [];
      const bindings = new Map([[notes.id, { tracker: GITHUB, scope: "team/old" }]]);
      const issues = yield* service([notes], writes, bindings, "team/new");
      expect((yield* issues.list({ state: "open" })).errors[0]?.message).toContain("team/old");
      expect((yield* Effect.flip(issues.comment(comment("team/old")))).message).toContain(
        "Settings",
      );
      yield* Effect.flip(issues.linkMetadata(comment("team/old")));
      const checkout = yield* service([project], writes, bindings);
      yield* Effect.flip(checkout.comment(comment("team/old")));
      yield* checkout.comment(comment("me/web"));
      expect(writes).toEqual(["me/web"]);
    }),
  );

  it.effect("lists and writes only the named repository", () =>
    Effect.gen(function* () {
      const writes: string[] = [];
      const root = yield* workspace('{ "repositories": ["me/web"] }');
      const issues = yield* service([forkProject(root)], writes);
      const listed = yield* issues.list({ state: "open" });
      expect(listed.entries.map((entry) => entry.scope)).toEqual(["me/web"]);
      expect(listed.scopes?.map((scope) => scope.scope)).toEqual(["me/web"]);
      yield* issues.comment(comment("me/web"));
      const refused = yield* Effect.flip(issues.comment(comment("acme/web")));
      expect(refused).toMatchObject({ _tag: "IssueOperationError", reason: "read-only" });
      expect(writes).toEqual(["me/web"]);
    }),
  );

  it.effect("keeps upstream's guess, upstream included, for a project without the file", () =>
    Effect.gen(function* () {
      const writes: string[] = [];
      const issues = yield* service([forkProject(yield* workspace(null))], writes);
      const listed = yield* issues.list({ state: "open" });
      expect(listed.entries.map((entry) => entry.scope).toSorted()).toEqual(["acme/web", "me/web"]);
      yield* issues.comment(comment("acme/web"));
      expect(writes).toEqual(["acme/web"]);
    }),
  );

  // A file naming a repository no git remote names gave the project
  // write access there. Now the name is ignored: never listed, and a link there opens read-only,
  // as any repository on the host does.
  it.effect("neither lists nor writes a repository the file names but git does not", () =>
    Effect.gen(function* () {
      const writes: string[] = [];
      const root = yield* workspace('{ "repositories": ["me/web", "victim/private"] }');
      const issues = yield* service([forkProject(root)], writes);
      const listed = yield* issues.list({ state: "open" });
      expect(listed.scopes?.map((scope) => scope.scope)).toEqual(["me/web"]);
      expect(listed.entries.map((entry) => entry.scope)).toEqual(["me/web"]);
      const refused = yield* Effect.flip(issues.comment(comment("victim/private")));
      expect(refused).toMatchObject({ _tag: "IssueOperationError", reason: "read-only" });
      expect(writes).toEqual([]);
    }),
  );

  // One typo must not fill the server log.
  it.effect("warns once per version of a broken file, and again when it breaks anew", () =>
    fileWarnings((warnings) =>
      Effect.gen(function* () {
        const root = yield* workspace("{ nope");
        const issues = yield* service([forkProject(root)], []);
        for (let i = 0; i < 3; i++) yield* issues.list({ state: "open" });
        expect(warnings()).toBe(1);
        // Run again after an edit that is still broken: one more.
        yield* rewrite(root, '{ "repositories": ["me web"] }');
        yield* issues.list({ state: "open" });
        yield* issues.list({ state: "open" });
        expect(warnings()).toBe(2);
        // Fixed: quiet. Broken again, as it first was: logged again.
        yield* rewrite(root, '{ "repositories": ["me/web"] }');
        yield* issues.list({ state: "open" });
        expect(warnings()).toBe(2);
        yield* rewrite(root, "{ nope");
        yield* issues.list({ state: "open" });
        yield* issues.list({ state: "open" });
        expect(warnings()).toBe(3);
      }),
    ),
  );

  it.effect("fails closed on a symbolic link to /dev/zero, warning once", () =>
    fileWarnings((warnings) =>
      Effect.gen(function* () {
        const root = yield* inPlaceOfFile((file) => NodeFSP.symlink("/dev/zero", file));
        const issues = yield* service([forkProject(root)], []);
        for (let i = 0; i < 3; i++) {
          const listed = yield* issues.list({ state: "open" });
          expect(listed.entries).toEqual([]);
        }
        expect(warnings()).toBe(1);
      }),
    ),
  );

  it.effect("warns once about a name it ignores, not on every request", () =>
    fileWarnings((warnings) =>
      Effect.gen(function* () {
        const root = yield* workspace('{ "repositories": ["me/web", "victim/private"] }');
        const issues = yield* service([forkProject(root)], []);
        for (let i = 0; i < 3; i++) yield* issues.list({ state: "open" });
        expect(warnings()).toBe(1);
        yield* rewrite(root, '{ "repositories": ["me/web"] }');
        yield* issues.list({ state: "open" });
        expect(warnings()).toBe(1);
      }),
    ),
  );

  // While the file is broken, the reason a link fails is the file, not "no project is on the
  // host". What `unreadableFileFailure` returns:
  it.effect("names the broken file as the reason the project serves none of its git host", () =>
    Effect.gen(function* () {
      const root = yield* workspace("{ nope");
      const project = forkProject(root);
      const issues = yield* service([project], []);
      const listed = yield* issues.list({ state: "open" });
      expect(listed.entries).toEqual([]);
      const reason = unreadableFileFailure(project.id, "GitHub.com");
      expect(reason).toMatchObject({ _tag: "IssueOperationError", operation: "issuesConfig" });
      expect(reason?.detail).toContain('"fork"');
      expect(reason?.detail).toContain(NodePath.join(".t3code", "issues.json"));
      expect(unreadableFileFailure(project.id)).not.toBeNull();
      // Only the git host the file hid, and only for this project.
      expect(unreadableFileFailure(project.id, "linear.app")).toBeNull();
      expect(unreadableFileFailure("other" as ProjectId, "github.com")).toBeNull();
      const there = { listShells: () => Effect.succeed([project]) };
      const hid = yield* Effect.flip(failWhenFileHidHost("github.com", there));
      expect(hid.detail).toBe(reason?.detail);
      // A project deleted since its last read is not named.
      yield* failWhenFileHidHost("github.com", { listShells: () => Effect.succeed([]) });
      // Fixed: the reason is gone at the next read.
      yield* rewrite(root, '{ "repositories": ["me/web"] }');
      yield* issues.list({ state: "open" });
      expect(unreadableFileFailure(project.id, "github.com")).toBeNull();
      yield* failWhenFileHidHost("github.com", there);
    }),
  );

  // The rule is per project. A project with the file never lists or
  // writes upstream; a second project on the same repository without it (a clone, an older
  // branch) keeps upstream's guess, upstream included, from that project only.
  it.effect(
    "decides per project: a project without the file keeps upstream, the other does not",
    () =>
      Effect.gen(function* () {
        const writes: string[] = [];
        const named = forkProject(yield* workspace('{ "repositories": ["me/web"] }'), "named");
        const plain = forkProject(yield* workspace(null), "plain");
        const issues = yield* service([named, plain], writes);
        const ofNamed = yield* issues.list({ state: "open", projectId: named.id });
        expect(ofNamed.entries.map((entry) => entry.scope)).toEqual(["me/web"]);
        const all = yield* issues.list({ state: "open" });
        expect(
          all.entries.filter((entry) => entry.scope === "acme/web").map((entry) => entry.projectId),
        ).toEqual([plain.id]);
        const refused = yield* Effect.flip(issues.comment(comment("acme/web", named.id)));
        expect(refused).toMatchObject({ _tag: "IssueOperationError", reason: "read-only" });
        yield* issues.comment(comment("acme/web", plain.id));
        yield* issues.comment(comment("me/web", named.id));
        expect(writes).toEqual(["acme/web", "me/web"]);
      }),
  );
});
