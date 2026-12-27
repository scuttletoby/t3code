// oxlint-disable effecttsgo/node-builtin-import -- reads the launch handler's source to pin its seat.
/**
 * Fork (placement P7): upstream's remote `delegate_task` with the spread `delegateChecks.ts`
 * adds (placedWorktree.ts). The launch there carries the pinned worktree; with no pin it is upstream's
 * (a worktree from that project's default branch). The linked machine is faked; the Git side is placedWorktree.test.ts.
 */
import * as NodeFS from "node:fs";

import { assert, it } from "@effect/vitest";
import {
  type EnvironmentId,
  NodeId,
  ProjectId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type OrchestratorMcpDelegateTaskInput } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import * as Context from "effect/Context";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as HttpClient from "effect/http/HttpClient";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as RemoteDelegation from "../peer/RemoteDelegation.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import * as PlacedWorktree from "./placedWorktree.ts";

const box = "environment-box" as EnvironmentId;
const parentThreadId = ThreadId.make("thread:parent");
const taskId = NodeId.make("node:task");
const instanceId = ProviderInstanceId.make("claude");
const modelSelection = { instanceId, model: "claude-opus" };
const PINNED = "0123456789abcdef0123456789abcdef01234567";

const scope: McpInvocationContext.McpThreadInvocationScope = {
  environmentId: "environment-here" as EnvironmentId,
  requestNamespace: "provider-session:parent",
  thread: {
    threadId: parentThreadId,
    providerSessionId: "provider-session:parent",
    providerInstanceId: instanceId,
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 1,
};

type DelegateInput = Parameters<RemoteDelegation.RemoteDelegation["Service"]["delegate"]>[1];

const input = {
  task: "Build it on the box.",
  target: {
    environmentId: box,
    providerInstanceId: instanceId,
    model: "claude-opus",
    projectId: ProjectId.make("project:box"),
  },
  isolation: "worktree",
  mode: "async",
  clientRequestId: "build-on-box",
} as OrchestratorMcpDelegateTaskInput as DelegateInput;

/** Upstream's remote delegation with the box faked; `launched` is what each launch there got. */
const makeRemote = Effect.gen(function* () {
  const launched: Array<Record<string, unknown>> = [];
  const forwarding = Layer.mock(PeerForwarding.PeerForwarding)({
    call: ((_scope: unknown, tool: { readonly name: string }, _env: unknown, params: never) =>
      tool.name === "t3_thread_launch"
        ? Effect.sync(() => {
            launched.push(params);
            return { threadId: ThreadId.make("thread:box-child"), runId: null, modelSelection };
          })
        : Effect.die(`unexpected call ${tool.name}`)) as never,
  });
  const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
    getThreadEventSequence: () => Effect.succeed(0) as never,
    getThreadRecords: ((
      threadId: ThreadId,
      _parts: unknown,
      only?: { readonly subagentIds?: ReadonlyArray<NodeId> },
    ) =>
      only?.subagentIds !== undefined
        ? Effect.never
        : Effect.succeed({
            thread: {
              id: threadId,
              title: "Parent",
              projectId: ProjectId.make("project:here"),
              modelSelection,
              runtimeMode: "full-access",
              interactionMode: "default",
              lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: threadId },
            },
            runs: [
              {
                id: RunId.make("run:parent"),
                status: "running",
                ordinal: 1,
                rootNodeId: NodeId.make("node:parent-root"),
                providerInstanceId: instanceId,
              },
            ],
            subagents: [{ id: taskId, remoteChild: { threadId: "thread:box-child" } }],
          })) as never,
    hasReceipt: () => Effect.succeed(false),
    dispatch: () =>
      Effect.succeed({
        storedEvents: [{ event: { type: "subagent.updated", payload: { id: taskId } } }],
      } as never),
  });
  const remote = yield* Layer.build(
    RemoteDelegation.layer.pipe(
      Layer.provide(
        Layer.mergeAll(
          forwarding,
          threads,
          Layer.mock(PeerLinks.PeerLinks)({ get: () => Effect.succeedNone }),
          Layer.mock(ProjectionStore.ProjectionStoreV2)({}),
          Layer.mock(ProjectService.ProjectService)({}),
          Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
          Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({}),
          Layer.mock(ServerEnvironment.ServerEnvironment)({
            getEnvironmentId: Effect.succeed("environment-here" as EnvironmentId),
          }),
          Layer.mock(ServerSettingsService.ServerSettingsService)({
            getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
          }),
          Layer.succeed(SecureRandom.SecureRandom, {
            uuidV4: Effect.succeed("00000000-0000-4000-8000-000000000000"),
          } as never),
          Layer.succeed(
            HttpClient.HttpClient,
            HttpClient.make(() => Effect.die("no ask of the box")),
          ),
        ),
      ),
    ),
  ).pipe(Effect.map(Context.get(RemoteDelegation.RemoteDelegation)));
  return { remote, launched };
});

