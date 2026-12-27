/**
 * Fork: a remote `delegate_task` goes under the parent's settled latest run while a live background subagent of the
 * caller's provider instance still acts (a slot filler start needs none), and is refused `parent_not_active`
 * otherwise, also for a record refused after the launch once that run no longer qualifies.
 */
import { assert, it } from "@effect/vitest";
import {
  type CommandId,
  type EnvironmentId,
  NodeId,
  ProjectId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type OrchestratorMcpDelegateTaskInput } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Context from "effect/Context";
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as HttpClient from "effect/http/HttpClient";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import {
  OrchestratorDispatchError,
  OrchestratorProjectionError,
} from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as RemoteDelegation from "../peer/RemoteDelegation.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as FillerParentRun from "./fillerParentRun.ts";
import * as ForkRemoteParentRun from "./remoteParentRun.ts";

const box = "environment-box" as EnvironmentId;
const parentThreadId = ThreadId.make("thread:parent");
const childThreadId = ThreadId.make("thread:box-child");
const taskId = NodeId.make("node:task");
const instanceId = ProviderInstanceId.make("claudeAgent");
const otherInstance = ProviderInstanceId.make("claudeAgent-second");
const modelSelection = { instanceId, model: "claude-opus-5-5" };
const repository = "github.com/acme/app";
const settledRunId = RunId.make("run:parent:2");
const olderRunId = RunId.make("run:parent:1");

const scopeOf = (providerInstanceId: ProviderInstanceId) =>
  ({
    environmentId: "environment-here" as EnvironmentId,
    requestNamespace: "slot_filler:thread:parent",
    thread: {
      threadId: parentThreadId,
      providerSessionId: "slot_filler:thread:parent",
      providerInstanceId,
    },
    client: undefined,
    capabilities: new Set(["orchestration"]),
    issuedAt: 1,
  }) satisfies McpInvocationContext.McpThreadInvocationScope;

const input = {
  task: "Review the change on the box.",
  target: { environmentId: box, providerInstanceId: instanceId, model: "claude-opus-5-5" },
  mode: "async",
  clientRequestId: "w-review-box:1",
} as OrchestratorMcpDelegateTaskInput as Parameters<
  RemoteDelegation.RemoteDelegation["Service"]["delegate"]
>[1];

interface Parent {
  /** The latest run's status; an older run is always completed. */
  readonly latestStatus: "running" | "completed" | "interrupted";
  /** The provider instance the parent thread and its runs belong to. */
  readonly owner?: ProviderInstanceId;
  /** The instance its runs ran on, when the thread has moved to `owner` since. */
  readonly runsOwner?: ProviderInstanceId;
  /** A native background subagent of this instance is still running. */
  readonly backgroundOf?: ProviderInstanceId;
  readonly archived?: boolean;
  readonly deleted?: boolean;
  /** The shell read fails. */
  readonly shellFails?: boolean;
  /** The record here is refused after the launch, as when the parent moved on meanwhile. */
  readonly recordRefused?: boolean;
  /** The background subagent ends while the task launches there. */
  readonly backgroundEndsAtLaunch?: boolean;
  readonly neverRan?: boolean;
  /** Each of its runs carries a stop request, as one the parent was stopped after does. */
  readonly stopRequested?: boolean;
}

const run = (id: RunId, ordinal: number, status: string, owner: ProviderInstanceId) => ({
  id,
  status,
  ordinal,
  rootNodeId: NodeId.make(`node:${id}`),
  providerInstanceId: owner,
});

