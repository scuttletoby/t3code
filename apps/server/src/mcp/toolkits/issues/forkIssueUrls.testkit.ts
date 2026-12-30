import { expect } from "@effect/vitest";
import { ProjectId } from "@t3tools/contracts/baseSchemas";
import { IssueTrackerKind, type IssueDetail } from "@t3tools/contracts/issue";
import { type OrchestrationProjectShell } from "@t3tools/contracts/orchestrationProject";
import type { IssueTrackerApi } from "@t3tools/source-control-core/server/IssueTracker";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";

import * as IssueTrackerRegistry from "../../../issue/IssueTrackerRegistry.ts";
import * as IssueTrackerBindings from "../../../persistence/IssueTrackerBindings.ts";
import type { MakeIssueHarness } from "./handlers.test.ts";

// The handler harness supplies the real issue service, SQLite bindings and thread store.
function githubProjects(caller: OrchestrationProjectShell, detail: IssueDetail, writes: string[]) {
  const remote = {
    ...caller,
    id: ProjectId.make("api"),
    workspaceRoot: "/workspace/api",
    repositoryIdentity: {
      ...caller.repositoryIdentity!,
      canonicalKey: "github.com/acme/api",
      locator: {
        source: "git-remote",
        remoteName: "origin",
        remoteUrl: "https://github.com/acme/api.git",
      },
      displayName: "acme/api",
      owner: "acme",
      name: "api",
    },
  } satisfies OrchestrationProjectShell;
  const notes = {
    ...caller,
    id: ProjectId.make("notes"),
    workspaceRoot: "/workspace/notes",
    repositoryIdentity: null,
  };
  const duplicate = {
    ...notes,
    id: ProjectId.make("duplicate"),
    workspaceRoot: "/workspace/duplicate",
  };
  // Settings listed first must never shadow the checkout.
  const projects = [caller, notes, duplicate, remote];
  const github: IssueTrackerApi = {
    kind: IssueTrackerKind.make("github"),
    capabilities: detail.capabilities,
    repositoryName: Effect.succeed,
    comment: ({ scope }) => Effect.sync(() => void writes.push("comment " + scope)),
    setState: ({ scope }) => Effect.sync(() => void writes.push("state " + scope)),
    getIssueLink: ({ scope, key }) =>
      Effect.succeed({ ...detail, url: `https://github.com/${scope}/issues/${key}` }),
    getViewer: () => Effect.die("unused"),
    getIssue: () => Effect.die("unused"),
    listIssues: () => Effect.die("unused"),
    getComments: () => Effect.die("unused"),
  };
  return {
    remote,
    queries: {
      listShells: () => Effect.succeed(projects),
      getShell: (id: ProjectId) =>
        Effect.succeed(Option.fromNullishOr(projects.find((project) => project.id === id))),
    },
    registry: Layer.succeed(
      IssueTrackerRegistry.IssueTrackerRegistry,
      IssueTrackerRegistry.fromTrackers([github]),
    ),
    seed: Effect.gen(function* () {
      const bindings = yield* IssueTrackerBindings.IssueTrackerBindingsRepository;
      for (const [projectId, scope] of [
        [notes.id, "acme/notes"],
        [duplicate.id, "acme/api"],
      ] as const) {
        yield* bindings.set({
          projectId,
          binding: { tracker: github.kind, scope },
          updatedAt: caller.updatedAt,
        });
      }
    }),
  };
}

export type GitHubProjects = ReturnType<typeof githubProjects>;

export const testGitHubUrls =
  (makeHarness: MakeIssueHarness, caller: OrchestrationProjectShell, detail: IssueDetail) => () =>
    Effect.gen(function* () {
      const writes: string[] = [];
      const github = githubProjects(caller, detail, writes);
      const { call, links } = yield* makeHarness({ github, issueOverrides: null });
      const url = "https://github.com/acme/api/issues/7";
      const expected = { projectId: github.remote.id, scope: "acme/api" };
      expect(yield* call("comment_on_issue", { url, body: "Done" })).toMatchObject(expected);
      expect(yield* call("set_issue_state", { url, state: "closed" })).toMatchObject(expected);
      expect(yield* call("link_issue", { url })).toMatchObject(expected);

      const other = { url: "https://github.com/acme/notes/issues/7" };
      yield* Effect.flip(call("comment_on_issue", { ...other, body: "Done" }));
      yield* Effect.flip(call("set_issue_state", { ...other, state: "closed" }));
      yield* Effect.flip(call("link_issue", other));
      expect(writes).toEqual(["comment acme/api", "state acme/api"]);
      expect(yield* Ref.get(links)).toMatchObject([{ ref: expected }]);
    });
