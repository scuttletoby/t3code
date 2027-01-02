import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import * as TestClock from "effect/testing/TestClock";

import * as EffectOutbox from "./orchestration-v2/EffectOutbox.ts";
import * as EffectWorker from "./orchestration-v2/EffectWorker.ts";
import {
  EXPIRED_LIFT_RETRY_MS,
  MACHINE_DRAIN_FILE,
  makeFileDrainStore,
  makeFileUpdateHoldStore,
  makeWorkAdmissionGate,
  memoryDrainStore,
  memoryUpdateHoldStore,
  UPDATE_HOLD_MARKER_FILE,
  UpdateHoldMarkerError,
  UPDATE_HOLD_MAX_AGE_MS,
  type UpdateHoldStore,
  WORK_ADMISSION_CONSUMERS,
  WorkAdmission,
  type WorkAdmissionGate,
} from "./workAdmission.ts";

// Two slots in each of the daemon's effect lanes; a held gate keeps one waiting claim per slot.
const lanes = Object.fromEntries(
  EffectOutbox.EFFECT_LANES.map((lane) => [lane, { concurrency: 2 }]),
);
const SLOTS = 2 * EffectOutbox.EFFECT_LANES.length;

const settle = Effect.gen(function* () {
  for (let i = 0; i < 20; i++) yield* Effect.yieldNow;
});

