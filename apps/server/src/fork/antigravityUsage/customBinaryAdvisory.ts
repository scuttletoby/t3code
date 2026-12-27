/**
 * Fork: surfaces a manual-only version advisory for Antigravity instances configured with a custom
 * `binaryPath`. Upstream skips `withVersionAdvisory` when `binaryPath` is set so managed updates
 * stay off, which leaves outdated custom binaries looking up to date.
 */
import { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { type AntigravitySettings } from "@t3tools/contracts/settings";
import * as ProviderHost from "@t3tools/provider-core/server/ProviderHost";
import {
  createProviderVersionAdvisory,
  makeManualOnlyProviderMaintenanceCapabilities,
} from "@t3tools/provider-core/server/maintenanceResolver";
import type { ManagedServerProvider } from "@t3tools/provider-core/server/snapshot";
import { parseSemver } from "@t3tools/shared/semver";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Scope from "effect/Scope";
import * as Stream from "effect/Stream";

import * as AntigravityInstallation from "../../provider/AntigravityInstallation.ts";

const DRIVER = ProviderDriverKind.make("antigravity");

const distinctFromInitial = <A>(
  readInitial: Effect.Effect<A>,
  changes: Stream.Stream<A>,
): Stream.Stream<A> =>
  Stream.unwrap(
    readInitial.pipe(
      Effect.map((initial) =>
        changes.pipe(
          Stream.mapAccum(
            () => initial,
            (previous, next): readonly [A, ReadonlyArray<A>] =>
              Object.is(previous, next) ? [previous, []] : [next, [next]],
          ),
        ),
      ),
    ),
  );

function knownSemver(version: string | null | undefined): string | null {
  const trimmed = version?.trim();
  return trimmed && parseSemver(trimmed) !== null ? trimmed : null;
}

/**
 * Wraps `base` when `settings.binaryPath` is non-empty so snapshots carry a manual-only
 * `versionAdvisory` against `AntigravityInstallation.latestVersion`. Leaves snapshots untouched
 * when `binaryPath` is empty, `AntigravityInstallation` is absent, or `versionAdvisory` is already
 * present.
 */
export const withCustomBinaryVersionAdvisory = Effect.fn(
  "ForkAntigravityCustomBinaryAdvisory.wrap",
)(function* (
  base: ManagedServerProvider,
  settings: Partial<Pick<AntigravitySettings, "binaryPath" | "enabled">>,
): Effect.fn.Return<ManagedServerProvider, never, Scope.Scope | ProviderHost.ProviderHost> {
  const customBinaryPath = settings.binaryPath?.trim() ?? "";
  if (customBinaryPath === "") {
    return base;
  }

  const installationOption = yield* Effect.serviceOption(
    AntigravityInstallation.AntigravityInstallation,
  );
  if (Option.isNone(installationOption)) {
    return base;
  }
  const installation = installationOption.value;
  const host = yield* ProviderHost.ProviderHost;
  const scope = yield* Effect.scope;
  const maintenanceCapabilities = makeManualOnlyProviderMaintenanceCapabilities({
    provider: DRIVER,
    packageName: null,
    installPath: customBinaryPath,
  });

  const updateChecksEnabled = host.settings.get.pipe(
    Effect.map((current) => current.enableProviderUpdateChecks),
    Effect.orElseSucceed(() => true),
  );

  const triggerUpdateCheck = updateChecksEnabled.pipe(
    Effect.flatMap((checksEnabled) => {
      if (!checksEnabled || settings.enabled === false) return Effect.void;
      return base.getSnapshot.pipe(
        Effect.flatMap((current) =>
          current.enabled
            ? Effect.forkIn(installation.checkForUpdate, scope).pipe(Effect.asVoid)
            : Effect.void,
        ),
      );
    }),
  );

  const decorate = Effect.fn("ForkAntigravityCustomBinaryAdvisory.decorate")(function* (
    snapshot: ServerProvider,
  ): Effect.fn.Return<ServerProvider> {
    if (snapshot.versionAdvisory !== undefined || !snapshot.installed) {
      return snapshot;
    }
    const currentVersion = knownSemver(snapshot.version);
    if (currentVersion === null) {
      return snapshot;
    }
    const [checksEnabled, rawLatestVersion] = yield* Effect.all([
      updateChecksEnabled,
      installation.latestVersion,
    ]);
    const latestVersion = rawLatestVersion?.trim() || null;
    if (!checksEnabled || latestVersion === null) {
      return snapshot;
    }
    return {
      ...snapshot,
      versionAdvisory: createProviderVersionAdvisory({
        driver: DRIVER,
        currentVersion,
        latestVersion,
        checkedAt: snapshot.checkedAt,
        maintenanceCapabilities,
      }),
    };
  });

  // Upstream skips `checkForUpdate` when `binaryPath` is set, so trigger the rate-limited
  // manifest check here on startup, refresh, and when update checks are re-enabled.
  yield* triggerUpdateCheck;

  const advisoryChangeTriggers = Stream.merge(
    distinctFromInitial(installation.latestVersion, installation.latestVersionChanges),
    distinctFromInitial(
      updateChecksEnabled,
      host.settings.changes.pipe(Stream.map((current) => current.enableProviderUpdateChecks)),
    ).pipe(Stream.tap((checksEnabled) => (checksEnabled ? triggerUpdateCheck : Effect.void))),
  );

  return {
    ...base,
    getSnapshot: base.getSnapshot.pipe(Effect.flatMap(decorate)),
    refresh: base.refresh.pipe(
      Effect.tap(() => triggerUpdateCheck),
      Effect.flatMap(decorate),
    ),
    streamChanges: Stream.merge(
      base.streamChanges,
      advisoryChangeTriggers.pipe(Stream.mapEffect(() => base.getSnapshot)),
    ).pipe(Stream.mapEffect(decorate)),
  } satisfies ManagedServerProvider;
});
