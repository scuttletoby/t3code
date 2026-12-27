/**
 * Fork (issue 880): the armed sweep's place in the agent-slot gate's line. It asks for a slot once
 * per sweep, so its place must outlast the gap between two sweeps, and only while the next sweep
 * still asks for it: a place no sweep asks again leaves at once and holds no free slot.
 */
import { assert, describe, expect, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as TestClock from "effect/testing/TestClock";

import * as HostResources from "../../resourceTelemetry/HostResources.ts";
import * as ServerSettings from "../../serverSettings.ts";
import * as ActiveRunShells from "../../slots/ActiveRunShells.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import { armedSendPlace, makeArmedPlaces } from "./ArmedSweepLayer.ts";

const MAIN = ProviderInstanceId.make("codex");

/** A real gate, one machine slot; `running` are the threads that show a run. */
const gateWorld = () => {
  const world = { running: [] as Array<string> };
  const layer = SlotGate.layerOver.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        ServerSettings.layerTest({
          agentSlots: { enabled: true, mode: "fixed", maxPerMachine: 1, minFreeMemoryMb: 0 },
          waitFor: { enabled: false },
        }),
        Layer.mock(ActiveRunShells.ActiveRunShells)({
          read: Effect.sync(() => ({
            schemaVersion: 1,
            snapshotSequence: 1,
            threads: world.running.map((id) => ({
              id: ThreadId.make(id),
              providerInstanceId: MAIN,
              activeRunId: `run:${id}`,
            })),
            archivedThreads: [],
          })) as never,
        }),
        Layer.mock(HostResources.HostResources)({
          read: Effect.succeed({
            sampledAt: 0,
            cpuUtilization: null,
            cpuCount: 4,
            availableMemoryBytes: 16_000 * 1024 * 1024,
            totalMemoryBytes: 32_000 * 1024 * 1024,
          }),
        }),
      ),
    ),
  );
  return { world, layer };
};

const askAs = (thread: string, place?: SlotGate.SlotPlace) =>
  SlotGate.SlotGate.pipe(
    Effect.flatMap((gate) =>
      gate.acquire({
        callerThreadId: ThreadId.make(thread),
        targetInstanceId: MAIN,
        ...(place === undefined
          ? {}
          : { intoThreadId: ThreadId.make(thread), keepsHeld: true, place }),
      }),
    ),
    Effect.map((answer) => answer.type),
  );

const msOf = (input: Duration.Input | undefined) =>
  Duration.toMillis(Duration.fromInputUnsafe(input!));

/** The sweep's places over the real gate in the layer. */
const placesOnGate = SlotGate.SlotGate.pipe(
  Effect.map((gate) => makeArmedPlaces(Option.some(gate))),
);
const lineNow = SlotGate.SlotGate.pipe(Effect.flatMap((gate) => gate.line));

describe("armedSendPlace", () => {
  it("one place per thread, kept over the gap to the next sweep (60 s floor, 300 s, 1 h)", () => {
    for (const seconds of [60, 300, 3600]) {
      const place = armedSendPlace("thread-1", seconds);
      // Per thread: a new due set or a new attempt (a new command id) keeps the thread's place.
      expect(place.key).toBe("armed-sweep:thread-1");
      // Longer than one sweep's gap, so a sweep that comes a little late still finds both.
      expect(msOf(place.holdFor)).toBeGreaterThan(seconds * 1000);
      expect(msOf(place.staleAfter)).toBeGreaterThan(msOf(place.holdFor));
    }
  });
});

describe("makeArmedPlaces", () => {
  it.effect("a place the next sweep does not ask again leaves the line and holds no slot", () => {
    const { world, layer } = gateWorld();
    return Effect.gen(function* () {
      const places = yield* placesOnGate;
      world.running = ["busy"];
      yield* places.begin(300);
      assert.strictEqual(yield* askAs("armed", places.place("armed")), "refuse");
      yield* places.settle;
      // The run ends; the next sweep finds the pull request merged and asks nothing.
      world.running = [];
      yield* TestClock.adjust("301 seconds");
      yield* places.begin(300);
      yield* places.settle;
      assert.deepStrictEqual(yield* lineNow, []);
      // Another start takes the free slot at once: no idle hold for a wake that is gone.
      assert.strictEqual(yield* askAs("other"), "allow");
    }).pipe(Effect.provide(layer));
  });

  it.effect("a wake each sweep still sends keeps its place and its slot over the gap", () => {
    const { world, layer } = gateWorld();
    return Effect.gen(function* () {
      const places = yield* placesOnGate;
      world.running = ["busy"];
      yield* places.begin(300);
      assert.strictEqual(yield* askAs("a", places.place("a")), "refuse");
      assert.strictEqual(yield* askAs("b", places.place("b")), "refuse");
      yield* places.settle;
      world.running = [];
      yield* TestClock.adjust("200 seconds");
      // Between sweeps the free slot is kept for the oldest wake.
      assert.strictEqual(yield* askAs("other"), "refuse");
      yield* TestClock.adjust("100 seconds");
      // The next sweep asks in another order (its due sets changed): the line order stays.
      yield* places.begin(300);
      assert.deepStrictEqual(yield* lineNow, ["armed-sweep:a", "armed-sweep:b"]);
      assert.strictEqual(yield* askAs("b", places.place("b")), "refuse");
      assert.strictEqual(yield* askAs("a", places.place("a")), "allow");
      yield* places.settle;
      assert.deepStrictEqual(yield* lineNow, ["armed-sweep:b"]);
    }).pipe(Effect.provide(layer));
  });

  it.effect("the sweep's interval sets the place, read once per sweep", () => {
    const { layer } = gateWorld();
    return Effect.gen(function* () {
      const places = yield* placesOnGate;
      yield* places.begin(60);
      expect(msOf(places.place("a").holdFor)).toBe(SlotGate.askedEvery(60_000).holdMs);
      yield* places.begin(3600);
      expect(msOf(places.place("a").holdFor)).toBe(SlotGate.askedEvery(3_600_000).holdMs);
    }).pipe(Effect.provide(layer));
  });

  it.effect("the loop ends (or the mode turns off): every place leaves", () => {
    const { world, layer } = gateWorld();
    return Effect.gen(function* () {
      const places = yield* placesOnGate;
      world.running = ["busy"];
      yield* places.begin(300);
      assert.strictEqual(yield* askAs("a", places.place("a")), "refuse");
      yield* places.settle;
      yield* places.begin(300);
      // Stopped half-way: a place asked in the sweep cut off leaves too.
      assert.strictEqual(yield* askAs("b", places.place("b")), "refuse");
      yield* places.leaveAll;
      assert.deepStrictEqual(yield* lineNow, []);
      // Runs again: nothing left to leave.
      yield* places.leaveAll;
      yield* places.settle;
      assert.deepStrictEqual(yield* lineNow, []);
    }).pipe(Effect.provide(layer));
  });

  it.effect("no gate: the places are only names, nothing to leave", () =>
    Effect.gen(function* () {
      const places = makeArmedPlaces(Option.none());
      yield* places.begin(300);
      expect(places.place("a").key).toBe("armed-sweep:a");
      yield* places.settle;
      yield* places.leaveAll;
    }),
  );
});
