import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { DEFAULT_SERVER_SETTINGS, ServerSettings } from "@t3tools/contracts/settings";
import * as ProviderHost from "@t3tools/provider-core/server/ProviderHost";
import { createProviderVersionAdvisory } from "@t3tools/provider-core/server/maintenanceResolver";
import type { ManagedServerProvider } from "@t3tools/provider-core/server/snapshot";
import * as TestProviderHost from "@t3tools/provider-testing/TestProviderHost";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as PubSub from "effect/PubSub";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import * as TestClock from "effect/testing/TestClock";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientResponse from "effect/http/HttpClientResponse";

import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";
import * as AntigravityInstallation from "../../provider/AntigravityInstallation.ts";
import * as ModelManifest from "../../provider/ModelManifest.ts";
import { overlay } from "./antigravityLimits.ts";
import { withCustomBinaryVersionAdvisory } from "./customBinaryAdvisory.ts";

const DRIVER = ProviderDriverKind.make("antigravity");
const decodeServerSettings = Schema.decodeSync(ServerSettings);
const settingsWith = (input: Record<string, unknown>) => decodeServerSettings(input as never);

const baseProvider: ServerProvider = {
  driver: DRIVER,
  instanceId: ProviderInstanceId.make("antigravity"),
  enabled: true,
  installed: true,
  version: "1.5.24",
  status: "ready",
  checkedAt: "2026-12-25T00:00:00.000Z",
  auth: { status: "authenticated", type: "oauth-personal" },
  models: [],
  skills: [],
  slashCommands: [],
};

const manifestJson = (version: string) =>
  JSON.stringify({
    version,
    url: `https://storage.googleapis.com/antigravity-public/antigravity-cli/${version}-1/darwin-arm/cli_mac_arm64.tar.gz`,
    sha512: "a".repeat(128),
  });

const makeBaseProvider = Effect.fn("CustomBinaryAdvisoryTest.makeBaseProvider")(function* (
  overrides: Partial<ServerProvider> = {},
) {
  const snapshotRef = yield* Ref.make<ServerProvider>({ ...baseProvider, ...overrides });
  const changes = yield* PubSub.unbounded<ServerProvider>();
  const base: ManagedServerProvider = {
    resolveMaintenance: () => Effect.die("unused"),
    getSnapshot: Ref.get(snapshotRef),
    refresh: Ref.get(snapshotRef),
    streamChanges: Stream.fromPubSub(changes),
    applyUsageLimits: () => Effect.void,
  };
  return {
    base,
    publish: (patch: Partial<ServerProvider>) =>
      Ref.updateAndGet(snapshotRef, (current) => ({ ...current, ...patch })).pipe(
        Effect.tap((next) => PubSub.publish(changes, next)),
      ),
  };
});