/** The pinned spread for `PINNED`, as `makeRemoteWorktree` makes it for a pushed parent. */
const pinnedSpread = PlacedWorktree.makeRemoteWorktree().pipe(
  Effect.flatMap((pin) =>
    pin(
      { threadId: parentThreadId, requestNamespace: scope.requestNamespace },
      {
        isolation: "worktree",
      },
    ),
  ),
  Effect.provide(
    Layer.mergeAll(
      Layer.mock(ServerSettingsService.ServerSettingsService)({
        getSettings: Effect.succeed({
          ...DEFAULT_SERVER_SETTINGS,
          placement: { ...DEFAULT_SERVER_SETTINGS.placement, mode: "advise" },
        }),
      }),
      Layer.mock(ThreadManagement.ThreadManagementService)({
        getThreadShell: () =>
          Effect.succeed({ worktreePath: "/parent", projectId: "project:here" }) as never,
      }),
      Layer.mock(ProjectService.ProjectService)({}),
      Layer.mock(GitVcsDriver.GitVcsDriver)({
        resolveCommit: () => Effect.succeed({ commitSha: PINNED }) as never,
        readCurrentBranch: () => Effect.succeed("main"),
        resolveWorktreeBaseRemote: () =>
          Effect.succeed({ remoteName: "origin", branchName: "main" }) as never,
        resolvePrimaryRemoteName: () => Effect.succeed("origin"),
        fetchWorktreeBaseCommit: () =>
          Effect.succeed({ commitSha: PINNED, remoteRefName: "origin/main" }),
      }),
    ),
  ),
);

it.effect("the launch there gets a worktree at the pinned commit, not from its origin", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const { remote, launched } = yield* makeRemote;
      yield* remote.delegate(scope, { ...input, ...(yield* pinnedSpread) });
      assert.strictEqual(launched.length, 1);
      assert.deepStrictEqual(launched[0]?.workspaceStrategy, {
        type: "worktree",
        baseRef: PINNED,
        startFromOrigin: false,
      });
      assert.deepStrictEqual(
        Option.fromNullishOr(launched[0]?.delegatedFrom).pipe(
          Option.map((from) => (from as { readonly threadId: string }).threadId),
        ),
        Option.some(parentThreadId),
      );
    }),
  ),
);

it.effect(
  "with no pin, a worktree child there is upstream's: from that project's default branch",
  () =>
    Effect.scoped(
      Effect.gen(function* () {
        const { remote, launched } = yield* makeRemote;
        yield* remote.delegate(scope, input);
        assert.deepStrictEqual(launched[0]?.workspaceStrategy, {
          type: "worktree",
          startFromOrigin: true,
        });
        // A shared child there runs in that project's checkout, as upstream's.
        yield* remote.delegate(scope, { ...input, isolation: "shared", clientRequestId: "shared" });
        assert.deepStrictEqual(launched[1]?.workspaceStrategy, { type: "root" });
      }),
    ),
);

it("the receiving launch fetches a pinned commit before upstream's base check, once", () => {
  const source = NodeFS.readFileSync(
    new URL("../mcp/toolkits/project/handlers.ts", import.meta.url),
    "utf8",
  );
  const seat = source.indexOf("PlacedWorktree.fetchPinnedBase(");
  assert.isAbove(seat, -1, "the seat is in t3_thread_launch");
  assert.strictEqual(source.split("PlacedWorktree.fetchPinnedBase(").length, 2, "called once");
  assert.isBelow(seat, source.indexOf("launches.checkWorktreeBase("), "before the base check");
});