/** The delegation service with the box, the records here and the follower faked. */
const makeHarness = (parent: Parent) =>
  Effect.gen(function* () {
    const owner = parent.owner ?? instanceId;
    const launches: Array<string> = [];
    const records: Array<RunId> = [];
    const stops: Array<ThreadId> = [];
    const runs = parent.neverRan
      ? []
      : [
          run(olderRunId, 1, "completed", parent.runsOwner ?? owner),
          run(settledRunId, 2, parent.latestStatus, parent.runsOwner ?? owner),
        ];
    const shell = {
      id: parentThreadId,
      archivedAt: parent.archived ? "2026-11-29T00:00:00.000Z" : null,
      deletedAt: parent.deleted ? "2026-11-29T00:00:00.000Z" : null,
      activeRunId: parent.latestStatus === "running" ? settledRunId : null,
      latestRunId: parent.neverRan ? null : settledRunId,
      providerInstanceId: owner,
      pendingBackgroundTasks:
        parent.backgroundOf === undefined
          ? []
          : [{ taskId: "native-agent", kind: "subagent", providerInstanceId: parent.backgroundOf }],
    };
    let backgroundEnded = false;

    const forwarding = Layer.mock(PeerForwarding.PeerForwarding)({
      call: ((_scope: unknown, tool: { readonly name: string }, _env: unknown, params: never) => {
        if (tool.name === "t3_project_list") {
          return Effect.succeed({
            projects: [
              {
                id: ProjectId.make("project:box"),
                title: "app",
                repositoryIdentity: { canonicalKey: repository },
              },
            ],
            nextCursor: null,
          });
        }
        if (tool.name === "t3_thread_launch") {
          return Effect.sync(() => {
            launches.push((params as { readonly clientRequestId: string }).clientRequestId);
            backgroundEnded = parent.backgroundEndsAtLaunch === true;
          }).pipe(Effect.as({ threadId: childThreadId, runId: null, modelSelection }));
        }
        return Effect.die(`unexpected call ${tool.name}`);
      }) as never,
      interruptThread: ((_scope: unknown, _env: unknown, request: { threadId: ThreadId }) =>
        Effect.sync(() => stops.push(request.threadId)).pipe(Effect.as({}))) as never,
    });

    const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadEventSequence: () => Effect.succeed(0) as never,
      getThreadShell: (() =>
        parent.shellFails
          ? Effect.fail(new OrchestratorProjectionError({ threadId: parentThreadId }))
          : Effect.succeed(
              backgroundEnded ? { ...shell, pendingBackgroundTasks: [] } : shell,
            )) as never,
      getThreadRecords: ((
        threadId: ThreadId,
        _parts: unknown,
        only?: { readonly subagentIds?: ReadonlyArray<NodeId> },
      ) =>
        // A follower's read of its task: it waits for good.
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
                lineage: {
                  parentThreadId: null,
                  relationshipToParent: null,
                  rootThreadId: threadId,
                },
              },
              runs,
              turnItems: parent.stopRequested
                ? runs.map(({ id }) => ({
                    type: "run_interrupt_request",
                    status: "completed",
                    runId: id,
                  }))
                : [],
              subagents:
                records.length === 0
                  ? []
                  : [{ id: taskId, remoteChild: { threadId: childThreadId } }],
            })) as never,
      dispatch: ((command: {
        readonly type: string;
        readonly commandId: CommandId;
        readonly parentRunId?: RunId;
      }) =>
        command.type === "delegated_task.remote.request" && parent.recordRefused
          ? Effect.fail(
              new OrchestratorDispatchError({
                commandId: command.commandId,
                commandType: command.type,
                cause: `Parent run ${command.parentRunId} is not active.`,
              }),
            )
          : Effect.sync(() => {
              if (command.type === "delegated_task.remote.request")
                records.push(command.parentRunId!);
              return {
                storedEvents: [{ event: { type: "subagent.updated", payload: { id: taskId } } }],
              };
            })) as never,
    });

    const remote = yield* Layer.build(
      RemoteDelegation.layer.pipe(
        Layer.provide(
          Layer.mergeAll(
            forwarding,
            threads,
            Layer.mock(PeerLinks.PeerLinks)({ get: () => Effect.succeedNone }),
            Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
            Layer.mock(ProjectionStore.ProjectionStoreV2)({}),
            Layer.mock(ProjectService.ProjectService)({
              getById: () => Effect.succeedSome({ workspaceRoot: "/srv/app" } as never),
            }),
            Layer.mock(RepositoryIdentityResolver.RepositoryIdentityResolver)({
              resolve: () => Effect.succeed({ canonicalKey: repository } as never),
            }),
            Layer.mock(ServerEnvironment.ServerEnvironment)({
              getEnvironmentId: Effect.succeed("environment-here" as EnvironmentId),
            }),
            Layer.succeed(SecureRandom.SecureRandom, {
              uuidV4: Effect.succeed("00000000-0000-4000-8000-000000000000"),
            } as never),
            Layer.succeed(
              HttpClient.HttpClient,
              HttpClient.make(() => Effect.die("no features ask expected")),
            ),
          ),
        ),
      ),
    ).pipe(Effect.map(Context.get(RemoteDelegation.RemoteDelegation)));

    return {
      delegate: (caller: ProviderInstanceId = instanceId) =>
        remote.delegate(scopeOf(caller), input),
      launches,
      records,
      stops,
      runs,
    };
  });

it.effect(
  "a remote start between the parent's turns goes under its settled run while its background subagent runs",
  () =>
    Effect.scoped(
      Effect.gen(function* () {
        const harness = yield* makeHarness({ latestStatus: "completed", backgroundOf: instanceId });
        const result = yield* harness.delegate();
        assert.deepStrictEqual(result, { taskId });
        assert.deepStrictEqual(harness.launches, [`delegate:${parentThreadId}:w-review-box:1`]);
        // The newest run, never an older one.
        assert.deepStrictEqual(harness.records, [settledRunId]);
      }),
    ),
);

it.effect.each([
  ["its last ended run", { latestStatus: "completed" }, settledRunId],
  [
    "its last ended run on another account",
    { latestStatus: "completed", runsOwner: otherInstance },
    settledRunId,
  ],
  [
    "the ended run before one that was stopped, whose children cannot report",
    { latestStatus: "interrupted" },
    olderRunId,
  ],
] as const)("a slot filler start under an idle parent goes under %s", ([, parent, expected]) =>
  Effect.scoped(
    Effect.gen(function* () {
      const harness = yield* makeHarness(parent);
      const result = yield* harness
        .delegate()
        .pipe(Effect.provideService(FillerParentRun.FillerStart, true));
      assert.deepStrictEqual(result, { taskId });
      assert.deepStrictEqual(harness.records, [expected]);
    }),
  ),
);

