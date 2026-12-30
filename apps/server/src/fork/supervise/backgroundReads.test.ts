/**
 * Fork (O10): proves `ProjectionStore.pendingBackgroundChildren` and `readBackgroundWaits` use the
 * partial pending-tasks index, match the full per-child `awaitsBackground` check and final
 * supervisor report decisions across 0/1/168/336 children and none/mixed/all pending, and fall back
 * safely for malformed rows, indirect links, late waits, interruption, and older schemas.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert, describe, it } from "@effect/vitest";
import {
  EventId,
  NodeId,
  ProviderSessionId,
  ProviderThreadId,
  RunId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";
import * as Statement from "effect/sql/Statement";

import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as SqlitePersistence from "../../persistence/Sqlite.ts";
import {
  makeProviderThread,
  makeThread,
  nodeUpdatedEvent,
  providerThreadUpdatedEvent,
  threadCreatedEvent,
} from "../../../testkit/PersistenceFixtures.ts";
import { readBackgroundWaits } from "./backgroundReads.ts";
import { judgeSupervision } from "./judge.ts";
import { buildSnapshot } from "./sources.ts";

const storeLayer = ProjectionStore.layer.pipe(
  Layer.provide(NodeCrypto.layerDigest),
  Layer.provideMerge(SqlitePersistence.layerMemory),
);

const at = DateTime.makeUnsafe("2026-12-22T00:00:00.000Z");

const makeChecker = (
  store: ProjectionStore.ProjectionStoreV2Shape,
  isLive: (sessionId: ProviderSessionId) => Effect.Effect<boolean, string>,
  onRead?: (threadId: ThreadId) => void,
) =>
  Effect.fn("test.awaitsBackground")(
    function* (threadId: ThreadId) {
      onRead?.(threadId);
      const records = yield* store.getThreadRecords(threadId, ["providerThreads"]);
      for (const entry of records.providerThreads) {
        if (entry.appThreadId !== threadId || entry.providerSessionId === null) continue;
        if (!(entry.pendingBackgroundTasks ?? []).some((task) => task.awaited === true)) continue;
        if (yield* isLive(entry.providerSessionId)) return true;
      }
      return false;
    },
    Effect.orElseSucceed(() => true),
  );

const canonicalWaits = (
  ids: ReadonlyArray<ThreadId>,
  check: (id: ThreadId) => Effect.Effect<boolean>,
) =>
  Effect.gen(function* () {
    const waits = new Set<string>();
    yield* Effect.forEach(
      [...new Set(ids)].toSorted(),
      (id) =>
        check(id).pipe(
          Effect.tap((waiting) => Effect.sync(() => (waiting ? waits.add(id) : undefined))),
        ),
      { concurrency: 4, discard: true },
    );
    return waits;
  });

const reportKeys = (ids: ReadonlyArray<ThreadId>, backgroundWaits: ReadonlySet<string>) =>
  judgeSupervision(
    buildSnapshot({
      threads: ["p", ...ids].map((id) => ({
        id,
        projectId: "proj",
        archived: false,
        stopped: false,
      })),
      runs: ids.map((thread, index) => ({
        id: `r-${index}`,
        thread,
        status: "completed",
        task: `t-${index}`,
        finalMessage: index % 2 === 0,
      })),
      tasks: ids.map((child, index) => ({
        id: `t-${index}`,
        parent: "p",
        child,
        status: "completed",
        delivery: "pending",
        result: false,
        prompt: null,
      })),
      waits: [],
      pullRequests: [],
      links: [],
      liveSessions: new Set(),
      samples: [],
      silenceTicks: {},
      backgroundWaits,
    }).snapshot,
  ).events.map((event) => event.key);

describe("Supervisor backgroundReads (O10)", () => {
  it.effect(
    "uses pending_tasks_idx and matches full reads and report decisions across 0/1/168/336 children and none/mixed/all pending",
    () =>
      Effect.gen(function* () {
        const store = yield* ProjectionStore.ProjectionStoreV2;
        const sql = yield* SqlClient.SqlClient;
        const base = Array.from({ length: 336 }, (_, index) =>
          ThreadId.make(`child-${String(index).padStart(4, "0")}`),
        );
        const isLive = (sessionId: ProviderSessionId) =>
          sessionId === ProviderSessionId.make("unreadable")
            ? Effect.fail("session-unreadable")
            : Effect.succeed(sessionId === ProviderSessionId.make("live"));

        for (const mode of ["none", "mixed", "all"] as const) {
          yield* sql.withTransaction(
            Effect.forEach(
              base,
              (id, index) =>
                Effect.gen(function* () {
                  if (mode === "none") {
                    yield* store.apply(threadCreatedEvent(`create-${index}`, makeThread(id, at)));
                  }
                  const slot = index % 28;
                  const pending = mode === "all" || (mode === "mixed" && slot < 5);
                  const sessionId =
                    mode === "mixed" && slot < 5
                      ? (["live", "dead", null, "live", "unreadable"] as const)[slot]!
                      : "live";
                  const task =
                    mode === "mixed" && slot === 3
                      ? { kind: "command" as const, taskId: "bg-non-awaited" }
                      : { kind: "command" as const, taskId: "bg-awaited", awaited: true as const };
                  yield* store.apply(
                    providerThreadUpdatedEvent(
                      `pt-${mode}-${index}`,
                      makeProviderThread(id, ProviderThreadId.make(`pt-${index}`), at, {
                        providerSessionId:
                          sessionId === null ? null : ProviderSessionId.make(sessionId),
                        pendingBackgroundTasks: pending ? [task] : [],
                      }),
                    ),
                  );
                }),
              { discard: true },
            ),
          );
          yield* sql`ANALYZE`;

          if (mode === "mixed") {
            let compiled: readonly [string, ReadonlyArray<unknown>] | undefined;
            const candidates = yield* store.pendingBackgroundChildren(base.slice(0, 168)).pipe(
              Effect.provideService(Statement.CurrentTransformer, (statement) => {
                compiled = statement.compile();
                return Effect.succeed(statement);
              }),
            );
            assert.strictEqual(candidates.size, 30);
            const plan = (yield* sql.unsafe<{ readonly detail: string }>(
              `EXPLAIN QUERY PLAN ${compiled![0]}`,
              compiled![1],
            )).map((row) => row.detail);
            assert.isTrue(
              plan.some((detail) =>
                /USING INDEX orchestration_v2_projection_provider_threads_pending_tasks_idx \(thread_id=\?\)/.test(
                  detail,
                ),
              ),
              `Expected pending_tasks_idx seek, got: ${plan.join(" | ")}`,
            );
            assert.isFalse(
              plan.some((detail) => /SCAN orchestration_v2_projection_/.test(detail)),
              `Unexpected full table scan in plan: ${plan.join(" | ")}`,
            );
          }

          for (const count of [0, 1, 168, 336]) {
            const ids = base.slice(0, count);
            let oldReads = 0;
            let nextReads = 0;
            const expectedWaits = yield* canonicalWaits(
              ids,
              makeChecker(store, isLive, () => {
                oldReads++;
              }),
            );
            const actualWaits = yield* readBackgroundWaits(
              ids,
              store,
              makeChecker(store, isLive, () => {
                nextReads++;
              }),
            );
            assert.deepStrictEqual(actualWaits, expectedWaits);
            assert.deepStrictEqual(reportKeys(ids, actualWaits), reportKeys(ids, expectedWaits));
            assert.strictEqual(oldReads, count);
            if (mode === "none") {
              assert.strictEqual(nextReads, 0);
            } else if (mode === "all") {
              assert.strictEqual(nextReads, count);
            } else if (count === 168) {
              assert.strictEqual(nextReads, 30);
              assert.strictEqual(actualWaits.size, 12);
            }
          }
        }
      }).pipe(Effect.provide(storeLayer)),
  );

  it.effect(
    "catches malformed rows, missing threads, mismatched appThreadId, owner-node and subagent links without touching healthy siblings",
    () =>
      Effect.gen(function* () {
        const store = yield* ProjectionStore.ProjectionStoreV2;
        const sql = yield* SqlClient.SqlClient;
        const healthy = ThreadId.make("child-healthy");
        const badJson = ThreadId.make("child-bad-json");
        const nonArray = ThreadId.make("child-non-array");
        const badSchema = ThreadId.make("child-bad-schema");
        const mismatchedApp = ThreadId.make("child-mismatch-app");
        const missingThread = ThreadId.make("child-missing-thread");
        const badThreadJson = ThreadId.make("child-bad-thread-json");
        const ownerLinked = ThreadId.make("child-owner-linked");
        const foreignOwner = ThreadId.make("child-foreign-owner");
        const subagentLinked = ThreadId.make("child-subagent-linked");

        const created = [
          healthy,
          badJson,
          nonArray,
          badSchema,
          mismatchedApp,
          badThreadJson,
          ownerLinked,
          foreignOwner,
          subagentLinked,
        ];
        for (const id of created) {
          yield* store.apply(threadCreatedEvent(`t-${id}`, makeThread(id, at)));
        }
        for (const id of [healthy, badJson, nonArray, badSchema, mismatchedApp, badThreadJson]) {
          yield* store.apply(
            providerThreadUpdatedEvent(
              `pt-${id}`,
              makeProviderThread(id, ProviderThreadId.make(`pt-${id}`), at, {
                providerSessionId: ProviderSessionId.make("live"),
                pendingBackgroundTasks: [],
              }),
            ),
          );
        }

        // Inject malformed / partially migrated rows directly into SQLite.
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET payload_json = '{not-json'
          WHERE provider_thread_id = ${"pt-" + badJson}
        `;
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET payload_json = json_set(payload_json, '$.pendingBackgroundTasks', 'not-an-array')
          WHERE provider_thread_id = ${"pt-" + nonArray}
        `;
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET payload_json = json_set(payload_json, '$.status', 'bogus')
          WHERE provider_thread_id = ${"pt-" + badSchema}
        `;
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET payload_json = json_set(payload_json, '$.appThreadId', 'foreign-thread')
          WHERE provider_thread_id = ${"pt-" + mismatchedApp}
        `;
        yield* sql`
          UPDATE orchestration_v2_projection_threads
          SET payload_json = '{bad-thread'
          WHERE thread_id = ${badThreadJson}
        `;

        // Owner-node linked: sibling row holds pending awaited task with same ownerNodeId.
        const driver = ProviderDriverKind.make("claudeAgent");
        const providerInstanceId = ProviderInstanceId.make("claudeAgent");
        const ownerNode = NodeId.make("node-owner");
        yield* store.apply(
          nodeUpdatedEvent("ev-owner-node", {
            id: ownerNode,
            threadId: ownerLinked,
            runId: RunId.make("run-owner"),
            rootNodeId: ownerNode,
            parentNodeId: null,
            kind: "subagent",
            status: "completed",
            countsForRun: false,
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            runtimeRequestId: null,
            checkpointScopeId: null,
            startedAt: at,
            completedAt: at,
          }),
        );
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-owner-self",
            makeProviderThread(ownerLinked, ProviderThreadId.make("pt-owner-self"), at, {
              ownerNodeId: ownerNode,
              providerSessionId: ProviderSessionId.make("live"),
              pendingBackgroundTasks: [],
            }),
          ),
        );
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-owner-peer",
            makeProviderThread(ownerLinked, ProviderThreadId.make("pt-owner-peer"), at, {
              ownerNodeId: ownerNode,
              providerSessionId: ProviderSessionId.make("live"),
              pendingBackgroundTasks: [{ kind: "command", taskId: "owner-job", awaited: true }],
            }),
          ),
        );
        // Simulate partially migrated owner-linked row whose thread_id column is NULL.
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET thread_id = NULL
          WHERE provider_thread_id = 'pt-owner-peer'
        `;
        // Foreign sibling under another ownerNodeId: appThreadId !== foreignOwner -> must NOT wait.
        const foreignNode = NodeId.make("node-foreign");
        yield* store.apply(
          nodeUpdatedEvent("ev-foreign-node", {
            id: foreignNode,
            threadId: foreignOwner,
            runId: RunId.make("run-foreign"),
            rootNodeId: foreignNode,
            parentNodeId: null,
            kind: "subagent",
            status: "completed",
            countsForRun: false,
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            runtimeRequestId: null,
            checkpointScopeId: null,
            startedAt: at,
            completedAt: at,
          }),
        );
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-foreign-self",
            makeProviderThread(foreignOwner, ProviderThreadId.make("pt-foreign-self"), at, {
              ownerNodeId: foreignNode,
              providerSessionId: ProviderSessionId.make("live"),
              pendingBackgroundTasks: [],
            }),
          ),
        );
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-foreign-peer",
            makeProviderThread(
              ThreadId.make("other-thread"),
              ProviderThreadId.make("pt-foreign-peer"),
              at,
              {
                ownerNodeId: foreignNode,
                providerSessionId: ProviderSessionId.make("live"),
                pendingBackgroundTasks: [{ kind: "command", taskId: "foreign-job", awaited: true }],
              },
            ),
          ),
        );

        // Subagent-linked provider thread carrying an awaited pending task for subagentLinked.
        const subagentPt = ProviderThreadId.make("pt-subagent-linked");
        const subNode = NodeId.make("sub-node");
        const subRun = RunId.make("run-sub");
        yield* store.apply({
          id: EventId.make("ev-subagent-link"),
          type: "subagent.updated",
          threadId: subagentLinked,
          runId: subRun,
          nodeId: subNode,
          driver,
          providerInstanceId,
          occurredAt: at,
          payload: {
            id: subNode,
            threadId: subagentLinked,
            runId: subRun,
            parentNodeId: subNode,
            origin: "provider_native",
            createdBy: "agent",
            driver,
            providerInstanceId,
            providerThreadId: subagentPt,
            childThreadId: null,
            nativeTaskRef: null,
            prompt: "work",
            title: "Sub",
            model: null,
            status: "completed",
            completionDelivery: { state: "delivered", observedByRunId: subRun },
            result: null,
            startedAt: at,
            completedAt: at,
            updatedAt: at,
          },
        });
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-subagent-row",
            makeProviderThread(subagentLinked, subagentPt, at, {
              providerSessionId: ProviderSessionId.make("live"),
              pendingBackgroundTasks: [{ kind: "command", taskId: "sub-job", awaited: true }],
            }),
          ),
        );
        // Simulate partially migrated row where column thread_id is NULL while payload appThreadId is subagentLinked.
        yield* sql`
          UPDATE orchestration_v2_projection_provider_threads
          SET thread_id = NULL
          WHERE provider_thread_id = ${subagentPt}
        `;

        const all = [
          healthy,
          badJson,
          nonArray,
          badSchema,
          mismatchedApp,
          missingThread,
          badThreadJson,
          ownerLinked,
          foreignOwner,
          subagentLinked,
        ];
        const isLive = (sessionId: ProviderSessionId) =>
          Effect.succeed(sessionId === ProviderSessionId.make("live"));

        const expected = yield* canonicalWaits(all, makeChecker(store, isLive));
        const readIds: Array<ThreadId> = [];
        const actual = yield* readBackgroundWaits(
          all,
          store,
          makeChecker(store, isLive, (id) => {
            readIds.push(id);
          }),
        );

        assert.deepStrictEqual(actual, expected);
        assert.deepStrictEqual(reportKeys(all, actual), reportKeys(all, expected));
        // Healthy sibling was skipped; corrupt/missing/waiting ones were checked and matched canonical.
        assert.notInclude(readIds, healthy);
        assert.isTrue(actual.has(badJson));
        assert.isTrue(actual.has(nonArray));
        assert.isTrue(actual.has(badSchema));
        assert.isTrue(actual.has(missingThread));
        assert.isTrue(actual.has(badThreadJson));
        assert.isTrue(actual.has(ownerLinked));
        assert.isTrue(actual.has(subagentLinked));
        assert.isFalse(actual.has(foreignOwner));
        assert.isFalse(actual.has(mismatchedApp));
      }).pipe(Effect.provide(storeLayer)),
  );

  it.effect(
    "handles late waits, deduplication, bounded concurrency (4), interruption + rerun, empty store, and old schema without pending_tasks_idx",
    () =>
      Effect.gen(function* () {
        const store = yield* ProjectionStore.ProjectionStoreV2;
        const sql = yield* SqlClient.SqlClient;
        const isLive = (sessionId: ProviderSessionId) =>
          Effect.succeed(sessionId === ProviderSessionId.make("live"));

        // Empty input & empty store.
        assert.strictEqual(
          (yield* readBackgroundWaits([], store, makeChecker(store, isLive))).size,
          0,
        );
        const orphan = ThreadId.make("orphan-in-empty-store");
        assert.isTrue(
          (yield* readBackgroundWaits([orphan], store, makeChecker(store, isLive))).has(orphan),
        );

        // 12 children: initially none pending -> late wait on child-00 -> all 12 pending for concurrency check.
        const children = Array.from({ length: 12 }, (_, i) =>
          ThreadId.make(`late-${String(i).padStart(2, "0")}`),
        );
        for (const id of children) {
          yield* store.apply(threadCreatedEvent(`t-${id}`, makeThread(id, at)));
          yield* store.apply(
            providerThreadUpdatedEvent(
              `pt-init-${id}`,
              makeProviderThread(id, ProviderThreadId.make(`pt-${id}`), at, {
                providerSessionId: ProviderSessionId.make("live"),
                pendingBackgroundTasks: [],
              }),
            ),
          );
        }

        let reads = 0;
        const round1 = yield* readBackgroundWaits(
          [children[0]!, children[0]!, ...children],
          store,
          makeChecker(store, isLive, () => {
            reads++;
          }),
        );
        assert.strictEqual(round1.size, 0);
        assert.strictEqual(reads, 0);

        // Late wait starts after round 1: must be detected on round 2 (no cached negative).
        yield* store.apply(
          providerThreadUpdatedEvent(
            "pt-late-0",
            makeProviderThread(children[0]!, ProviderThreadId.make(`pt-${children[0]}`), at, {
              providerSessionId: ProviderSessionId.make("live"),
              pendingBackgroundTasks: [{ kind: "command", taskId: "late-job", awaited: true }],
            }),
          ),
        );
        const round2Reads: Array<ThreadId> = [];
        const round2 = yield* readBackgroundWaits(
          [children[0]!, children[0]!, ...children],
          store,
          makeChecker(store, isLive, (id) => {
            round2Reads.push(id);
          }),
        );
        assert.deepStrictEqual([...round2], [children[0]]);
        assert.deepStrictEqual(round2Reads, [children[0]]);

        // Make all 12 pending and prove bounded concurrency (<= 4) + interruption discards partial reads.
        for (const id of children) {
          yield* store.apply(
            providerThreadUpdatedEvent(
              `pt-all-${id}`,
              makeProviderThread(id, ProviderThreadId.make(`pt-${id}`), at, {
                providerSessionId: ProviderSessionId.make("live"),
                pendingBackgroundTasks: [{ kind: "command", taskId: "busy", awaited: true }],
              }),
            ),
          );
        }

        let active = 0;
        let maxActive = 0;
        const gate = yield* Deferred.make<void>();
        const started = yield* Deferred.make<void>();
        const fiber = yield* Effect.forkChild(
          readBackgroundWaits(children, store, () =>
            Effect.gen(function* () {
              active++;
              maxActive = Math.max(maxActive, active);
              if (active === 4) yield* Deferred.succeed(started, undefined);
              yield* Deferred.await(gate);
              return true;
            }).pipe(
              Effect.ensuring(
                Effect.sync(() => {
                  active--;
                }),
              ),
            ),
          ),
        );
        yield* Deferred.await(started);
        assert.strictEqual(maxActive, 4);
        yield* Fiber.interrupt(fiber);
        assert.strictEqual(active, 0);

        // Rerun after interruption rebuilds candidates cleanly and returns all 12.
        const rerun = yield* readBackgroundWaits(children, store, makeChecker(store, isLive));
        assert.strictEqual(rerun.size, 12);

        // Old schema without pending_tasks_idx: candidate query fails -> full fallback preserves all waits.
        yield* sql`DROP INDEX orchestration_v2_projection_provider_threads_pending_tasks_idx`;
        let fallbackReads = 0;
        const fallback = yield* readBackgroundWaits(
          children,
          store,
          makeChecker(store, isLive, () => {
            fallbackReads++;
          }),
        );
        assert.strictEqual(fallbackReads, 12);
        assert.strictEqual(fallback.size, 12);
      }).pipe(Effect.provide(storeLayer)),
  );
});
