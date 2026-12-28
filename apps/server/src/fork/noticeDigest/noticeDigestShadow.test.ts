// oxlint-disable effecttsgo/node-builtin-import -- the file is set up and read back as a reader would.
// Fork (notice digest, shadow): the server's events through the shadow into its file, across a
// restart, and what an unreadable or older file does. The digest's rules are in noticeDigest.test.ts.
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as NodeServices from "@effect/platform-node/NodeServices";
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { assert, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Stream from "effect/Stream";

import { DIGEST_WINDOW_MS } from "./noticeDigest.ts";
import { NOTICE_DIGEST_SHADOW_FILE, runShadow } from "./noticeDigestShadow.ts";

const T0 = Date.UTC(2026, 11, 13, 9);
const MIN = 60_000;

const event = (type: string, at: number, payload: Record<string, unknown>) =>
  ({
    type,
    threadId: "orch",
    occurredAt: DateTime.makeUnsafe(at),
    payload,
  }) as unknown as OrchestrationV2DomainEvent;

const watchNotice = (id: string, at: number, headSha: string, threadId = "orch") =>
  event("message.updated", at, {
    id,
    threadId,
    notification: {
      source: {
        kind: "monitor",
        pullRequest: { host: "github.com", repository: "o/r", number: 7, headSha },
      },
      outcome: "updated",
      summary: "checks",
    },
  });

const runEvent = (type: string, id: string, at: number, userMessageId: string) =>
  event(type, at, { id, threadId: "orch", userMessageId, startedAt: DateTime.makeUnsafe(at) });

/** The role holder is "orch" until `passedAt`, then "orch-b". */
const resolveAt = (passed: { at: boolean }) => (threadId: ThreadId) =>
  Effect.succeed({
    threadId,
    projectId: "p",
    holdsRole: passed.at ? threadId === "orch-b" : threadId === "orch",
  });

/** No stored parent has open children now (the restart tests set their own). */
const noChildren = () => Effect.succeed([] as ReadonlyArray<string>);

const childEvent = (taskId: string, at: number, status: string) =>
  event("subagent.updated", at, {
    id: taskId,
    threadId: "orch",
    origin: "app_owned",
    childThreadId: `child-${taskId}`,
    status,
  });

const tempFile = () =>
  NodePath.join(
    NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "t3-notice-digest-")),
    NOTICE_DIGEST_SHADOW_FILE,
  );

const read = (file: string) => JSON.parse(NodeFS.readFileSync(file, "utf8"));