it.effect.each([
  ["never ran", { latestStatus: "completed", neverRan: true }],
  ["was stopped after its runs completed", { latestStatus: "completed", stopRequested: true }],
] as const)(
  "a slot filler start is refused parent_not_active under a parent that %s, and nothing launches",
  ([, parent]) =>
    Effect.scoped(
      Effect.gen(function* () {
        const harness = yield* makeHarness(parent);
        const exit = yield* harness
          .delegate()
          .pipe(Effect.provideService(FillerParentRun.FillerStart, true), Effect.exit);
        assert.isTrue(Exit.isFailure(exit));
        assert.include(JSON.stringify(exit), "parent_not_active");
        assert.deepStrictEqual(harness.launches, []);
        assert.deepStrictEqual(harness.records, []);
      }),
    ),
);

it.effect("a remote start during the parent's turn still goes under its active run", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const harness = yield* makeHarness({ latestStatus: "running", backgroundOf: instanceId });
      assert.deepStrictEqual(yield* harness.delegate(), { taskId });
      assert.deepStrictEqual(harness.records, [settledRunId]);
    }),
  ),
);

it.effect.each([
  ["nothing of its own still runs", { latestStatus: "completed" }, instanceId],
  [
    "only another instance's background subagent runs",
    { latestStatus: "completed", backgroundOf: otherInstance },
    instanceId,
  ],
  [
    "the caller is not the parent's provider instance",
    { latestStatus: "completed", backgroundOf: otherInstance, owner: otherInstance },
    instanceId,
  ],
  [
    "the caller's instance does not own a parent with a background subagent of its own",
    { latestStatus: "completed", backgroundOf: instanceId },
    otherInstance,
  ],
  [
    "the parent is archived",
    { latestStatus: "completed", backgroundOf: instanceId, archived: true },
    instanceId,
  ],
  [
    "the parent is deleted",
    { latestStatus: "completed", backgroundOf: instanceId, deleted: true },
    instanceId,
  ],
  [
    "the parent's shell cannot be read",
    { latestStatus: "completed", backgroundOf: instanceId, shellFails: true },
    instanceId,
  ],
] as const)(
  "a remote start is refused parent_not_active when %s, and nothing launches",
  ([, parent, caller]) =>
    Effect.scoped(
      Effect.gen(function* () {
        const harness = yield* makeHarness(parent as Parent);
        const exit = yield* Effect.exit(harness.delegate(caller));
        assert.isTrue(Exit.isFailure(exit));
        assert.include(JSON.stringify(exit), "parent_not_active");
        assert.deepStrictEqual(harness.launches, []);
        assert.deepStrictEqual(harness.records, []);
      }),
    ),
);

// Lens round 2: a refusal after the launch (the task is stopped there) under a settled run that no
// longer qualifies (its subagent ended meanwhile) is parent_not_active, so the caller retries once
// woken. Any other failure stays orchestration_error: under a still-active run, and under a settled
// run that still qualifies, where the refusal has nothing to do with the run.
it.effect.each([
  ["no longer qualifying", "parent_not_active", "completed", true],
  ["still active", "orchestration_error", "running", false],
  ["settled but still qualifying", "orchestration_error", "completed", false],
] as const)(
  "a record refused after the launch under a run %s is stopped there and fails %s",
  ([, code, latestStatus, backgroundEndsAtLaunch]) =>
    Effect.scoped(
      Effect.gen(function* () {
        const harness = yield* makeHarness({
          latestStatus,
          backgroundOf: instanceId,
          recordRefused: true,
          backgroundEndsAtLaunch,
        });
        const exit = yield* Effect.exit(harness.delegate());
        assert.isTrue(Exit.isFailure(exit));
        assert.include(JSON.stringify(exit), `"code":"${code}"`);
        assert.deepStrictEqual(harness.launches, [`delegate:${parentThreadId}:w-review-box:1`]);
        assert.deepStrictEqual(harness.records, []);
        assert.deepStrictEqual(harness.stops, [childThreadId]);
      }),
    ),
);

it.effect("settledRun skips the shell read while a run is active", () =>
  Effect.scoped(
    Effect.gen(function* () {
      const harness = yield* makeHarness({ latestStatus: "running", backgroundOf: instanceId });
      const found = yield* ForkRemoteParentRun.settledRun(
        {
          getThreadShell: () => assert.fail("An active run does not need a shell read"),
          getThreadRecords: () => assert.fail("An active run does not need a stop read"),
        },
        scopeOf(instanceId),
        harness.runs as never,
      );
      assert.deepStrictEqual(found, []);
    }),
  ),
);
