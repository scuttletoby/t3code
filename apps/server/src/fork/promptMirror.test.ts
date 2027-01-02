/**
 * Fork: `GET /api/fork/prompt-mirror` (fork/promptMirror.ts), mounted in a real
 * router with a fake auth: what a parent's open tasks wait on, here and on a linked machine, as
 * read-only cards. Never a secret value; unreadable tasks stay out of chat.
 */
import { describe, expect, it } from "@effect/vitest";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import {
  type EnvironmentId,
  NodeId,
  PROMPT_MIRROR_PATH,
  PromptMirror as PromptMirrorShape,
  ProviderInstanceId,
  RunId,
  RuntimeRequestId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";
import * as TestClock from "effect/testing/TestClock";
import { HttpClient, HttpClientRequest, HttpRouter, type HttpServerRequest } from "effect/http";

import {
  makePersistenceLayers,
  makeThread,
  threadCreatedEvent,
} from "../../testkit/PersistenceFixtures.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PromptIndex from "./promptIndex.ts";
import * as PromptMirror from "./promptMirror.ts";
import type * as RemoteTaskPrompts from "./remoteTaskPrompts.ts";
import type { AccountWait } from "./spentAccountHold.ts";

const parentThread = ThreadId.make("thread:mirror-parent");
const localTask = NodeId.make("node:mirror-local");
const remoteTask = NodeId.make("node:mirror-remote");
const doneTask = NodeId.make("node:mirror-done");
const childThread = ThreadId.make("thread:mirror-child");
const childRun = RunId.make("run:mirror-child");
const childNode = NodeId.make("node:mirror-child-node");
const box = "environment:mirror-box" as EnvironmentId;
const HERE = "environment:mirror-here" as EnvironmentId;
const boxThread = ThreadId.make("thread:mirror-box-child");

const task = (id: NodeId, fields: Record<string, unknown>) => ({
  id,
  threadId: parentThread,
  origin: "app_owned",
  childThreadId: null,
  providerInstanceId: ProviderInstanceId.make("codex"),
  prompt: `Prompt of ${id}`,
  title: null,
  status: "running",
  result: null,
  ...fields,
});

const SUBAGENTS = [
  task(localTask, { childThreadId: childThread, title: "Build here" }),
  task(remoteTask, {
    remoteChild: { environmentId: box, threadId: boxThread, label: "build box" },
  }),
  // Settled: nothing it asked is waited on any more.
  task(doneTask, { childThreadId: ThreadId.make("thread:mirror-done"), status: "completed" }),
];

const CHILD = {
  thread: { id: childThread, archivedAt: null, deletedAt: null },
  runs: [{ id: childRun, status: "running", delegatedTaskId: localTask }],
  nodes: [{ id: childNode, runId: childRun }],
  runtimeRequests: [
    {
      id: RuntimeRequestId.make("request:mirror-question"),
      nodeId: childNode,
      kind: "user_input",
      status: "pending",
      responseCapability: { type: "live" },
      createdAt: DateTime.makeUnsafe(1_000),
    },
    {
      id: RuntimeRequestId.make("request:mirror-approval"),
      nodeId: childNode,
      kind: "command",
      status: "pending",
      responseCapability: { type: "live" },
      createdAt: DateTime.makeUnsafe(1_000),
    },
  ],
  turnItems: [
    {
      id: TurnItemId.make("item:mirror-secret"),
      type: "secret_request",
      runId: childRun,
      secretStatus: "pending",
      label: "Deploy\ntoken",
      reason: "to ship",
    },
    {
      id: TurnItemId.make("item:mirror-pairing"),
      type: "link_request",
      runId: childRun,
      linkStatus: "pending",
      label: "spare laptop",
      reason: "",
    },
  ],
  contextTransfers: [],
};

/** A browser session that may read orchestration, one that may not, or none. */
const layerFakeAuth = Layer.succeed(EnvironmentAuth.EnvironmentAuth, {
  authenticateHttpRequest: (incoming: HttpServerRequest.HttpServerRequest) => {
    const authorization = incoming.headers.authorization;
    if (authorization === "Bearer reader")
      return Effect.succeed({ scopes: ["orchestration:read"] } as never);
    if (authorization === "Bearer no-scope") return Effect.succeed({ scopes: [] } as never);
    return Effect.fail(new EnvironmentAuth.ServerAuthMissingCredentialError({}));
  },
} as unknown as EnvironmentAuth.EnvironmentAuth["Service"]);

interface World {
  /** The prompt index's entries (promptIndex.ts); `null`: no index (a part tested alone). */
  index: ReadonlyArray<PromptIndex.IndexEntry> | null;
  parent: "there" | "missing" | "deleted";
  parentStatus?: "cancelled" | "interrupted";
  childFails: boolean;
  there: RemoteTaskPrompts.PromptsRead;
  asks: number;
  /** What automatic messages to the parent wait for (spentAccountHold.ts). */
  wait?: AccountWait;
}

const layerThreads = (world: World) =>
  Layer.mock(ThreadManagement.ThreadManagementService)({
    getThreadShell: () =>
      Effect.succeed(
        world.parent === "missing"
          ? null
          : ({
              status: world.parentStatus,
              deletedAt: world.parent === "deleted" ? "2026-01-01T00:00:00.000Z" : null,
              archivedAt: null,
            } as never),
      ),
    getThreadRecords: ((threadId: ThreadId) =>
      threadId === parentThread
        ? Effect.succeed({ thread: { id: parentThread }, subagents: SUBAGENTS } as never)
        : world.childFails
          ? Effect.die("the database is busy")
          : Effect.succeed(CHILD as never)) as never,
  });

const serve = (world: World, threadsLayer = layerThreads(world)) =>
  Effect.gen(function* () {
    const read: RemoteTaskPrompts.ReadRemotePrompts = () =>
      Effect.sync(() => {
        world.asks += 1;
        return world.there;
      });
    const route = Layer.unwrap(
      Effect.gen(function* () {
        const auth = yield* EnvironmentAuth.EnvironmentAuth;
        const threads = yield* ThreadManagement.ThreadManagementService;
        return HttpRouter.add(
          "GET",
          PROMPT_MIRROR_PATH,
          PromptMirror.handlePromptMirror(
            auth,
            threads,
            PromptMirror.cachedReader(read),
            world.index === null
              ? null
              : { here: HERE, read: Effect.sync(() => world.index ?? []) },
            () => Effect.sync(() => world.wait ?? null),
          ),
        );
      }),
    );
    const services = yield* Layer.build(
      HttpRouter.serve(route, { disableListenLog: true, disableLogger: true }).pipe(
        Layer.provideMerge(layerFakeAuth),
        Layer.provideMerge(threadsLayer),
        Layer.provideMerge(NodeHttpServer.layerTest),
      ),
    );
    const client = Context.get(services, HttpClient.HttpClient);
    return (token: string | null, query = `?threadId=${parentThread}`) =>
      client.execute(
        HttpClientRequest.get(`${PROMPT_MIRROR_PATH}${query}`, {
          headers: token === null ? {} : { authorization: `Bearer ${token}` },
        }),
      );
  });

const makeWorld = (): World => ({
  index: null,
  parent: "there",
  childFails: false,
  there: {
    type: "known",
    prompts: {
      found: true,
      questions: [],
      approval: {
        requestId: RuntimeRequestId.make("request:box-approval"),
        kind: "file-change",
        runId: RunId.make("run:box"),
      },
      secrets: [
        { itemId: TurnItemId.make("item:box-secret"), label: "Box key", reason: "to log in" },
      ],
      pairings: [],
    },
  },
  asks: 0,
});

const decodeMirror = Schema.decodeUnknownSync(PromptMirrorShape);

describe("the prompt mirror route", () => {
  it.effect("names the account automatic messages to the thread wait for, and until when", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const get = yield* serve(world);
        const waitOf = get("reader").pipe(
          Effect.flatMap((response) => response.json),
          Effect.map((body) => decodeMirror(body).accountWait),
        );
        expect(yield* waitOf).toBeUndefined();
        const resetsAt = "2026-12-30T13:00:00.000Z";
        const wait = {
          type: "account",
          instanceId: ProviderInstanceId.make("codex"),
          name: "Codex 2",
        } as const;
        world.wait = { ...wait, spent: { label: "5-hour limit", resetsAt } };
        expect(yield* waitOf).toEqual({ name: "Codex 2", resetsAt });
        world.wait = { ...wait, spent: null };
        expect(yield* waitOf).toEqual({ name: "Codex 2", resetsAt: null });
      }),
    ),
  );

  it.effect("a reader sees each open prompt here and there as a card, no secret value", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const get = yield* serve(world);
        const response = yield* get("reader");
        expect(response.status).toBe(200);
        expect(response.headers["cache-control"]).toBe("no-store");
        const mirror = decodeMirror(yield* response.json);
        const here = {
          taskId: localTask,
          task: "Build here",
          machine: null,
          childThreadId: childThread,
        };
        const there = {
          taskId: remoteTask,
          task: `Prompt of ${remoteTask}`,
          machine: { environmentId: box, label: "build box" },
          childThreadId: boxThread,
        };
        const card = (base: object, kind: string, promptId: string, label: string | null) => ({
          ...base,
          promptId,
          kind,
          label,
          status: "open",
          reason: null,
        });
        expect(mirror).toEqual({
          threadId: parentThread,
          entries: [
            card(here, "question", "request:mirror-question", null),
            card(here, "approval", "request:mirror-approval", "command"),
            // One plain line.
            card(here, "secret", "item:mirror-secret", "Deploy token"),
            card(here, "pairing", "item:mirror-pairing", "spare laptop"),
            card(there, "approval", "request:box-approval", "file-change"),
            card(there, "secret", "item:box-secret", "Box key"),
          ],
        });
        // A reason the child wrote is not a status: the card has the label only.
        expect(JSON.stringify(mirror)).not.toContain("to ship");
      }),
    ),
  );

  it.effect("keeps open prompts through damaged history but fails a damaged candidate", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const store = yield* ProjectionStore.ProjectionStoreV2;
        const sql = yield* SqlClient.SqlClient;
        yield* store.apply(
          threadCreatedEvent("event:parent", makeThread(parentThread, yield* DateTime.now)),
        );
        const get = yield* serve(
          makeWorld(),
          Layer.mock(ThreadManagement.ThreadManagementService)({
            getThreadShell: (id) => store.getThreadShell(id).pipe(Effect.orDie),
            getThreadRecords: (id, fields, filter) =>
              store.getThreadRecords(id, fields, filter).pipe(Effect.orDie),
          }),
        );
        const read = () =>
          get("reader").pipe(
            Effect.flatMap((response) => response.json),
            Effect.map(decodeMirror),
          );
        expect((yield* read()).entries).toEqual([]);

        const insert = (name: string, status: string, fields: Record<string, unknown> | null) => {
          const id = NodeId.make(`node:${name}`);
          const payload =
            fields === null
              ? {}
              : task(id, {
                  status,
                  runId: null,
                  parentNodeId: childNode,
                  createdBy: "agent",
                  driver: "codex",
                  providerThreadId: null,
                  nativeTaskRef: null,
                  model: null,
                  startedAt: null,
                  completedAt: null,
                  updatedAt: "2026-01-01T00:00:00.000Z",
                  remoteChild: { environmentId: box, threadId: boxThread, label: "box" },
                  ...fields,
                });
          return sql`
            INSERT INTO orchestration_v2_projection_subagents
              (subagent_id, thread_id, parent_node_id, provider, origin, status, updated_at, payload_json)
            VALUES (${id}, ${parentThread}, ${childNode}, 'codex', 'app_owned', ${status},
                    '2026-01-01T00:00:00.000Z', ${JSON.stringify(payload)})
          `;
        };
        for (const status of ["idle", "pending", "running", "waiting"])
          yield* insert(status, status, {});
        yield* insert("native", "running", { origin: "provider_native" });
        yield* insert("answered", "waiting", { result: "done" });
        yield* insert("disposed", "pending", {
          completionDelivery: { state: "disposed", observedByRunId: null },
        });
        yield* insert("ended", "cancelled", null);
        yield* insert("old", "obsolete", null);
        const cards = (yield* read()).entries;
        expect(cards.map((entry) => entry.taskId)).toEqual([
          "node:idle",
          "node:idle",
          "node:pending",
          "node:pending",
          "node:running",
          "node:running",
          "node:waiting",
          "node:waiting",
        ]);
        yield* insert("unreadable", "waiting", null);
        expect((yield* get("reader")).status).toBe(503);
      }).pipe(Effect.provide(makePersistenceLayers().layerStores)),
    ),
  );

  it.effect("the index's cards for this thread follow its task cards, each prompt once", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const launched = ThreadId.make("thread:mirror-launched");
        const reads = (threadId: ThreadId) =>
          ({
            type: "thread",
            environmentId: HERE,
            threadId,
            via: "chain",
            broken: null,
          }) as const;
        const indexCard = (
          childThreadId: ThreadId,
          promptId: string,
          machine: { environmentId: EnvironmentId; label: string } | null = null,
        ) => ({
          taskId: null,
          task: "Launched work",
          machine,
          childThreadId,
          promptId,
          kind: "question" as const,
          label: null,
          status: "open" as const,
          reason: null,
        });
        world.index = [
          // Shown: a launched thread whose reading thread is this one.
          { entry: indexCard(launched, "request:launched"), reading: reads(parentThread) },
          // Not shown: read in another thread.
          {
            entry: indexCard(ThreadId.make("thread:elsewhere"), "request:elsewhere"),
            reading: reads(ThreadId.make("thread:other-parent")),
          },
          // Not shown: this thread's own prompt, its own view shows it.
          { entry: indexCard(parentThread, "request:own"), reading: reads(parentThread) },
          // Not shown: a task's thread, here or there; its task cards cover it.
          {
            entry: indexCard(childThread, "request:mirror-question"),
            reading: reads(parentThread),
          },
          {
            entry: indexCard(boxThread, "request:box-approval", {
              environmentId: box,
              label: "box",
            }),
            reading: reads(parentThread),
          },
          // Not shown twice: one prompt read twice.
          { entry: indexCard(launched, "request:launched"), reading: reads(parentThread) },
          // Not shown: no thread reads it (the "Waiting on you" page lists it).
          {
            entry: indexCard(ThreadId.make("thread:orphan"), "request:orphan"),
            reading: { type: "waiting_list", broken: "missing" },
          },
        ];
        const get = yield* serve(world);
        const mirror = decodeMirror(yield* (yield* get("reader")).json);
        expect(mirror.entries.slice(0, 6).every((entry) => entry.taskId !== null)).toBe(true);
        expect(mirror.entries.slice(6)).toEqual([indexCard(launched, "request:launched")]);
      }),
    ),
  );

  it.effect("a running task can still ask its parent after Stop or a restart", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const get = yield* serve(world);
        for (const status of ["cancelled", "interrupted"] as const) {
          world.parentStatus = status;
          const response = yield* get("reader");
          expect(response.status).toBe(200);
          const mirror = decodeMirror(yield* response.json);
          expect(mirror.entries.map((entry) => entry.promptId)).toContain(
            "request:mirror-question",
          );
        }
      }),
    ),
  );

  it.effect("a linked machine is asked once while its answer is fresh, again after", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const get = yield* serve(world);
        yield* get("reader");
        yield* get("reader");
        expect(world.asks).toBe(1);
        yield* TestClock.adjust("6 seconds");
        yield* get("reader");
        expect(world.asks).toBe(2);
      }),
    ),
  );

  it.effect("unreadable tasks stay out of chat and are retried", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        world.childFails = true;
        world.there = { type: "unknown", reason: "unreachable" };
        const get = yield* serve(world);
        const mirror = decodeMirror(yield* (yield* get("reader")).json);
        expect(mirror.entries).toEqual([]);
        // An unknown answer is asked again on the next read.
        yield* get("reader");
        expect(world.asks).toBe(2);
      }),
    ),
  );

  it.effect("a thread gone there waits on nothing", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        world.there = {
          type: "known",
          prompts: { found: false, questions: [], approval: null, secrets: [], pairings: [] },
        };
        const get = yield* serve(world);
        const mirror = decodeMirror(yield* (yield* get("reader")).json);
        expect(mirror.entries.every((entry) => entry.taskId === localTask)).toBe(true);
      }),
    ),
  );

  it.effect("no session, a session that may not read, no thread id, or no such thread", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const world = makeWorld();
        const get = yield* serve(world);
        expect((yield* get(null)).status).toBe(401);
        expect((yield* get("no-scope")).status).toBe(403);
        expect((yield* get("reader", "")).status).toBe(400);
        world.parent = "missing";
        expect((yield* get("reader")).status).toBe(404);
        world.parent = "deleted";
        expect((yield* get("reader")).status).toBe(404);
        // None of these read a task or asked a machine.
        expect(world.asks).toBe(0);
      }),
    ),
  );
});
