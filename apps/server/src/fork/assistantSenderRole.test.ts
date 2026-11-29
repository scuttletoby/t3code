// Fork (assistant sender note): the server keeps the contracts' assistant id equal to the thread that
// holds `threadRoles.assistant` by the t3_thread_roles rule: first read, then every change of the
// setting or of that thread, cleared on shutdown.
import {
  currentAssistantThreadId,
  type OrchestrationV2DomainEvent,
  type ServerSettings,
  ServerSettingsError,
  setAssistantThreadId,
  ThreadId,
} from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";
import * as Scope from "effect/Scope";
import * as Stream from "effect/Stream";

import {
  OrchestratorProjectionError,
  OrchestratorV2,
  type OrchestratorV2Error,
} from "../orchestration-v2/Orchestrator.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as AssistantSenderRole from "./assistantSenderRole.ts";

const withAssistant = (assistant: string | null) =>
  ({ threadRoles: { assistant, orchestrators: {} } }) as unknown as ServerSettings;

/** Settings whose first read is `first` and whose changes are offered to the returned queue. */
const settingsLayer = (
  first: Effect.Effect<ServerSettings, ServerSettingsError>,
  changes: Queue.Queue<ServerSettings>,
) =>
  Layer.succeed(ServerSettingsService, {
    getSettings: first,
    subscribeChanges: Effect.succeed(Stream.fromQueue(changes)),
  } as unknown as ServerSettingsService["Service"]);

/** A thread as the rule reads it: top-level, live, unless `fields` says otherwise. */
const thread = (id: string, fields: Record<string, unknown> = {}) => ({
  id: ThreadId.make(id),
  projectId: "project",
  lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: ThreadId.make(id) },
  archivedAt: null,
  deletedAt: null,
  ...fields,
});
type FakeThread = ReturnType<typeof thread>;

const threadEvent = (
  type: "thread.archived" | "thread.unarchived" | "thread.deleted",
  payload: FakeThread,
) => ({ type, threadId: payload.id, payload }) as unknown as OrchestrationV2DomainEvent;

/** An orchestrator whose shells are `shells` (an id left out reads `null`, `"fail"` fails). */
const orchestratorLayer = (
  shells: Map<string, FakeThread | "fail">,
  events: Queue.Queue<OrchestrationV2DomainEvent, OrchestratorV2Error>,
) =>
  Layer.succeed(OrchestratorV2, {
    getThreadShell: (threadId: ThreadId) => {
      const shell = shells.get(threadId);
      return shell === "fail"
        ? Effect.fail(new OrchestratorProjectionError({ threadId, cause: "unreadable" }))
        : Effect.succeed(shell ?? null);
    },
    streamDomainEvents: Stream.fromQueue(events),
  } as unknown as OrchestratorV2["Service"]);

/** Waits for the layer's fiber to apply what it was given. */
const settle = Effect.gen(function* () {
  for (let round = 0; round < 50; round++) yield* Effect.yieldNow;
});

const LIVE = new Map<string, FakeThread | "fail">(["a", "b", "c"].map((id) => [id, thread(id)]));

const build = (
  first: Effect.Effect<ServerSettings, ServerSettingsError>,
  shells: Map<string, FakeThread | "fail"> = LIVE,
) =>
  Effect.gen(function* () {
    setAssistantThreadId(null);
    const changes = yield* Queue.unbounded<ServerSettings>();
    const events = yield* Queue.unbounded<OrchestrationV2DomainEvent, OrchestratorV2Error>();
    const scope = yield* Scope.make();
    yield* Layer.buildWithScope(
      AssistantSenderRole.layer.pipe(
        Layer.provide(settingsLayer(first, changes)),
        Layer.provide(orchestratorLayer(shells, events)),
      ),
      scope,
    );
    yield* settle;
    return { changes, events, scope };
  });