it.effect("only the first start after a notice counts, even across a restart", () =>
  Effect.gen(function* () {
    const filePath = tempFile();
    const shadow = (events: Array<OrchestrationV2DomainEvent>) =>
      runShadow(Stream.fromIterable(events), {
        filePath,
        resolve: resolveAt({ at: false }),
        readOpenChildren: noChildren,
      });
    const queued = event("run.created", T0, {
      id: "run-w1",
      threadId: "orch",
      userMessageId: "w1",
      startedAt: null,
    });
    yield* shadow([queued, watchNotice("w1", T0, "a")]);
    assert.strictEqual(read(filePath).compare.today, 0);
    const started = runEvent("run.updated", "run-w1", T0 + MIN, "w1");
    yield* shadow([started, started]);
    assert.strictEqual(read(filePath).compare.today, 1);
    assert.strictEqual(read(filePath).compare.pendingReceivers, 1);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect(
  "the file keeps counts and a pending digest's age through a restart and a role pass",
  () =>
    Effect.gen(function* () {
      const filePath = tempFile();
      const passed = { at: false };
      const shadow = (events: Array<OrchestrationV2DomainEvent>) =>
        runShadow(Stream.fromIterable(events), {
          filePath,
          resolve: resolveAt(passed),
          readOpenChildren: noChildren,
        });
      yield* shadow([
        watchNotice("w1", T0, "a"),
        runEvent("run.created", "run-w1", T0 + 1, "w1"),
        event("message.updated", T0 + 2, { id: "chat", threadId: "orch", text: "not a notice" }),
      ]);
      const first = read(filePath);
      assert.deepStrictEqual(Object.keys(first.receivers), ["orchestrator:p"]);
      assert.deepStrictEqual(first.compare, {
        today: 1,
        digest: 0,
        saved: 1,
        pendingReceivers: 1,
        oldestPendingAt: T0,
      });

      // The server restarts; T3 replays w1's last update, and the role has passed to orch-b.
      passed.at = true;
      yield* shadow([
        watchNotice("w1", T0, "a"),
        watchNotice("w2", T0 + 3 * MIN, "b", "orch-b"),
        event("run.updated", T0 + 4 * MIN, {
          id: "run-b",
          threadId: "orch-b",
          userMessageId: "from-person",
          startedAt: DateTime.makeUnsafe(T0 + 4 * MIN),
        }),
      ]);
      const second = read(filePath);
      assert.deepStrictEqual(second.receivers, {});
      assert.deepStrictEqual(
        [second.totals.repeats, second.totals.superseded, second.totals.rodeAlong],
        [1, 1, 1],
      );
      assert.strictEqual(second.seen.w2.ackedAt, T0 + 4 * MIN);
      assert.strictEqual(second.totals.maxAddedDelayMs, MIN);
      assert.isBelow(second.totals.maxAddedDelayMs, DIGEST_WINDOW_MS);
    }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect("a file that is unreadable or from another version starts the counts again", () =>
  Effect.gen(function* () {
    const filePath = tempFile();
    const resolve = resolveAt({ at: false });
    for (const contents of ['{"version": 1, "since"', '{"version": 0, "since": 1}\n']) {
      NodeFS.writeFileSync(filePath, contents);
      yield* runShadow(Stream.fromIterable([watchNotice("w1", T0, "a")]), {
        filePath,
        resolve,
        readOpenChildren: noChildren,
      });
      const state = read(filePath);
      assert.strictEqual(state.version, 2);
      assert.deepStrictEqual(state.totals.notices, { immediate: 0, routine: 1 });
    }
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect("a server that stops before the next write still leaves what it counted", () =>
  Effect.gen(function* () {
    const filePath = tempFile();
    const reached = yield* Deferred.make<void>();
    const resolve = (threadId: ThreadId) => {
      // The second notice is read only after the first one was counted.
      if (threadId === "second") Deferred.doneUnsafe(reached, Effect.void);
      return resolveAt({ at: false })(threadId);
    };
    const events = Stream.concat(
      Stream.fromIterable([
        watchNotice("w1", T0, "a"), // written at once
        watchNotice("w2", T0 + 1, "b"), // counted, not written yet: the clock has not moved
        watchNotice("w3", T0 + 2, "c", "second"),
      ]),
      Stream.never,
    );
    const fiber = yield* Effect.forkChild(
      runShadow(events, { filePath, resolve, readOpenChildren: noChildren }),
    );
    yield* Deferred.await(reached);
    yield* Fiber.interrupt(fiber);
    const seen = Object.keys(read(filePath).seen);
    assert.includeMembers(seen, ["w1", "w2"]);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect(
  "a child that ended while the server was down no longer holds back its siblings' end",
  () =>
    Effect.gen(function* () {
      const filePath = tempFile();
      const resolve = resolveAt({ at: false });
      yield* runShadow(
        Stream.fromIterable([childEvent("t1", T0, "running"), childEvent("t2", T0, "running")]),
        { filePath, resolve, readOpenChildren: noChildren },
      );
      assert.deepStrictEqual(read(filePath).openChildren, { orch: ["t1", "t2"] });

      // t1 ends while the server is down; after the restart only t2 is still open.
      const readOpenChildren = (parent: ThreadId) =>
        Effect.succeed(parent === "orch" ? ["t2"] : ([] as ReadonlyArray<string>));
      yield* runShadow(
        Stream.fromIterable([
          childEvent("t2", T0 + 5 * MIN, "completed"),
          event("message.updated", T0 + 5 * MIN, {
            id: "c2",
            threadId: "orch",
            delegatedCompletion: { parentRunId: "r0", generation: 1, taskIds: ["t2"] },
          }),
        ]),
        { filePath, resolve, readOpenChildren },
      );
      const state = read(filePath);
      assert.strictEqual(state.seen.c2.reason, "dependant");
      assert.deepStrictEqual(state.openChildren, {});
    }).pipe(Effect.provide(NodeServices.layer)),
);

it("the server's fork runtime services run the shadow", () => {
  const source = NodeFS.readFileSync(
    NodePath.join(import.meta.dirname, "..", "forkLayers.ts"),
    "utf8",
  );
  const services = source.slice(source.indexOf("export const layerRuntimeServices"));
  assert.match(services.slice(0, services.indexOf("\n);")), /\n  NoticeDigestShadow\.layer,\n/);
});
