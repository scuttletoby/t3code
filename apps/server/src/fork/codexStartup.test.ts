import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CodexSettings } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Clock from "effect/Clock";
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

it.effect("preserves the cold budget after a deadline until the first completed snapshot", () =>
  Effect.gen(function* () {
    const lifetime = yield* Scope.make();
    let calls = 0;
    const check = checkCodexProviderStatus(
      settings,
      () =>
        Effect.gen(function* () {
          if (++calls !== 2) return yield* Effect.never;
          yield* Effect.sleep("95 seconds");
          return ready;
        }),
      {},
    ).pipe(Effect.provideService(Scope.Scope, lifetime), Effect.forkIn(lifetime));
    const interrupted = yield* check;
    yield* TestClock.adjust("301 seconds");
    assert.match((yield* Fiber.join(interrupted)).message ?? "", /Timed out/);
    const recovered = yield* check;
    yield* TestClock.adjust("96 seconds");
    assert.strictEqual((yield* Fiber.join(recovered)).status, "ready");
    const stalled = yield* check;
    yield* TestClock.adjust("21 seconds");
    assert.match((yield* Fiber.join(stalled)).message ?? "", /Timed out/);
    assert.strictEqual(calls, 3);
    yield* Scope.close(lifetime, Exit.void);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect("lets Codex reclaim an interrupted index and finish after the 15 minute lease", () =>
  Effect.gen(function* () {
    const leaseEnd = (yield* Clock.currentTimeMillis) + 900_000;
    let attempts = 0;
    const check = yield* checkCodexProviderStatus(settings, () =>
      Effect.gen(function* () {
        attempts++;
        if ((yield* Clock.currentTimeMillis) < leaseEnd) {
          yield* Effect.sleep("30 seconds");
          return yield* new CodexAppServerProcessExitedError({
            code: 1,
            stderr: "timed out waiting for state db backfill",
          });
        }
        yield* Effect.sleep("95 seconds");
        return ready;
      }),
    ).pipe(Effect.forkScoped);
    yield* TestClock.adjust("20 minutes");
    assert.strictEqual((yield* Fiber.join(check)).status, "ready");
    assert.isAbove(attempts, 1);
    assert.isBelow(attempts, 20);
  }).pipe(Effect.provide(NodeServices.layer)),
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

it.effect("cancels the delay between exited waiters on shutdown", () =>
  Effect.gen(function* () {
    const lifetime = yield* Scope.make();
    let attempts = 0;
    yield* checkCodexProviderStatus(settings, () =>
      Effect.gen(function* () {
        attempts++;
        return yield* new CodexAppServerProcessExitedError({
          code: 1,
          stderr: "timed out waiting for state db backfill",
        });
      }),
    ).pipe(Effect.provideService(Scope.Scope, lifetime), Effect.forkIn(lifetime));
    yield* TestClock.adjust("1 second");
    assert.strictEqual(attempts, 1);
    yield* Scope.close(lifetime, Exit.void);
    yield* TestClock.adjust("20 minutes");
    assert.strictEqual(attempts, 1);
  }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect.each(["unrelated exit", "writer never released"] as const)(
  "bounds startup retries on %s",
  (failure) =>
    Effect.gen(function* () {
      let attempts = 0;
      const check = yield* checkCodexProviderStatus(
        { ...settings, binaryPath: "missing-codex-test-binary" },
        () =>
          Effect.gen(function* () {
            attempts++;
            return yield* new CodexAppServerProcessExitedError({
              code: 1,
              stderr:
                failure === "unrelated exit"
                  ? "invalid configuration"
                  : "timed out waiting for state db backfill",
            });
          }),
      ).pipe(Effect.forkScoped);
      yield* TestClock.adjust("17 minutes");
      assert.strictEqual((yield* Fiber.join(check)).status, "error");
      if (failure === "unrelated exit") assert.strictEqual(attempts, 1);
      else {
        assert.isAbove(attempts, 1);
        assert.isAtMost(attempts, 21);
      }
    }).pipe(Effect.provide(NodeServices.layer)),
);
