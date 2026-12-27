import { assert, describe, it } from "@effect/vitest";
import type {
  DesktopTelemetryRequestDesktopUpdate,
  DesktopUpdateStatusReport,
} from "@t3tools/contracts/resourceTelemetry";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as DesktopTelemetryPublisher from "../telemetry/DesktopTelemetryPublisher.ts";
import * as DesktopRemoteUpdates from "./DesktopRemoteUpdates.ts";
import * as DesktopUpdates from "./DesktopUpdates.ts";
import { makeHarness } from "./updatesTestHarness.ts";

const build = (fork: number) => `0.1.18-nightly.20261222.6600.fork.${fork}`;
const RUNNING = build(14);

/** Asks for each version in turn, as one server does, and returns the desktop app's answers. */
const ask = (harness: ReturnType<typeof makeHarness>, targetVersions: ReadonlyArray<string>) =>
  Effect.scoped(
    Effect.gen(function* () {
      const requests = yield* Queue.unbounded<DesktopTelemetryRequestDesktopUpdate>();
      const terminals = yield* Queue.unbounded<DesktopUpdateStatusReport>();
      const updates = yield* DesktopUpdates.DesktopUpdates;
      yield* updates.configure;
      yield* DesktopRemoteUpdates.listen.pipe(
        Effect.provideService(
          DesktopTelemetryPublisher.DesktopTelemetryPublisher,
          DesktopTelemetryPublisher.DesktopTelemetryPublisher.of({
            latest: Effect.succeedNone,
            changes: Stream.empty,
            encoded: Stream.empty,
            handleControlForSource: () => Effect.void,
            removeControlSource: () => Effect.void,
            publishUpdateReport: (report) =>
              report.outcome === undefined
                ? Effect.void
                : Queue.offer(terminals, report).pipe(Effect.asVoid),
            updateRequests: Stream.fromQueue(requests),
            updateCommits: Stream.empty,
            updateCancellations: Stream.empty,
          }),
        ),
      );
      return yield* Effect.forEach(targetVersions, (targetVersion, index) =>
        Effect.gen(function* () {
          yield* Queue.offer(requests, {
            version: 1,
            type: "requestDesktopUpdate",
            requestId: `request-${index}`,
            targetVersion,
          });
          // A check refused while the last one still holds its reservation retries on the clock.
          yield* TestClock.adjust("1 second");
          const report = yield* Queue.take(terminals);
          return [report.outcome, report.reason ?? report.state.downloadedVersion];
        }),
      );
    }),
  ).pipe(Effect.provide(Layer.merge(TestClock.layer(), harness.layer)));

// The answers apps/server/src/fork/newestSystemBuild.ts relies on: it asks for the running version
// after "found no build", and after "already in progress" to get back what that prepared.
describe("a release without a build for this system", () => {
  it.effect("offers the newest build that exists once asked from the running version", () => {
    const harness = makeHarness({
      appVersion: RUNNING,
      checkForUpdates: Effect.sync(() => harness.emit("update-available", { version: build(15) })),
      downloadUpdate: Effect.sync(() => harness.emit("update-downloaded", { version: build(15) })),
    });
    return Effect.gen(function* () {
      assert.deepEqual(yield* ask(harness, [build(16), RUNNING, build(16), RUNNING]), [
        ["failed", `The desktop app found no build of ${build(16)}.`],
        ["ready-to-install", build(15)],
        ["failed", "A prepared desktop update is already in progress."],
        ["ready-to-install", build(15)],
      ]);
      assert.equal(harness.downloadCount(), 1);
    });
  });

  it.effect("is up to date when the feed has nothing newer than the running build", () => {
    const harness = makeHarness({
      appVersion: RUNNING,
      checkForUpdates: Effect.sync(() => harness.emit("update-not-available")),
    });
    return Effect.gen(function* () {
      assert.deepEqual(yield* ask(harness, [build(16), RUNNING]), [
        ["failed", `The desktop app found no build of ${build(16)}.`],
        ["up-to-date", null],
      ]);
      assert.equal(harness.downloadCount(), 0);
    });
  });

  it.effect("refuses a build older than the running one, even when it is downloaded", () => {
    const harness = makeHarness({
      appVersion: RUNNING,
      checkForUpdates: Effect.sync(() => harness.emit("update-available", { version: build(13) })),
      downloadUpdate: Effect.sync(() => harness.emit("update-downloaded", { version: build(13) })),
    });
    return Effect.gen(function* () {
      assert.deepEqual(yield* ask(harness, [RUNNING]), [
        ["failed", `The desktop app found no build of ${RUNNING}.`],
      ]);
    });
  });
});
