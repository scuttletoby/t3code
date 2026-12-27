import { assert, describe, it } from "@effect/vitest";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Ref from "effect/Ref";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as ProviderHost from "./ProviderHost.ts";
import { makeManagedServerProvider } from "./managedProvider.ts";

interface TestSettings {
  readonly enabled: boolean;
}

const maintenanceCapabilities = {
  provider: ProviderDriverKind.make("codex"),
  packageName: "@openai/codex",
  update: {
    command: "npm install -g @openai/codex@latest",
    executable: "npm",
    args: ["install", "-g", "@openai/codex@latest"],
    lockKey: "npm-global",
  },
} as const;

const initialSnapshot: ServerProvider = {
  instanceId: ProviderInstanceId.make("codex"),
  driver: ProviderDriverKind.make("codex"),
  enabled: true,
  installed: true,
  version: null,
  status: "warning",
  auth: { status: "unknown" },
  checkedAt: "2026-04-10T00:00:00.000Z",
  message: "Checking provider availability...",
  models: [],
  slashCommands: [],
  skills: [],
};

const refreshedSnapshot: ServerProvider = {
  instanceId: ProviderInstanceId.make("codex"),
  driver: ProviderDriverKind.make("codex"),
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: { status: "authenticated" },
  checkedAt: "2026-04-10T00:00:01.000Z",
  models: [],
  slashCommands: [],
  skills: [],
};

const layerAlwaysRunTest = Layer.succeed(
  ProviderHost.ProviderHost,
  ProviderHost.ProviderHost.of({
    compatibility: () => Effect.undefined,
    paths: {
      cwd: process.cwd(),
      baseDir: "/t3",
      stateDir: "/t3/userdata",
      providerStatusCacheDir: "/t3/caches",
      attachmentsDir: "/t3/userdata/attachments",
    },
    settings: {
      get: Effect.succeed(DEFAULT_SERVER_SETTINGS),
      withSnapshot: (use) => use(DEFAULT_SERVER_SETTINGS),
      changes: Stream.empty,
      subscribe: Effect.succeed(Stream.empty),
    },
    shouldRunBackgroundWork: () => Effect.succeed(true),
    resolveAttachmentPath: () => null,
    credentials: () => Effect.die("unused"),
  }),
);

describe("makeManagedServerProvider (fork)", () => {
  it.effect("a manual Codex check takes precedence over a due timeout retry", () =>
    Effect.gen(function* () {
      const started = yield* Deferred.make<void>();
      const release = yield* Deferred.make<void>();
      let checks = 0;
      const provider = yield* makeManagedServerProvider({
        resolveMaintenance: () => Effect.succeed(maintenanceCapabilities),
        getSettings: Effect.succeed({ enabled: true }),
        streamSettings: Stream.empty,
        haveSettingsChanged: () => false,
        initialSnapshot: () => Effect.succeed(initialSnapshot),
        refreshInterval: "5 seconds",
        checkProvider: Effect.gen(function* () {
          if (++checks === 1)
            return {
              ...initialSnapshot,
              status: "error" as const,
              message: "Timed out while checking Codex app-server provider status.",
            };
          yield* Deferred.succeed(started, undefined);
          yield* Deferred.await(release);
          return refreshedSnapshot;
        }),
      });
      yield* Stream.runHead(provider.streamChanges);
      assert.equal((yield* provider.getSnapshot).status, "warning");
      yield* TestClock.adjust("1 minute");
      assert.equal(checks, 1);
      const manual = yield* Effect.forkChild(provider.refresh);
      yield* Deferred.await(started);
      const retry = provider.retryTimedOutCheck!(Effect.succeed(true));
      yield* retry;
      yield* Deferred.succeed(release, undefined);
      yield* Fiber.join(manual);
      yield* retry;
      assert.equal(checks, 2);
      assert.equal((yield* provider.getSnapshot).status, "ready");
    }).pipe(Effect.scoped, Effect.provide(layerAlwaysRunTest)),
  );

  it.effect("tells whether the interval loop would check the instance now", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const probe = yield* Ref.make<ServerProvider>({ ...refreshedSnapshot, status: "error" });
        const provider = yield* makeManagedServerProvider<TestSettings>({
          resolveMaintenance: () => Effect.succeed(maintenanceCapabilities),
          getSettings: Effect.succeed({ enabled: true }),
          streamSettings: Stream.empty,
          haveSettingsChanged: (previous, next) => previous.enabled !== next.enabled,
          // Like OpenCode: only an unhealthy instance is checked again on the interval, and a
          // failed usage probe is recovered on its own.
          refreshOnInterval: (snapshot) => snapshot.status === "error",
          recoverUsageOnInterval: true,
          initialSnapshot: () => Effect.succeed(initialSnapshot),
          checkProvider: Ref.get(probe),
          checkUsageLimits: Effect.undefined,
        });
        yield* Stream.take(provider.streamChanges, 1).pipe(Stream.runDrain);
        const checks = provider.checksOnInterval!;
        assert.isTrue(yield* checks);
        // Healthy: the loop skips it.
        yield* Ref.set(probe, refreshedSnapshot);
        yield* provider.refresh;
        assert.isFalse(yield* checks);
        // Healthy but its usage probe failed: the loop recovers the usage.
        yield* Ref.set(probe, {
          ...refreshedSnapshot,
          usageLimits: {
            checkedAt: refreshedSnapshot.checkedAt,
            windows: [],
            unavailable: { reason: "probeFailed" },
          },
        });
        yield* provider.refresh;
        assert.isTrue(yield* checks);
        yield* Ref.set(probe, { ...refreshedSnapshot, status: "error" as const, enabled: false });
        yield* provider.refresh;
        assert.isFalse(yield* checks);
      }),
    ).pipe(Effect.provide(layerAlwaysRunTest)),
  );
});
