// Fork (assistant sender note): the server keeps the contracts' assistant id equal to its settings'
// `threadRoles.assistant`: first read, then every change, cleared on shutdown.
import {
  currentAssistantThreadId,
  type ServerSettings,
  ServerSettingsError,
  setAssistantThreadId,
} from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";
import * as Scope from "effect/Scope";
import * as Stream from "effect/Stream";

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

/** Waits for the layer's fiber to apply what it was given. */
const settle = Effect.gen(function* () {
  for (let round = 0; round < 50; round++) yield* Effect.yieldNow;
});

const build = (first: Effect.Effect<ServerSettings, ServerSettingsError>) =>
  Effect.gen(function* () {
    setAssistantThreadId(null);
    const changes = yield* Queue.unbounded<ServerSettings>();
    const scope = yield* Scope.make();
    yield* Layer.buildWithScope(
      AssistantSenderRole.layer.pipe(Layer.provide(settingsLayer(first, changes))),
      scope,
    );
    yield* settle;
    return { changes, scope };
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
});
