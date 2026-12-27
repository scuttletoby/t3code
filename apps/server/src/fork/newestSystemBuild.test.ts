import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { type DesktopUpdateState } from "@t3tools/contracts/ipc";
import { type DesktopUpdateStatusReport } from "@t3tools/contracts/resourceTelemetry";
import { nothingNewerVersion } from "@t3tools/contracts/rpc";
import { type ServerSelfUpdateInput } from "@t3tools/contracts/server";
import { compareSemverVersions } from "@t3tools/shared/semver";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";

import type { ServerSelfUpdate } from "../cloud/selfUpdate.ts";
import * as ServerConfig from "../config.ts";
import * as DesktopAppUpdate from "../desktopUpdate/DesktopAppUpdate.ts";
import * as DesktopTelemetryReceiver from "../resourceTelemetry/DesktopTelemetryReceiver.ts";
import { installsNewestSystemBuild, tellClients } from "./newestSystemBuild.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";

const build = (fork: number) => `0.1.18-nightly.20261222.6600.fork.${fork}`;
const RUNNING = build(14);

/**
 * The server's real desktop update, with a desktop app that answers as DesktopRemoteUpdates does
 * (forkRemoteUpdateNoBuild.test.ts in apps/desktop holds the real one to these answers).
 */
const makeHost = Effect.fn("test.make_host")(function* (options: {
  /** The newest build the feed names for this system. */
  readonly newest: string;
  readonly downloadFailure?: string;
}) {
  const asked: Array<DesktopTelemetryReceiver.DesktopUpdateTarget | undefined> = [];
  const reports = yield* Queue.unbounded<DesktopUpdateStatusReport>();
  let latest = Option.none<DesktopUpdateStatusReport>();
  const hasNewer = compareSemverVersions(options.newest, RUNNING) > 0;
  const state: DesktopUpdateState = {
    enabled: true,
    status: hasNewer ? "downloaded" : "up-to-date",
    channel: "nightly",
    currentVersion: RUNNING,
    hostArch: "arm64",
    appArch: "arm64",
    runningUnderArm64Translation: false,
    availableVersion: hasNewer ? options.newest : null,
    downloadedVersion: hasNewer ? options.newest : null,
    releaseNotes: [],
    downloadPercent: null,
    checkedAt: null,
    message: null,
    errorContext: null,
    canRetry: false,
    omittedReleaseCount: 0,
  };
  let preparedFor: string | undefined;
  const answer = (targetVersion: string) => {
    if (preparedFor !== undefined && preparedFor !== targetVersion) {
      return {
        outcome: "failed" as const,
        reason: "A prepared desktop update is already in progress.",
      };
    }
    if (options.downloadFailure !== undefined) {
      return { outcome: "failed" as const, reason: options.downloadFailure };
    }
    if (compareSemverVersions(hasNewer ? options.newest : RUNNING, targetVersion) < 0) {
      return {
        outcome: "failed" as const,
        reason: `The desktop app found no build of ${targetVersion}.`,
      };
    }
    if (!hasNewer) return { outcome: "up-to-date" as const };
    preparedFor = targetVersion;
    return { outcome: "ready-to-install" as const };
  };
  const config = yield* ServerConfig.ServerConfig.pipe(
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3code-newest-system-build-" }),
    ),
  );
  const receiverLayer = DesktopTelemetryReceiver.layerTest({
    requestDesktopUpdate: (requestId, target) => {
      asked.push(target);
      const report: DesktopUpdateStatusReport = {
        version: 1,
        type: "desktopUpdateStatus",
        requestId,
        ...answer(target?.targetVersion ?? RUNNING),
        state,
      };
      latest = Option.some(report);
      return Queue.offer(reports, report).pipe(Effect.asVoid);
    },
    desktopUpdates: Effect.sync(() => ({ latest, changes: Stream.fromQueue(reports) })),
  });
  const desktop = yield* DesktopAppUpdate.make().pipe(
    Effect.provide(
      Layer.mergeAll(
        receiverLayer,
        ServerConfig.layer({ ...config, mode: "desktop", desktopTelemetryControlFd: 5 }),
      ),
    ),
  );
  const upstream = {
    update: (input: ServerSelfUpdateInput) =>
      desktop.run(() => Effect.void, {
        targetVersion: input.targetVersion,
        ...(input.channel === undefined ? {} : { channel: input.channel }),
      }),
  } as unknown as ServerSelfUpdate["Service"];
  const views = yield* OwnerViews.OwnerViews;
  return {
    asked,
    update: installsNewestSystemBuild(
      upstream,
      RUNNING,
      tellClients.pipe(
        Effect.provide(receiverLayer),
        Effect.provideService(OwnerViews.OwnerViews, views),
      ),
    ).update,
    /** What a client's read says about offering this machine an update. */
    read: OwnerViews.read({ view: "newestBuild" }),
    /** The desktop app's hourly check, which reports what its feed names now. */
    check: (newer: string | null) =>
      Effect.sync(() => {
        latest = Option.some({
          version: 1,
          type: "desktopUpdateStatus",
          state: { ...state, status: newer ? "available" : "up-to-date", availableVersion: newer },
        });
      }),
  };
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer, OwnerViews.layer))(
  "update to a release without a build for this system",
  (it) => {
    it.effect("installs the newest build there is, each time it is asked", () =>
      Effect.gen(function* () {
        const host = yield* makeHost({ newest: build(15) });
        for (const _ of ["first", "again"]) {
          expect(yield* host.update({ targetVersion: build(16) })).toEqual({
            targetVersion: build(15),
            method: "desktop-app",
            desktopUpdateToken: expect.any(String),
          });
        }
      }),
    );

    it.effect("says it is up to date, and tells clients so until a newer build appears", () =>
      Effect.gen(function* () {
        const host = yield* makeHost({ newest: RUNNING });
        // Not asked yet: a release newer than its last hourly check must still be offered.
        expect(yield* host.read).toEqual({ view: "unavailable", why: "not_run" });
        const error = yield* host.update({ targetVersion: build(16) }).pipe(Effect.flip);
        expect(error.reason).toBe(
          `The T3 Code desktop app on this machine is already up to date on ${RUNNING}.`,
        );
        // The words apps read the answer from.
        expect(nothingNewerVersion(error)).toBe(RUNNING);
        const read = (nothingNewer: boolean) => ({ view: "newestBuild", read: { nothingNewer } });
        expect(yield* host.read).toEqual(read(true));
        yield* host.check(null);
        expect(yield* host.read).toEqual(read(true));
        yield* host.check(build(16));
        expect(yield* host.read).toEqual(read(false));
      }),
    );

    it.effect("asks once for a release that has a build, or that fails for a real reason", () =>
      Effect.gen(function* () {
        const normal = yield* makeHost({ newest: build(16) });
        expect((yield* normal.update({ targetVersion: build(16) })).targetVersion).toBe(build(16));
        expect(normal.asked).toEqual([{ targetVersion: build(16) }]);

        const reason = "sha512 checksum mismatch";
        const broken = yield* makeHost({ newest: build(16), downloadFailure: reason });
        const error = yield* broken.update({ targetVersion: build(16) }).pipe(Effect.flip);
        expect(error.reason).toBe(reason);
        expect(nothingNewerVersion(error)).toBeNull();
        expect(broken.asked).toHaveLength(1);
      }),
    );

    // The database was checked against the switch's own release only.
    it.effect("never swaps the release of a track switch", () =>
      Effect.gen(function* () {
        const host = yield* makeHost({ newest: build(15) });
        const error = yield* host
          .update({ targetVersion: build(16), channel: "nightly" })
          .pipe(Effect.flip);
        expect(error.reason).toBe(`The desktop app found no build of ${build(16)}.`);
        expect(host.asked).toHaveLength(1);
      }),
    );
  },
);