/** Real in-memory AntigravityInstallation backed by a controllable manifest endpoint. */
const makeInstallation = Effect.fn("CustomBinaryAdvisoryTest.makeInstallation")(function* (
  initialLatestVersion: string | null,
) {
  const fs = yield* FileSystem.FileSystem;
  const host = yield* ProviderHost.ProviderHost;
  const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-ag-custom-advisory-" });
  const servedVersionRef = yield* Ref.make<string | null>(initialLatestVersion);
  const withdrawnRef = yield* Ref.make<ReadonlySet<string>>(new Set());
  const manifestFetches = yield* Ref.make(0);

  const httpClient = HttpClient.make((request) =>
    Effect.gen(function* () {
      yield* Ref.update(manifestFetches, (count) => count + 1);
      const version = yield* Ref.get(servedVersionRef);
      if (version === null) {
        return HttpClientResponse.fromWeb(request, new Response("offline", { status: 503 }));
      }
      return HttpClientResponse.fromWeb(
        request,
        new Response(manifestJson(version), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    }),
  );

  const currentManifest = Ref.get(withdrawnRef).pipe(
    Effect.map((withdrawn) => ({
      ...ModelManifest.BUNDLED_MODEL_MANIFEST,
      compatibility: [
        ...(withdrawn.size > 0
          ? [
              {
                driver: DRIVER,
                t3CodeRange: ">=0.0.0",
                ranges: [...withdrawn].map((version) => ({
                  range: `=${version}`,
                  status: "broken" as const,
                })),
              },
            ]
          : []),
        ...(ModelManifest.BUNDLED_MODEL_MANIFEST.compatibility ?? []),
      ],
    })),
  );

  const service = yield* AntigravityInstallation.makeAntigravityInstallation({
    baseDir,
    updateChecksEnabled: host.settings.get.pipe(
      Effect.map((current) => current.enableProviderUpdateChecks),
      Effect.orElseSucceed(() => true),
    ),
  }).pipe(
    Effect.provideService(HttpClient.HttpClient, httpClient),
    Effect.provideService(HostProcess.Platform, "darwin"),
    Effect.provideService(HostProcess.Architecture, "arm64"),
    Effect.provideService(HostProcess.Environment, { PATH: "" }),
    Effect.provideService(
      ModelManifest.ModelManifest,
      ModelManifest.ModelManifest.of({
        current: currentManifest,
        refresh: currentManifest,
        forceRefresh: currentManifest,
        refreshOnDemand: currentManifest,
        refreshInBackground: Effect.void,
      }),
    ),
  );

  if (initialLatestVersion !== null) {
    yield* service.checkForUpdate;
    yield* Ref.set(manifestFetches, 0);
  }

  return {
    service,
    setLatestVersion: (version: string | null) =>
      Effect.gen(function* () {
        if (version === null) {
          const previous = yield* Ref.get(servedVersionRef);
          if (previous !== null) {
            yield* Ref.update(withdrawnRef, (set) => new Set([...set, previous]));
          }
        } else {
          yield* Ref.set(withdrawnRef, new Set());
          yield* Ref.set(servedVersionRef, version);
        }
        yield* service.invalidateUpdateCheck;
        yield* service.checkForUpdate;
      }),
    manifestFetches: Ref.get(manifestFetches),
  };
});

const makeLiveSettingsHost = (initialSettings: ServerSettings) =>
  Effect.gen(function* () {
    const baseHost = yield* ProviderHost.ProviderHost;
    const settingsRef = yield* SubscriptionRef.make(initialSettings);
    const host = ProviderHost.ProviderHost.of({
      ...baseHost,
      settings: {
        get: SubscriptionRef.get(settingsRef),
        withSnapshot: (use) => SubscriptionRef.get(settingsRef).pipe(Effect.flatMap(use)),
        changes: SubscriptionRef.changes(settingsRef),
        subscribe: Effect.succeed(SubscriptionRef.changes(settingsRef)),
      },
    });
    return {
      host,
      setSettings: (next: ServerSettings) => SubscriptionRef.set(settingsRef, next),
    };
  });

const testLayer = (settings: ServerSettings = DEFAULT_SERVER_SETTINGS) =>
  Layer.mergeAll(
    NodeServices.layer,
    NodeCrypto.layer,
    TestProviderHost.layer({ settings }).pipe(Layer.provide(NodeServices.layer)),
  );

const backgroundPolicyLayer = (hostMayWork: boolean) =>
  Layer.succeed(
    BackgroundPolicy.BackgroundPolicy,
    BackgroundPolicy.BackgroundPolicy.of({
      reportClientActivity: () => Effect.void,
      removeRpcClient: () => Effect.void,
      snapshot: Effect.die("unused"),
      shouldRunScopeWork: () => Effect.succeed(false),
      shouldRunOpportunisticWork: Effect.succeed(false),
      shouldRunHostWork: Effect.succeed(hostMayWork),
    }),
  );

describe("Antigravity custom binaryPath version advisory", () => {
  it.effect("reports outdated custom binaryPath as behind_latest with manual-only update", () =>
    Effect.gen(function* () {
      const { base } = yield* makeBaseProvider({ version: "1.5.24" });
      const { service } = yield* makeInstallation("1.6.4");
      const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
        binaryPath: "  /opt/custom/agy  ",
      }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

      const snapshot = yield* wrapped.getSnapshot;
      expect(snapshot.versionAdvisory).toMatchObject({
        status: "behind_latest",
        currentVersion: "1.5.24",
        latestVersion: "1.6.4",
        canUpdate: false,
        canInstallVersion: false,
        updateCommand: null,
        checkedAt: baseProvider.checkedAt,
      });
      expect(snapshot.versionAdvisory?.message).toContain("/opt/custom/agy");
      expect(snapshot.versionAdvisory?.message).toContain("1.6.4");
    }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect("reports current custom binaryPath as current with null message", () =>
    Effect.gen(function* () {
      const { base } = yield* makeBaseProvider({ version: "1.6.4" });
      const { service } = yield* makeInstallation("1.6.4");
      const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
        binaryPath: "/opt/custom/agy",
      }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

      const snapshot = yield* wrapped.getSnapshot;
      expect(snapshot.versionAdvisory).toEqual({
        status: "current",
        currentVersion: "1.6.4",
        latestVersion: "1.6.4",
        updateCommand: null,
        canUpdate: false,
        canInstallVersion: false,
        checkedAt: baseProvider.checkedAt,
        message: null,
      });
    }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect("omits versionAdvisory when enableProviderUpdateChecks is false", () =>
    Effect.gen(function* () {
      const { base } = yield* makeBaseProvider({ version: "1.5.24" });
      const { service, manifestFetches } = yield* makeInstallation("1.6.4");
      const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
        binaryPath: "/opt/custom/agy",
      }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

      expect((yield* wrapped.getSnapshot).versionAdvisory).toBeUndefined();
      expect((yield* wrapped.refresh).versionAdvisory).toBeUndefined();
      yield* Effect.yieldNow;
      expect(yield* manifestFetches).toBe(0);
    }).pipe(
      Effect.scoped,
      Effect.provide(testLayer(settingsWith({ enableProviderUpdateChecks: false }))),
    ),
  );

  it.effect(
    "omits versionAdvisory when latestVersion is null, installed is false, or version is null/unknown",
    () =>
      Effect.gen(function* () {
        for (const testCase of [
          { snapshot: { version: "1.5.24", installed: true }, latest: null },
          { snapshot: { version: "1.5.24", installed: false }, latest: "1.6.4" },
          { snapshot: { version: null, installed: true }, latest: "1.6.4" },
          { snapshot: { version: "", installed: true }, latest: "1.6.4" },
          { snapshot: { version: "unknown", installed: true }, latest: "1.6.4" },
        ] as const) {
          const { base } = yield* makeBaseProvider(testCase.snapshot);
          const { service } = yield* makeInstallation(testCase.latest);
          const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
            binaryPath: "/opt/custom/agy",
          }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

          expect((yield* wrapped.getSnapshot).versionAdvisory).toBeUndefined();
        }
      }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect(
    "emits updated snapshots on streamChanges when latestVersionChanges arrives after initial null and clears when reset to null",
    () =>
      Effect.gen(function* () {
        const { base } = yield* makeBaseProvider({ version: "1.5.24" });
        const { service, setLatestVersion } = yield* makeInstallation(null);
        const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
          binaryPath: "/opt/custom/agy",
        }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

        expect((yield* wrapped.getSnapshot).versionAdvisory).toBeUndefined();

        const nextTwo = yield* Effect.forkChild(
          wrapped.streamChanges.pipe(Stream.take(2), Stream.runCollect),
        );
        yield* Effect.yieldNow;
        yield* setLatestVersion("1.6.4");
        yield* Effect.yieldNow;
        yield* setLatestVersion(null);

        const emitted = yield* Fiber.join(nextTwo);
        expect(emitted).toHaveLength(2);
        expect(emitted[0]?.versionAdvisory).toMatchObject({
          status: "behind_latest",
          currentVersion: "1.5.24",
          latestVersion: "1.6.4",
          canUpdate: false,
          canInstallVersion: false,
        });
        expect(emitted[0]?.versionAdvisory?.message).toContain("/opt/custom/agy");
        expect(emitted[1]?.versionAdvisory).toBeUndefined();
      }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect(
    "emits updated snapshots on streamChanges when enableProviderUpdateChecks toggles off and back on",
    () =>
      Effect.gen(function* () {
        const { host, setSettings } = yield* makeLiveSettingsHost(DEFAULT_SERVER_SETTINGS);
        const { base } = yield* makeBaseProvider({ version: "1.5.24" });
        const { service } = yield* makeInstallation("1.6.4").pipe(
          Effect.provideService(ProviderHost.ProviderHost, host),
        );
        const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
          binaryPath: "/opt/custom/agy",
        }).pipe(
          Effect.provideService(ProviderHost.ProviderHost, host),
          Effect.provideService(AntigravityInstallation.AntigravityInstallation, service),
        );

        expect((yield* wrapped.getSnapshot).versionAdvisory?.status).toBe("behind_latest");

        const nextTwo = yield* Effect.forkChild(
          wrapped.streamChanges.pipe(Stream.take(2), Stream.runCollect),
        );
        yield* Effect.yieldNow;
        yield* setSettings(settingsWith({ enableProviderUpdateChecks: false }));
        yield* Effect.yieldNow;
        yield* setSettings(settingsWith({ enableProviderUpdateChecks: true }));

        const emitted = yield* Fiber.join(nextTwo);
        expect(emitted).toHaveLength(2);
        expect(emitted[0]?.versionAdvisory).toBeUndefined();
        expect(emitted[1]?.versionAdvisory?.status).toBe("behind_latest");
      }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect(
    "applies versionAdvisory via overlay for non-OAuth (gemini-api-key) with custom binaryPath without running /usage",
    () =>
      Effect.gen(function* () {
        const { base } = yield* makeBaseProvider({
          version: "1.5.24",
          auth: { status: "authenticated", type: "gemini-api-key" },
        });
        const { service } = yield* makeInstallation("1.6.4");
        let prepareCalls = 0;
        const prepare = () =>
          Effect.suspend(() => {
            prepareCalls += 1;
            return Effect.die("never spawned");
          });

        const result = yield* overlay(
          base,
          { authMethod: "gemini-api-key", binaryPath: "/usr/local/bin/agy" },
          prepare,
          {},
        ).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

        expect(result.snapshot).toBeDefined();
        yield* TestClock.adjust("15 minutes");
        yield* Effect.yieldNow;
        expect(prepareCalls).toBe(0);
        expect(result.snapshot?.checksOnInterval).toBeUndefined();

        const snapshot = yield* result.snapshot!.getSnapshot;
        expect(snapshot.versionAdvisory).toMatchObject({
          status: "behind_latest",
          currentVersion: "1.5.24",
          latestVersion: "1.6.4",
          canUpdate: false,
          canInstallVersion: false,
        });
        expect(snapshot.versionAdvisory?.message).toContain("/usr/local/bin/agy");
      }).pipe(
        Effect.scoped,
        Effect.provide(
          Layer.mergeAll(
            testLayer(
              settingsWith({
                providerInstances: {
                  antigravity: { driver: "antigravity", usageAccess: "allowed" },
                },
              }),
            ),
            backgroundPolicyLayer(true),
          ),
        ),
      ),
  );

  it.effect(
    "applies both /usage limits and versionAdvisory via overlay for OAuth with custom binaryPath",
    () =>
      Effect.gen(function* () {
        const { base } = yield* makeBaseProvider({ version: "1.5.24" });
        const { service } = yield* makeInstallation("1.6.4");
        let prepareCalls = 0;
        const prepare = () =>
          Effect.suspend(() => {
            prepareCalls += 1;
            return Effect.die("not spawned in this test");
          });

        const result = yield* overlay(
          base,
          { authMethod: "oauth-personal", binaryPath: "/opt/custom/agy" },
          prepare,
          {},
        ).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

        expect(result.snapshot).toBeDefined();
        expect(yield* result.snapshot!.checksOnInterval!).toBe(false);
        yield* TestClock.adjust("10 minutes");
        yield* Effect.yieldNow;
        expect(prepareCalls).toBe(1);

        const snapshot = yield* result.snapshot!.getSnapshot;
        expect(snapshot.usageLimits?.unavailable?.reason).toBe("probeFailed");
        expect(snapshot.versionAdvisory).toMatchObject({
          status: "behind_latest",
          currentVersion: "1.5.24",
          latestVersion: "1.6.4",
          canUpdate: false,
          canInstallVersion: false,
        });
      }).pipe(
        Effect.scoped,
        Effect.provide(
          Layer.mergeAll(
            testLayer(
              settingsWith({
                providerInstances: {
                  antigravity: { driver: "antigravity", usageAccess: "allowed" },
                },
              }),
            ),
            backgroundPolicyLayer(true),
          ),
        ),
      ),
  );

  it.effect(
    "leaves snapshot untouched when binaryPath is empty or versionAdvisory is already present",
    () =>
      Effect.gen(function* () {
        const { base } = yield* makeBaseProvider({ version: "1.5.24" });
        const { service } = yield* makeInstallation("1.6.4");
        const prepare = () => Effect.die("never spawned");

        const emptyOverlay = yield* overlay(
          base,
          { authMethod: "gemini-api-key", binaryPath: "   " },
          prepare,
          {},
        ).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));
        expect(emptyOverlay).toEqual({});

        const existingAdvisory = createProviderVersionAdvisory({
          driver: DRIVER,
          currentVersion: "1.5.24",
          latestVersion: "9.9.9",
          checkedAt: baseProvider.checkedAt,
        });
        const { base: withExisting } = yield* makeBaseProvider({
          version: "1.5.24",
          versionAdvisory: existingAdvisory,
        });
        const wrapped = yield* withCustomBinaryVersionAdvisory(withExisting, {
          binaryPath: "/opt/custom/agy",
        }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));
        expect((yield* wrapped.getSnapshot).versionAdvisory).toEqual(existingAdvisory);

        // Without AntigravityInstallation in context, returns base untouched.
        const withoutService = yield* withCustomBinaryVersionAdvisory(base, {
          binaryPath: "/opt/custom/agy",
        });
        expect(withoutService).toBe(base);
      }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );

  it.effect("decorates base streamChanges emissions with the custom binary advisory", () =>
    Effect.gen(function* () {
      const { base, publish } = yield* makeBaseProvider({ version: null });
      const { service } = yield* makeInstallation("1.6.4");
      const wrapped = yield* withCustomBinaryVersionAdvisory(base, {
        binaryPath: "/opt/custom/agy",
      }).pipe(Effect.provideService(AntigravityInstallation.AntigravityInstallation, service));

      const next = yield* Effect.forkChild(Stream.runHead(wrapped.streamChanges));
      yield* Effect.yieldNow;
      yield* publish({ version: "1.5.24" });

      const emitted = yield* Fiber.join(next);
      expect(Option.isSome(emitted)).toBe(true);
      if (Option.isSome(emitted)) {
        expect(emitted.value.versionAdvisory?.status).toBe("behind_latest");
        expect(emitted.value.versionAdvisory?.message).toContain("/opt/custom/agy");
      }
    }).pipe(Effect.scoped, Effect.provide(testLayer())),
  );
});
