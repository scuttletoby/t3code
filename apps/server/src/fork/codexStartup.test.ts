import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CodexSettings } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as Schema from "effect/Schema";
import * as Scope from "effect/Scope";
import * as TestClock from "effect/testing/TestClock";
import { CodexAppServerProcessExitedError } from "effect-codex-app-server/errors";
import { checkCodexProviderStatus, makePendingCodexProvider } from "../provider/CodexProvider.ts";

const settings = Schema.decodeSync(CodexSettings)({});
const ready = {
  account: { account: null, requiresOpenaiAuth: false },
  version: "1.0.0",
  models: [],
  skills: [],
};

it.effect("lets a slow first Codex index finish once and bounds later checks", () =>
  Effect.gen(function* () {
    const lifetime = yield* Scope.make();
    const env = {};
    let calls = 0;
    const check = checkCodexProviderStatus(
      settings,
      () =>
        Effect.gen(function* () {
          calls++;
          yield* Effect.sleep("95 seconds");
          return ready;
        }),
      env,
    ).pipe(Effect.provideService(Scope.Scope, lifetime), Effect.forkIn(lifetime));
    assert.match((yield* makePendingCodexProvider(settings)).message ?? "", /getting ready/);
    const slow = yield* check;
    yield* TestClock.adjust("96 seconds");
    assert.strictEqual((yield* Fiber.join(slow)).status, "ready");
    assert.strictEqual(calls, 1);
    const stalled = yield* check;
    yield* TestClock.adjust("21 seconds");
    assert.match((yield* Fiber.join(stalled)).message ?? "", /Timed out/);
    assert.deepStrictEqual(env, {});
    yield* Scope.close(lifetime, Exit.void);
  }).pipe(Effect.provide(NodeServices.layer), Effect.provideService(HostProcess.Platform, "win32")),
);

it.effect("retries an exited index waiter without overlapping attempts", () =>
  Effect.gen(function* () {
    let calls = 0;
    let active = false;
    const check = yield* checkCodexProviderStatus(settings, () =>
      Effect.gen(function* () {
        assert.isFalse(active);
        active = true;
        yield* Effect.addFinalizer(() =>
          Effect.sync(() => {
            active = false;
          }),
        );
        if (++calls === 1)
          return yield* new CodexAppServerProcessExitedError({
            code: 1,
            stderr: "timed out waiting for state db backfill",
          });
        return ready;
      }),
    ).pipe(Effect.forkScoped);
    yield* TestClock.adjust("6 seconds");
    assert.strictEqual((yield* Fiber.join(check)).status, "ready");
    assert.strictEqual(calls, 2);
    assert.isFalse(active);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect.each(["shutdown", "first check deadline"] as const)(
  "stops Codex still indexing at %s",
  (ending) =>
    Effect.gen(function* () {
      const lifetime = yield* Scope.make();
      const opened = yield* Deferred.make<void>();
      let closed = false;
      const check = yield* checkCodexProviderStatus(settings, () =>
        Effect.gen(function* () {
          yield* Effect.addFinalizer(() =>
            Effect.sync(() => {
              closed = true;
            }),
          );
          yield* Deferred.succeed(opened, undefined);
          return yield* Effect.never;
        }),
      ).pipe(Effect.provideService(Scope.Scope, lifetime), Effect.forkIn(lifetime));
      yield* Deferred.await(opened);
      yield* TestClock.adjust("65 seconds");
      assert.isFalse(closed);
      if (ending === "first check deadline") {
        yield* TestClock.adjust("235 seconds");
        assert.match((yield* Fiber.join(check)).message ?? "", /Timed out/);
      } else {
        yield* Scope.close(lifetime, Exit.void);
      }
      assert.isTrue(closed);
      yield* Scope.close(lifetime, Exit.void);
    }).pipe(Effect.provide(NodeServices.layer)),
);