describe("AssistantSenderRole.layer", () => {
  it.effect("holds the first read's assistant, follows changes and clears on shutdown", () =>
    Effect.gen(function* () {
      const { changes, scope } = yield* build(Effect.succeed(withAssistant("a")));
      assert.strictEqual(currentAssistantThreadId(), "a");
      yield* Queue.offer(changes, withAssistant("b"));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), "b");
      yield* Queue.offer(changes, withAssistant(null));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Queue.offer(changes, withAssistant("c"));
      yield* settle;
      yield* Scope.close(scope, Exit.void);
      assert.strictEqual(currentAssistantThreadId(), null);
    }),
  );

  it.effect("holds no assistant when the first read fails, then follows a change", () =>
    Effect.gen(function* () {
      const { changes, scope } = yield* build(
        Effect.fail(
          new ServerSettingsError({ settingsPath: "settings.json", operation: "read-file" }),
        ),
      );
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Queue.offer(changes, withAssistant("a"));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), "a");
      yield* Scope.close(scope, Exit.void);
    }),
  );

  it.effect(
    "holds no assistant for an archived, nested, delegated, deleted or missing thread",
    () =>
      Effect.gen(function* () {
        const shells = new Map<string, FakeThread | "fail">([
          ["archived", thread("archived", { archivedAt: "2026-11-01T00:00:00.000Z" })],
          [
            "subagent",
            thread("subagent", {
              lineage: {
                parentThreadId: ThreadId.make("a"),
                relationshipToParent: "subagent",
                rootThreadId: ThreadId.make("a"),
              },
            }),
          ],
          [
            "side",
            thread("side", {
              lineage: {
                parentThreadId: ThreadId.make("a"),
                relationshipToParent: "fork",
                rootThreadId: ThreadId.make("a"),
                sideChat: true,
              },
            }),
          ],
          ["delegated", thread("delegated", { delegatedFrom: { parentThreadId: "p" } })],
          ["deleted", thread("deleted", { deletedAt: "2026-11-01T00:00:00.000Z" })],
          ["live", thread("live")],
        ]);
        const { changes, scope } = yield* build(Effect.succeed(withAssistant("archived")), shells);
        assert.strictEqual(currentAssistantThreadId(), null);
        for (const id of ["subagent", "side", "delegated", "deleted", "missing"]) {
          yield* Queue.offer(changes, withAssistant("live"));
          yield* settle;
          assert.strictEqual(currentAssistantThreadId(), "live");
          yield* Queue.offer(changes, withAssistant(id));
          yield* settle;
          assert.strictEqual(currentAssistantThreadId(), null, id);
        }
        yield* Scope.close(scope, Exit.void);
      }),
  );

  it.effect("follows the assistant thread's archive, unarchive and delete", () =>
    Effect.gen(function* () {
      const { events, scope } = yield* build(Effect.succeed(withAssistant("a")));
      assert.strictEqual(currentAssistantThreadId(), "a");
      // Another thread's archive changes nothing.
      yield* Queue.offer(
        events,
        threadEvent("thread.archived", thread("b", { archivedAt: "2026-11-01T00:00:00.000Z" })),
      );
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), "a");
      yield* Queue.offer(
        events,
        threadEvent("thread.archived", thread("a", { archivedAt: "2026-11-01T00:00:00.000Z" })),
      );
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Queue.offer(events, threadEvent("thread.unarchived", thread("a")));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), "a");
      yield* Queue.offer(
        events,
        threadEvent("thread.deleted", thread("a", { deletedAt: "2026-11-01T00:00:00.000Z" })),
      );
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Scope.close(scope, Exit.void);
    }),
  );

  it.effect("holds no assistant when its thread cannot be read, then follows a change", () =>
    Effect.gen(function* () {
      const shells = new Map<string, FakeThread | "fail">([
        ["a", "fail"],
        ["b", thread("b")],
      ]);
      const { changes, scope } = yield* build(Effect.succeed(withAssistant("b")), shells);
      assert.strictEqual(currentAssistantThreadId(), "b");
      yield* Queue.offer(changes, withAssistant("a"));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Queue.offer(changes, withAssistant("b"));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), "b");
      yield* Scope.close(scope, Exit.void);
    }),
  );

  it.effect("holds no assistant once the thread events are lost", () =>
    Effect.gen(function* () {
      const { changes, events, scope } = yield* build(Effect.succeed(withAssistant("a")));
      assert.strictEqual(currentAssistantThreadId(), "a");
      yield* Queue.fail(
        events,
        new OrchestratorProjectionError({ threadId: ThreadId.make("a"), cause: "lost" }),
      );
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Queue.offer(changes, withAssistant("b"));
      yield* settle;
      assert.strictEqual(currentAssistantThreadId(), null);
      yield* Scope.close(scope, Exit.void);
    }),
  );
});