describe("WorkAdmission", () => {
  it.effect("holds new work until released and counts work already admitted", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      const running = yield* Effect.forkChild(gate.admit(Effect.never));
      yield* settle;
      expect(yield* gate.hold).toBe(1);
      const ran = yield* Ref.make(false);
      const waiting = yield* Effect.forkChild(gate.admit(Ref.set(ran, true)));
      yield* settle;
      expect(yield* Ref.get(ran)).toBe(false);
      yield* Fiber.interrupt(running);
      expect(yield* gate.inFlight).toBe(0);
      yield* gate.release;
      yield* Fiber.join(waiting);
      expect(yield* Ref.get(ran)).toBe(true);
      expect(yield* gate.inFlight).toBe(0);
    }),
  );

  it.effect("defaults to a pass-through that says it does not hold", () =>
    Effect.gen(function* () {
      const gate = yield* WorkAdmission;
      expect(gate.enforced).toBe(false);
      expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
      // Nothing uses it, so an automatic update refuses to hold it.
      expect(yield* gate.missingConsumers).toEqual(WORK_ADMISSION_CONSUMERS);
    }),
  );

  it.effect("stops the outbox daemon from claiming effects while held", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      const claims = yield* Ref.make(0);
      const worker = EffectWorker.OrchestrationEffectWorkerV2.of({
        awaitWork: () => Effect.never,
        runOnce: () => Ref.update(claims, (count) => count + 1).pipe(Effect.as(false)),
        runRecoveryOnce: Effect.succeed(false),
        nextClaimableAt: () => Effect.succeedNone,
        drain: () => Effect.succeed(0),
      });
      yield* gate.hold;
      expect(yield* gate.missingConsumers).toContain("outbox");
      const daemon = yield* Effect.forkChild(
        EffectWorker.runDaemonWithOptions({ lanes }).pipe(
          Effect.provideService(EffectWorker.OrchestrationEffectWorkerV2, worker),
          Effect.provideService(WorkAdmission, gate),
        ),
      );
      yield* settle;
      expect(yield* Ref.get(claims)).toBe(0);
      // The daemon says it claims through this gate.
      expect(yield* gate.missingConsumers).not.toContain("outbox");
      yield* gate.release;
      yield* settle;
      expect(yield* Ref.get(claims)).toBe(SLOTS);
      yield* Fiber.interrupt(daemon);
    }),
  );

  it.effect("a hold longer than the slot wait keeps one waiting claim per slot", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      const claims = yield* Ref.make(0);
      const worker = EffectWorker.OrchestrationEffectWorkerV2.of({
        awaitWork: () => Effect.never,
        runOnce: () => Ref.update(claims, (count) => count + 1).pipe(Effect.as(false)),
        runRecoveryOnce: Effect.succeed(false),
        nextClaimableAt: () => Effect.succeedNone,
        drain: () => Effect.succeed(0),
      });
      yield* gate.hold;
      const daemon = yield* Effect.forkChild(
        EffectWorker.runDaemonWithOptions({
          lanes,
          livenessPollIntervalMs: 3_600_000,
        }).pipe(
          Effect.provideService(EffectWorker.OrchestrationEffectWorkerV2, worker),
          Effect.provideService(WorkAdmission, gate),
        ),
      );
      // Several 30-second slot waits pass while the gate is held.
      for (let i = 0; i < 5; i++) {
        yield* settle;
        yield* TestClock.adjust("31 seconds");
      }
      yield* settle;
      expect(yield* Ref.get(claims)).toBe(0);
      yield* gate.release;
      yield* settle;
      // One claim per slot, not one more for every wait that passed.
      expect(yield* Ref.get(claims)).toBe(SLOTS);
      yield* Fiber.interrupt(daemon);
    }),
  );

  it.effect("tells startup about a fresh update marker only, and release removes it", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      const heldAt = DateTime.makeUnsafe(10 * 60_000);
      yield* TestClock.setTime(DateTime.toEpochMillis(heldAt));
      expect(yield* gate.heldForUpdate).toBeUndefined();
      yield* gate.hold;
      yield* gate.markHeldForUpdate({ heldAt: DateTime.formatIso(heldAt), targetVersion: "2" });
      yield* TestClock.adjust(UPDATE_HOLD_MAX_AGE_MS);
      expect(yield* gate.heldForUpdate).toEqual({
        heldAt,
        runs: undefined,
        started: new Set(),
      });
      // Work released here must not be started again by some later startup.
      yield* gate.release;
      expect(yield* marker.current).toBeUndefined();
    }),
  );

  it.effect("removes a stale or invalid marker and reads it as none", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      const heldAt = DateTime.makeUnsafe(10 * 60_000);
      yield* TestClock.setTime(DateTime.toEpochMillis(heldAt) + UPDATE_HOLD_MAX_AGE_MS + 1);
      // Older than the maximum, it is left over from a hold that ended without clearing it.
      yield* marker.write({ heldAt: DateTime.formatIso(heldAt), targetVersion: "2" });
      expect(yield* gate.heldForUpdate).toBeUndefined();
      expect(yield* marker.current).toBeUndefined();
      yield* marker.set("invalid");
      expect(yield* gate.heldForUpdate).toBeUndefined();
      expect(yield* marker.current).toBeUndefined();
      yield* marker.write({ heldAt: "not a time", targetVersion: "2" });
      expect(yield* gate.heldForUpdate).toBeUndefined();
      expect(yield* marker.current).toBeUndefined();
      // Nothing to record against once no fresh marker was read.
      expect((yield* Effect.flip(gate.recordHeldRunsStarted(["run-1"])))._tag).toBe(
        "UpdateHoldMarkerError",
      );
    }),
  );

  it.effect("records the kept runs once and what was started, and finishing settles", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      const hold = { heldAt: DateTime.formatIso(yield* DateTime.now), targetVersion: "2" };
      // An old-format marker: no runs, nothing started.
      yield* marker.write(hold);
      expect(yield* gate.heldWorkSettled).toBe(false);
      expect((yield* gate.heldForUpdate)?.runs).toBeUndefined();
      yield* gate.recordHeldRuns(["run-1", "run-2"]);
      // A later startup keeps the first list: that is the database the hold left.
      yield* gate.recordHeldRuns(["run-1", "run-2", "run-3"]);
      yield* gate.recordHeldRunsStarted(["run-1"]);
      yield* gate.recordHeldRunsStarted(["run-1"]);
      expect(yield* marker.current).toEqual({
        ...hold,
        runs: ["run-1", "run-2"],
        started: ["run-1"],
      });
      // What the next startup reads.
      const again = yield* makeWorkAdmissionGate({ marker });
      expect(yield* again.heldForUpdate).toMatchObject({
        runs: new Set(["run-1", "run-2"]),
        started: new Set(["run-1"]),
      });
      yield* gate.finishHeldWork;
      expect(yield* marker.current).toBeUndefined();
      expect(yield* gate.heldWorkSettled).toBe(true);
      // The pass-through holds nothing, so nothing waits for it.
      expect(yield* (yield* WorkAdmission).heldWorkSettled).toBe(true);
    }),
  );

  it.effect("runs the held-work starter that recovery set, and nothing without one", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      yield* gate.startHeldWork;
      const runs = yield* Ref.make(0);
      yield* gate.setHeldWorkStarter(Ref.update(runs, (count) => count + 1));
      yield* gate.startHeldWork;
      expect(yield* Ref.get(runs)).toBe(1);
    }),
  );

  it.effect("keeps the update marker beside the launcher state and survives a bad file", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const baseDir = yield* fs.makeTempDirectoryScoped();
      const store = yield* makeFileUpdateHoldStore(baseDir);
      expect(yield* store.read).toBeUndefined();
      const hold = { heldAt: "2026-01-01T00:00:00.000Z", targetVersion: "2" };
      yield* store.write(hold);
      const file = path.join(baseDir, "runtime", UPDATE_HOLD_MARKER_FILE);
      expect(yield* fs.exists(file)).toBe(true);
      expect(yield* fs.exists(`${file}.tmp`)).toBe(false);
      expect(yield* (yield* makeFileUpdateHoldStore(baseDir)).read).toEqual(hold);
      const withRuns = { ...hold, runs: ["run-1"], started: [] };
      yield* store.write(withRuns);
      expect(yield* store.read).toEqual(withRuns);
      // Unknown fields from a newer version do not make it invalid.
      yield* fs.writeFileString(file, JSON.stringify({ ...hold, later: 1 }));
      expect(yield* store.read).toMatchObject(hold);
      yield* fs.writeFileString(file, "{not json");
      expect(yield* store.read).toBe("invalid");
      yield* store.clear;
      yield* store.clear;
      expect(yield* fs.exists(file)).toBe(false);
    }).pipe(Effect.provide(NodeServices.layer)),
  );
  // Fork (go-live kit): `serve --hold-work`.
  it.effect(
    "holds from boot: admits nothing, and release, hold and the starter cannot open it",
    () =>
      Effect.gen(function* () {
        const marker = yield* memoryUpdateHoldStore;
        const hold = { heldAt: "2026-01-01T00:00:00.000Z", targetVersion: "9.9.9" };
        yield* marker.set(hold);
        const gate = yield* makeWorkAdmissionGate({ marker, heldFromBoot: true });
        expect(gate.heldFromBoot).toBe(true);
        expect(yield* gate.isHeld).toBe(true);
        const ran = yield* Ref.make(false);
        const waiting = yield* Effect.forkChild(gate.admit(Ref.set(ran, true)));
        const started = yield* Ref.make(false);
        yield* gate.setHeldWorkStarter(Ref.set(started, true));
        yield* gate.release;
        yield* gate.startHeldWork;
        expect(yield* gate.hold).toBe(0);
        yield* gate.release;
        yield* settle;
        expect(yield* Ref.get(ran)).toBe(false);
        expect(yield* Ref.get(started)).toBe(false);
        expect(yield* gate.isHeld).toBe(true);
        expect(yield* gate.inFlight).toBe(0);
        // The update marker stays for the next start without the flag.
        expect(yield* marker.current).toEqual(hold);
        yield* Fiber.interrupt(waiting);
      }),
  );

  it.effect("is open from boot without the flag, as before", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      expect(gate.heldFromBoot).toBe(false);
      expect(yield* gate.isHeld).toBe(false);
      expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
      expect((yield* WorkAdmission).heldFromBoot).toBe(false);
    }),
  );

  // Fork (issue 886): the update barrier.
  describe("update barrier", () => {
    const raise = { by: "golive", targetVersion: "2" };
    /** A gate after a startup that started what the last update held. */
    const startedGate = Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      yield* gate.finishHeldWork;
      return { marker, gate };
    });

    it.effect("holds the outbox: a message saved while it is up starts once, after lift", () =>
      Effect.gen(function* () {
        const { gate } = yield* startedGate;
        const saved = yield* Ref.make(0);
        const starts = yield* Ref.make(0);
        const worker = EffectWorker.OrchestrationEffectWorkerV2.of({
          awaitWork: () => Effect.never,
          runOnce: () =>
            Ref.modify(saved, (count): [boolean, number] =>
              count > 0 ? [true, count - 1] : [false, 0],
            ).pipe(
              Effect.tap((worked) =>
                worked ? Ref.update(starts, (count) => count + 1) : Effect.void,
              ),
            ),
          runRecoveryOnce: Effect.succeed(false),
          nextClaimableAt: () => Effect.succeedNone,
          drain: () => Effect.succeed(0),
        });
        yield* gate.raiseBarrier(raise);
        yield* Ref.set(saved, 1);
        const daemon = yield* Effect.forkChild(
          EffectWorker.runDaemonWithOptions({ lanes }).pipe(
            Effect.provideService(EffectWorker.OrchestrationEffectWorkerV2, worker),
            Effect.provideService(WorkAdmission, gate),
          ),
        );
        yield* settle;
        expect(yield* Ref.get(starts)).toBe(0);
        yield* gate.liftBarrier;
        yield* settle;
        expect(yield* Ref.get(starts)).toBe(1);
        yield* Fiber.interrupt(daemon);
      }),
    );

    it.effect(
      "raised twice is one barrier; lift removes the marker, and with none up does nothing",
      () =>
        Effect.gen(function* () {
          const { marker, gate } = yield* startedGate;
          expect(yield* gate.liftBarrier).toEqual({ lifted: false });
          const first = yield* gate.raiseBarrier(raise);
          expect(first.raised).toBe(true);
          const second = yield* gate.raiseBarrier({ by: "someone else", targetVersion: "3" });
          expect(second).toMatchObject({ raised: false, barrier: first.barrier });
          expect(yield* gate.barrier).toEqual(first.barrier);
          expect(yield* gate.isHeld).toBe(true);
          const written = {
            heldAt: first.barrier.raisedAt,
            targetVersion: "2",
            barrier: first.barrier,
          };
          expect(yield* marker.current).toEqual(written);
          // A stop now: the next startup reads it as a fresh update hold (step 3 keeps it up then).
          const next = yield* makeWorkAdmissionGate({ marker });
          expect(yield* next.heldForUpdate).toMatchObject({ runs: undefined });
          expect(yield* gate.liftBarrier).toMatchObject({ lifted: true, heldRuns: [] });
          expect(yield* marker.current).toBeUndefined();
          expect(yield* gate.isHeld).toBe(false);
          expect(yield* gate.barrier).toBeUndefined();
          expect(yield* gate.liftBarrier).toEqual({ lifted: false });
        }),
    );

    it.effect("an automatic update's release keeps it up, and its marker keeps the barrier", () =>
      Effect.gen(function* () {
        const { marker, gate } = yield* startedGate;
        const { barrier } = yield* gate.raiseBarrier(raise);
        yield* gate.hold;
        const hold = { heldAt: "2026-01-01T00:00:00.000Z", targetVersion: "5" };
        yield* gate.markHeldForUpdate(hold);
        expect(yield* marker.current).toEqual({ ...hold, barrier });
        yield* gate.release;
        const ran = yield* Ref.make(false);
        const waiting = yield* Effect.forkChild(gate.admit(Ref.set(ran, true)));
        yield* settle;
        expect(yield* Ref.get(ran)).toBe(false);
        expect(yield* marker.current).toEqual({ ...hold, barrier });
        yield* gate.liftBarrier;
        yield* Fiber.join(waiting);
        expect(yield* Ref.get(ran)).toBe(true);
        expect(yield* marker.current).toBeUndefined();
      }),
    );

    it.effect(
      "lifted while an automatic update holds: work stays held, its marker stays plain",
      () =>
        Effect.gen(function* () {
          const { marker, gate } = yield* startedGate;
          yield* gate.hold;
          const hold = { heldAt: "2026-01-01T00:00:00.000Z", targetVersion: "5" };
          yield* gate.markHeldForUpdate(hold);
          const { barrier } = yield* gate.raiseBarrier(raise);
          // The update's marker keeps its own start: the gate has been closed since then.
          expect(yield* marker.current).toEqual({ ...hold, barrier });
          yield* gate.liftBarrier;
          expect(yield* gate.isHeld).toBe(true);
          expect(yield* marker.current).toEqual(hold);
          yield* gate.release;
          expect(yield* gate.isHeld).toBe(false);
          expect(yield* marker.current).toBeUndefined();
        }),
    );

    it.effect(
      "is refused before startup started the last update's work, and under --hold-work",
      () =>
        Effect.gen(function* () {
          const marker = yield* memoryUpdateHoldStore;
          const hold = {
            heldAt: DateTime.formatIso(yield* DateTime.now),
            targetVersion: "2",
            runs: ["run-1"],
            started: [],
          };
          yield* marker.set(hold);
          const booting = yield* makeWorkAdmissionGate({ marker });
          yield* booting.heldForUpdate;
          const refusal = yield* Effect.flip(booting.raiseBarrier(raise));
          expect(refusal.reason).toBe("work held by the last update has not all started yet");
          expect(yield* booting.isHeld).toBe(false);
          expect(yield* marker.current).toEqual(hold);
          const heldFromBoot = yield* makeWorkAdmissionGate({ marker, heldFromBoot: true });
          expect((yield* Effect.flip(heldFromBoot.raiseBarrier(raise))).reason).toBe(
            "this server holds all work (--hold-work)",
          );
        }),
    );

    describe("boot behind it", () => {
      /** The outbox daemon on `gate`, with `saved` effects to claim (continuations, new turns). */
      const outboxOn = Effect.fn(function* (gate: WorkAdmissionGate, saved: number) {
        const left = yield* Ref.make(saved);
        const starts = yield* Ref.make(0);
        const worker = EffectWorker.OrchestrationEffectWorkerV2.of({
          awaitWork: () => Effect.never,
          runOnce: () =>
            Ref.modify(left, (count): [boolean, number] =>
              count > 0 ? [true, count - 1] : [false, 0],
            ).pipe(
              Effect.tap((worked) =>
                worked ? Ref.update(starts, (count) => count + 1) : Effect.void,
              ),
            ),
          runRecoveryOnce: Effect.succeed(false),
          nextClaimableAt: () => Effect.succeedNone,
          drain: () => Effect.succeed(0),
        });
        const daemon = yield* Effect.forkChild(
          EffectWorker.runDaemonWithOptions({ lanes }).pipe(
            Effect.provideService(EffectWorker.OrchestrationEffectWorkerV2, worker),
            Effect.provideService(WorkAdmission, gate),
          ),
        );
        return { starts, daemon };
      });
      /** A startup on `marker`: recovery keeps `runs` and sets a starter that counts its starts. */
      const boot = Effect.fn(function* (marker: UpdateHoldStore, runs: ReadonlyArray<string>) {
        const gate = yield* makeWorkAdmissionGate({ marker });
        const heldStarts = yield* Ref.make(0);
        yield* gate.setHeldWorkStarter(
          gate
            .recordHeldRunsStarted(runs)
            .pipe(
              Effect.andThen(Ref.update(heldStarts, (count) => count + 1)),
              Effect.andThen(gate.finishHeldWork),
              Effect.orDie,
            ),
        );
        yield* gate.heldForUpdate;
        yield* gate.recordHeldRuns(runs);
        return { gate, heldStarts };
      });

      it.effect(
        "continuations and held work wait for lift through two restarts, then start once",
        () =>
          Effect.gen(function* () {
            const { marker, gate } = yield* startedGate;
            const { barrier } = yield* gate.raiseBarrier(raise);
            // First restart: the stop saved one continuation; a message was held while it was up.
            const first = yield* boot(marker, ["run-held"]);
            expect(yield* first.gate.barrier).toEqual(barrier);
            const firstOutbox = yield* outboxOn(first.gate, 1);
            yield* first.gate.startHeldWork; // the update committed
            yield* settle;
            expect(yield* Ref.get(firstOutbox.starts)).toBe(0);
            expect(yield* Ref.get(first.heldStarts)).toBe(0);
            expect(yield* marker.current).toMatchObject({ runs: ["run-held"], barrier });
            yield* Fiber.interrupt(firstOutbox.daemon);
            // Second restart (or a rollback boot): still behind it, the same runs held.
            const second = yield* boot(marker, ["run-held"]);
            const secondOutbox = yield* outboxOn(second.gate, 1);
            yield* second.gate.startHeldWork;
            yield* settle;
            expect(yield* Ref.get(secondOutbox.starts)).toBe(0);
            expect(yield* second.gate.liftBarrier).toEqual({
              lifted: true,
              barrier,
              heldRuns: ["run-held"],
            });
            yield* settle;
            expect(yield* Ref.get(secondOutbox.starts)).toBe(1);
            expect(yield* Ref.get(second.heldStarts)).toBe(1);
            expect(yield* marker.current).toBeUndefined();
            expect(yield* second.gate.liftBarrier).toEqual({ lifted: false });
            expect(yield* Ref.get(second.heldStarts)).toBe(1);
            // Lifted: the next restart boots open.
            expect(yield* (yield* makeWorkAdmissionGate({ marker })).isHeld).toBe(false);
            yield* Fiber.interrupt(secondOutbox.daemon);
          }),
      );

      it.effect("a crash half-way through the lift leaves a plain hold, started once", () =>
        Effect.gen(function* () {
          const { marker, gate } = yield* startedGate;
          yield* gate.raiseBarrier(raise);
          const behind = yield* makeWorkAdmissionGate({ marker });
          yield* behind.heldForUpdate;
          yield* behind.recordHeldRuns(["run-held"]);
          yield* behind.startHeldWork;
          // The process dies after the lift wrote its marker, before the held work started.
          yield* behind.liftBarrier;
          expect(yield* marker.current).toMatchObject({ runs: ["run-held"] });
          expect(yield* marker.current).not.toHaveProperty("barrier");
          const next = yield* boot(marker, ["run-held"]);
          expect(yield* next.gate.isHeld).toBe(false);
          yield* next.gate.startHeldWork;
          expect(yield* Ref.get(next.heldStarts)).toBe(1);
          expect(yield* marker.current).toBeUndefined();
        }),
      );

      it.effect("a missing, old-build, invalid or expired marker boots open", () =>
        Effect.gen(function* () {
          yield* TestClock.setTime(UPDATE_HOLD_MAX_AGE_MS + 60_000);
          const now = DateTime.formatIso(yield* DateTime.now);
          const old = DateTime.formatIso(
            DateTime.makeUnsafe(60_000 - 1), // just over the age limit
          );
          const marker = yield* memoryUpdateHoldStore;
          const barrier = { by: "golive", targetVersion: "2" };
          for (const hold of [
            undefined, // also an unreadable file: the store reads it as none
            "invalid" as const,
            { heldAt: now, targetVersion: "2" }, // a plain update hold
            { heldAt: old, targetVersion: "2", barrier: { ...barrier, raisedAt: old } },
            { heldAt: now, targetVersion: "2", barrier: { ...barrier, raisedAt: old } },
            { heldAt: now, targetVersion: "2", barrier: { ...barrier, raisedAt: "not a time" } },
          ]) {
            yield* marker.set(hold);
            const gate = yield* makeWorkAdmissionGate({ marker });
            expect(yield* gate.barrier).toBeUndefined();
            expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
          }
        }),
      );

      it.effect(
        "a barrier nobody lifts lifts itself: held work starts, waiting tool calls go on",
        () =>
          Effect.gen(function* () {
            const { marker, gate } = yield* startedGate;
            expect(yield* gate.waitForBarrierLift).toBe(false);
            yield* gate.raiseBarrier(raise);
            // A tool call waiting at its safe point (cleanPauseGate.ts) on each process.
            const raisedWait = yield* Effect.forkChild(gate.waitForBarrierLift);
            yield* TestClock.adjust(60_000);
            const behind = yield* boot(marker, ["run-held"]);
            const bootWait = yield* Effect.forkChild(behind.gate.waitForBarrierLift);
            yield* behind.gate.startHeldWork;
            yield* TestClock.adjust(UPDATE_HOLD_MAX_AGE_MS - 120_000);
            yield* settle;
            expect(yield* behind.gate.isHeld).toBe(true);
            expect(bootWait.pollUnsafe()).toBeUndefined();
            expect(raisedWait.pollUnsafe()).toBeUndefined();
            yield* TestClock.adjust(60_000);
            yield* settle;
            expect(yield* behind.gate.isHeld).toBe(false);
            expect(yield* Ref.get(behind.heldStarts)).toBe(1);
            expect(yield* marker.current).toBeUndefined();
            // The process that raised it lifts it too, at the same time.
            expect(yield* gate.isHeld).toBe(false);
            expect(yield* Fiber.join(bootWait)).toBe(true);
            expect(yield* Fiber.join(raisedWait)).toBe(true);
          }),
      );
    });

    it.effect("a raise whose caller goes away while it writes still lifts itself in time", () =>
      Effect.gen(function* () {
        const memory = yield* memoryUpdateHoldStore;
        const writing = yield* Deferred.make<void>();
        const finish = yield* Deferred.make<void>();
        const gate = yield* makeWorkAdmissionGate({
          marker: {
            ...memory,
            write: (hold) =>
              Deferred.succeed(writing, undefined).pipe(
                Effect.andThen(Deferred.await(finish)),
                Effect.andThen(memory.write(hold)),
              ),
          },
        });
        yield* gate.finishHeldWork;
        const caller = yield* Effect.forkChild(gate.raiseBarrier(raise));
        yield* Deferred.await(writing);
        const leaving = yield* Effect.forkChild(Fiber.interrupt(caller));
        yield* settle;
        yield* Deferred.succeed(finish, undefined);
        yield* Fiber.join(leaving);
        expect(yield* memory.current).toMatchObject({ barrier: yield* gate.barrier });
        const ran = yield* Ref.make(false);
        yield* Effect.forkChild(gate.admit(Ref.set(ran, true)));
        yield* TestClock.adjust(UPDATE_HOLD_MAX_AGE_MS);
        yield* settle;
        expect(yield* Ref.get(ran)).toBe(true);
      }),
    );

    it.effect("an expired barrier that could not be lifted is lifted by a later try", () =>
      Effect.gen(function* () {
        const memory = yield* memoryUpdateHoldStore;
        const diskFull = yield* Ref.make(false);
        const now = DateTime.formatIso(yield* DateTime.now);
        yield* memory.set({
          heldAt: now,
          targetVersion: "2",
          barrier: { ...raise, raisedAt: now },
        });
        const gate = yield* makeWorkAdmissionGate({
          marker: {
            ...memory,
            write: (hold) =>
              Effect.flatMap(Ref.get(diskFull), (full) =>
                full
                  ? Effect.fail(new UpdateHoldMarkerError({ reason: "disk full" }))
                  : memory.write(hold),
              ),
          },
        });
        yield* gate.heldForUpdate;
        yield* gate.recordHeldRuns(["run-held"]);
        yield* Ref.set(diskFull, true);
        yield* TestClock.adjust(UPDATE_HOLD_MAX_AGE_MS);
        yield* settle;
        expect(yield* gate.isHeld).toBe(true);
        yield* Ref.set(diskFull, false);
        yield* TestClock.adjust(EXPIRED_LIFT_RETRY_MS);
        yield* settle;
        expect(yield* gate.isHeld).toBe(false);
      }),
    );

    it.effect("a raise that cannot write its marker leaves the gate open", () =>
      Effect.gen(function* () {
        const gate = yield* makeWorkAdmissionGate({
          marker: {
            read: Effect.undefined,
            write: () => Effect.fail(new UpdateHoldMarkerError({ reason: "disk full" })),
            clear: Effect.void,
          },
        });
        yield* gate.finishHeldWork;
        expect((yield* Effect.flip(gate.raiseBarrier(raise))).reason).toBe("disk full");
        expect(yield* gate.barrier).toBeUndefined();
        expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
      }),
    );
  });

  it.effect.each(["lift", "undrain"] as const)(
    "a caller that goes away during the %s's held starts loses none of them",
    (end) =>
      Effect.gen(function* () {
        const marker = yield* memoryUpdateHoldStore;
        const drainStore = yield* memoryDrainStore;
        const now = DateTime.formatIso(yield* DateTime.now);
        const barrier = { by: "golive", targetVersion: "2", raisedAt: now };
        yield* marker.set({
          heldAt: now,
          targetVersion: "2",
          ...(end === "lift" ? { barrier } : {}),
        });
        if (end === "undrain") {
          yield* drainStore.set({ by: "owner", trigger: "owner", since: now });
        }
        const gate = yield* makeWorkAdmissionGate({ marker, drainStore });
        const started = yield* Ref.make<ReadonlyArray<string>>([]);
        const starting = yield* Deferred.make<void>();
        const write = yield* Deferred.make<void>();
        // As startup recovery's starter: each run is saved as started before its start is written.
        yield* gate.setHeldWorkStarter(
          Effect.gen(function* () {
            for (const run of ["a", "b"]) {
              yield* gate.recordHeldRunsStarted([run]);
              yield* Deferred.succeed(starting, undefined);
              yield* Deferred.await(write);
              yield* Ref.update(started, (runs) => [...runs, run]);
            }
            yield* gate.finishHeldWork;
          }).pipe(Effect.orDie),
        );
        yield* gate.heldForUpdate;
        yield* gate.recordHeldRuns(["a", "b"]);
        yield* gate.startHeldWork;
        const caller = yield* Effect.forkChild(
          end === "lift" ? Effect.asVoid(gate.liftBarrier) : Effect.asVoid(gate.endDrain()),
        );
        yield* Deferred.await(starting);
        const leaving = yield* Effect.forkChild(Fiber.interrupt(caller));
        yield* settle;
        yield* Deferred.succeed(write, undefined);
        yield* Fiber.join(leaving);
        expect(yield* Ref.get(started)).toEqual(["a", "b"]);
        expect(yield* gate.heldWorkSettled).toBe(true);
        expect(yield* marker.current).toBeUndefined();
      }),
  );

  // Fork (issue 884 S3): draining this machine before it goes away.
  describe("machine drain", () => {
    const owner = { by: "owner", trigger: "owner" } as const;
    const sleep = { by: "desktop", trigger: "sleep" } as const;

    it.effect("holds new work with no time limit, through a restart, until undrained", () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const baseDir = yield* fs.makeTempDirectoryScoped();
        const file = path.join(baseDir, "runtime", MACHINE_DRAIN_FILE);
        const gate = yield* makeWorkAdmissionGate({
          drainStore: yield* makeFileDrainStore(baseDir),
        });
        const first = yield* gate.startDrain(owner);
        expect(first).toMatchObject({
          started: true,
          drain: { ...owner, since: expect.any(String) },
        });
        expect(yield* gate.startDrain(owner)).toEqual({ ...first, started: false });
        const ran = yield* Ref.make(false);
        const waiting = yield* Effect.forkChild(gate.admit(Ref.set(ran, true)));
        // Past the update barrier's age limit: a drain never lifts itself.
        yield* TestClock.adjust(UPDATE_HOLD_MAX_AGE_MS * 10);
        yield* settle;
        expect(yield* Ref.get(ran)).toBe(false);
        // A restart boots drained from the file.
        const restarted = yield* makeWorkAdmissionGate({
          drainStore: yield* makeFileDrainStore(baseDir),
        });
        expect(yield* restarted.drain).toEqual(first.drain);
        expect(yield* restarted.isHeld).toBe(true);
        expect(yield* restarted.endDrain()).toEqual({ ended: true, drain: first.drain });
        expect(yield* fs.exists(file)).toBe(false);
        expect(yield* restarted.endDrain()).toEqual({ ended: false, drain: undefined });
        yield* gate.endDrain();
        yield* Fiber.join(waiting);
        expect(yield* Ref.get(ran)).toBe(true);
        const next = yield* makeWorkAdmissionGate({
          drainStore: yield* makeFileDrainStore(baseDir),
        });
        expect(yield* next.admit(Effect.succeed(1))).toBe(1);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
    );

    it.effect(
      "a lifted barrier or an update's release keeps it drained; undrain starts held work",
      () =>
        Effect.gen(function* () {
          const marker = yield* memoryUpdateHoldStore;
          const drainStore = yield* memoryDrainStore;
          yield* marker.set({
            heldAt: DateTime.formatIso(yield* DateTime.now),
            targetVersion: "2",
          });
          const gate = yield* makeWorkAdmissionGate({ marker, drainStore });
          const heldStarts = yield* Ref.make(0);
          yield* gate.setHeldWorkStarter(
            Ref.update(heldStarts, (count) => count + 1).pipe(Effect.andThen(gate.finishHeldWork)),
          );
          yield* gate.heldForUpdate;
          yield* gate.startDrain(owner);
          yield* gate.startHeldWork; // the update committed while drained
          expect(yield* Ref.get(heldStarts)).toBe(0);
          yield* gate.hold;
          yield* gate.release;
          expect(yield* gate.isHeld).toBe(true);
          yield* gate.endDrain();
          expect(yield* Ref.get(heldStarts)).toBe(1);
          expect(yield* gate.isHeld).toBe(false);
          // Drained under the barrier: its lift leaves the gate held, and so does the drain's end.
          yield* gate.raiseBarrier({ by: "golive", targetVersion: "3" });
          yield* gate.startDrain(owner);
          yield* gate.liftBarrier;
          expect(yield* gate.isHeld).toBe(true);
          yield* gate.raiseBarrier({ by: "golive", targetVersion: "4" });
          yield* gate.endDrain();
          expect(yield* gate.isHeld).toBe(true);
          yield* gate.liftBarrier;
          expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
        }),
    );

    it.effect("a caller that goes away leaves the drain file and the gate the same", () =>
      Effect.gen(function* () {
        const memory = yield* memoryDrainStore;
        const reached = yield* Ref.make(yield* Deferred.make<void>());
        const finish = yield* Ref.make(yield* Deferred.make<void>());
        // The file has changed; the call that changed it has not returned yet.
        const slowly = Effect.gen(function* () {
          yield* Deferred.succeed(yield* Ref.get(reached), undefined);
          yield* Deferred.await(yield* Ref.get(finish));
        });
        const gate = yield* makeWorkAdmissionGate({
          drainStore: {
            read: memory.read,
            write: (drain) => memory.write(drain).pipe(Effect.andThen(slowly)),
            clear: memory.clear.pipe(Effect.andThen(slowly)),
          },
        });
        for (const call of [
          Effect.asVoid(gate.startDrain(owner)),
          Effect.asVoid(gate.endDrain()),
        ]) {
          yield* Ref.set(reached, yield* Deferred.make<void>());
          yield* Ref.set(finish, yield* Deferred.make<void>());
          const caller = yield* Effect.forkChild(call);
          yield* Deferred.await(yield* Ref.get(reached));
          // One that still waits for its turn may leave at once.
          const waiting = yield* Effect.forkChild(gate.startDrain(sleep));
          yield* settle;
          yield* Fiber.interrupt(waiting);
          const leaving = yield* Effect.forkChild(Fiber.interrupt(caller));
          yield* settle;
          yield* Deferred.succeed(yield* Ref.get(finish), undefined);
          yield* Fiber.join(leaving);
          expect(yield* gate.drain).toEqual(yield* memory.current);
          expect(yield* gate.isHeld).toBe((yield* memory.current) !== undefined);
        }
        expect(yield* gate.admit(Effect.succeed(1))).toBe(1);
      }),
    );

    it.effect("a wake ends only a sleep's drain; an owner's drain takes over and stays", () =>
      Effect.gen(function* () {
        const drainStore = yield* memoryDrainStore;
        const gate = yield* makeWorkAdmissionGate({ drainStore });
        const slept = yield* gate.startDrain(sleep);
        expect(yield* gate.endDrain({ onlyTrigger: "sleep" })).toMatchObject({ ended: true });
        expect(yield* gate.isHeld).toBe(false);
        yield* gate.startDrain(sleep);
        const taken = yield* gate.startDrain(owner);
        expect(taken).toMatchObject({
          started: true,
          drain: { ...owner, since: slept.drain.since },
        });
        expect(yield* drainStore.current).toEqual(taken.drain);
        // A sleep while the owner's drain is on changes nothing; the wake after it ends nothing.
        expect(yield* gate.startDrain(sleep)).toMatchObject({ started: false, drain: taken.drain });
        expect(yield* gate.endDrain({ onlyTrigger: "sleep" })).toEqual({
          ended: false,
          drain: taken.drain,
        });
        expect(yield* gate.isHeld).toBe(true);
        expect(yield* gate.endDrain()).toEqual({ ended: true, drain: taken.drain });
        expect(yield* gate.isHeld).toBe(false);
      }),
    );

    it.effect(
      "an unreadable file boots drained; a file that cannot be written or removed says so",
      () =>
        Effect.gen(function* () {
          const drainStore = yield* memoryDrainStore;
          yield* drainStore.set("invalid");
          const booted = yield* makeWorkAdmissionGate({ drainStore });
          expect(yield* booted.drain).toMatchObject({ trigger: "owner" });
          expect(yield* booted.isHeld).toBe(true);
          const stuck = yield* makeWorkAdmissionGate({
            drainStore: {
              read: Effect.undefined,
              write: () => Effect.fail(new UpdateHoldMarkerError({ reason: "disk full" })),
              clear: Effect.fail(new UpdateHoldMarkerError({ reason: "read-only" })),
            },
          });
          expect((yield* Effect.flip(stuck.startDrain(owner))).reason).toBe("disk full");
          expect(yield* stuck.admit(Effect.succeed(1))).toBe(1);
          const kept = yield* makeWorkAdmissionGate({
            drainStore: {
              read: Effect.succeed({ ...owner, since: "2026-12-22T10:00:00.000Z" }),
              write: () => Effect.void,
              clear: Effect.fail(new UpdateHoldMarkerError({ reason: "read-only" })),
            },
          });
          expect((yield* Effect.flip(kept.endDrain())).reason).toBe("read-only");
          expect(yield* kept.isHeld).toBe(true);
        }),
    );
  });
});
