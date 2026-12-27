// Fork (MCP profiles, fork issue 875): one read of the server's facts for a menu that is built
// once as it opens. A late, failed or missing answer is unknown, never "no picks, no marks".
// These run the real query cache (its idle TTL, stale check and mount refetch) over a fake server.
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

const state = vi.hoisted(() => ({
  registry: null as unknown,
  /** What the fake server does for each `fork.mcpProfileFacts` call. */
  server: null as unknown as () => Effect.Effect<unknown, FakeServerError>,
  calls: 0,
  /** The fake connection's state; a phase other than "connected" fails the call at once. */
  connection: null as unknown,
}));

vi.mock("../../../connection/runtime", async () => {
  const { Atom } = await import("effect/reactivity");
  const Layer = await import("effect/Layer");
  const Option = await import("effect/Option");
  const Stream = await import("effect/Stream");
  const SubscriptionRef = await import("effect/SubscriptionRef");
  const EffectM = await import("effect/Effect");
  const { AVAILABLE_CONNECTION_STATE, EnvironmentRegistry, EnvironmentSupervisor } =
    await import("@t3tools/client-runtime/connection");
  const { PrimaryConnectionTarget } = await import("@t3tools/client-runtime/connection");
  const { EnvironmentId: Id } = await import("@t3tools/contracts/baseSchemas");
  const { FORK_MCP_PROFILE_FACTS_METHOD: method } = await import("@t3tools/contracts/settings");
  const target = new PrimaryConnectionTarget({
    environmentId: Id.make("local"),
    label: "Local",
    httpBaseUrl: "https://local.example.test",
    wsBaseUrl: "wss://local.example.test",
  });
  const session = {
    client: {
      [method]: () =>
        EffectM.suspend(() => {
          state.calls++;
          return state.server();
        }),
    },
  };
  // Made per run so each test's connection state stands alone.
  const supervisor = EffectM.gen(function* () {
    const connected = state.connection ?? {
      ...AVAILABLE_CONNECTION_STATE,
      desired: true,
      network: "online",
      phase: "connected",
      attempt: 1,
      generation: 1,
    };
    return EnvironmentSupervisor.EnvironmentSupervisor.of({
      target,
      state: yield* SubscriptionRef.make(connected),
      session: yield* SubscriptionRef.make(Option.some(session)),
      prepared: yield* SubscriptionRef.make(Option.none()),
      connect: EffectM.void,
      disconnect: EffectM.void,
      retryNow: EffectM.void,
    } as never);
  });
  const registry = EnvironmentRegistry.EnvironmentRegistry.of({
    run: <A, E, R>(_id: unknown, effect: import("effect/Effect").Effect<A, E, R>) =>
      EffectM.provideServiceEffect(effect, EnvironmentSupervisor.EnvironmentSupervisor, supervisor),
    followStream: <A, E, R>(_id: unknown, stream: import("effect/Stream").Stream<A, E, R>) =>
      Stream.unwrap(
        EffectM.map(supervisor, (it) =>
          Stream.provideService(stream, EnvironmentSupervisor.EnvironmentSupervisor, it),
        ),
      ),
  } as never);
  return {
    connectionAtomRuntime: Atom.runtime(
      Layer.succeed(EnvironmentRegistry.EnvironmentRegistry, registry),
    ),
  };
});
vi.mock("../../../rpc/atomRegistry", () => ({
  get appAtomRegistry() {
    return state.registry;
  },
}));

import { mcpProfileMenuFactsQuery, readMcpProfileFacts } from "./mcpProfileFactsAtom";

class FakeServerError extends Schema.TaggedError<FakeServerError>()("FakeServerError", {
  message: Schema.String,
}) {}

const environmentId = EnvironmentId.make("local");
const ANSWER = {
  starterPicks: { state: "answered", picks: [{ threadId: "child", profile: "narrow" }] },
  assistantMarks: { state: "answered", threadIds: [] },
};
const LATE = {
  _tag: "Unknown",
  message: "The server did not answer in time, so the MCP profile it applies is not known here.",
};
const OLDER = {
  _tag: "Unknown",
  message: "The server did not say which MCP profile it applies here (it may run an older T3).",
};
const ANSWERED = { _tag: "Answered", answer: ANSWER };
const registry = () => state.registry as AtomRegistry.AtomRegistry;

const fail = (message: string) => Effect.fail(new FakeServerError({ message }));

/** A server that answers when the test says so (for every call, from then on). */
function answerWhenReleased() {
  const answer = Deferred.makeUnsafe<typeof ANSWER>();
  return {
    server: () => Deferred.await(answer),
    release: () => Deferred.doneUnsafe(answer, Effect.succeed(ANSWER)),
  };
}

/** One menu open: the read, with the fake clock run through its limit. */
async function open(threadIds: ReadonlyArray<string> = ["child"]) {
  let settled: unknown;
  void readMcpProfileFacts(environmentId, threadIds, 300).then((facts) => (settled = facts));
  await vi.advanceTimersByTimeAsync(300);
  return settled;
}

beforeEach(() => {
  vi.useFakeTimers();
  state.registry = AtomRegistry.make();
  state.server = () => Effect.succeed(ANSWER);
  state.calls = 0;
  state.connection = null;
});
afterEach(() => {
  registry().dispose();
  vi.useRealTimers();
});

describe("one read of the MCP profile facts", () => {
  it("answers with the server's answer once it comes", async () => {
    const slow = answerWhenReleased();
    state.server = slow.server;
    const read = readMcpProfileFacts(environmentId, ["child", "parent"], 300);
    await vi.advanceTimersByTimeAsync(100);
    slow.release();
    await vi.advanceTimersByTimeAsync(0);
    expect(await read).toEqual(ANSWERED);
    expect(state.calls).toBe(1);
  });

  it("an older server (the call fails): unknown", async () => {
    state.server = () => fail("unknown method");
    expect(await open()).toEqual(OLDER);
  });

  it("no answer within the limit: unknown at the limit, not before", async () => {
    state.server = () => Effect.never;
    let settled: unknown;
    void readMcpProfileFacts(environmentId, ["child"], 300).then((facts) => (settled = facts));
    await vi.advanceTimersByTimeAsync(299);
    expect(settled).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toEqual(LATE);
  });

  it("keeps its call a short while after the menu read, so the next open reuses its answer", async () => {
    // Slower than the menu waits: the first open is late, the call still lands.
    const slow = answerWhenReleased();
    state.server = slow.server;
    expect(await open()).toEqual(LATE);
    await vi.advanceTimersByTimeAsync(100);
    slow.release();
    await vi.advanceTimersByTimeAsync(100);
    expect(await open()).toEqual(ANSWERED);
    // Another open a few seconds on takes the same answer, with no call.
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await open()).toEqual(ANSWERED);
    expect(state.calls).toBe(1);
  });

  it("an open after a failed call asks again, and the next open takes that answer", async () => {
    state.server = () => (state.calls === 1 ? fail("transient") : Effect.succeed(ANSWER));
    const results: Array<unknown> = [];
    for (let i = 0; i < 4; i++) {
      results.push(await open());
      await vi.advanceTimersByTimeAsync(2_000);
    }
    expect(results).toEqual([OLDER, ANSWERED, ANSWERED, ANSWERED]);
    expect(state.calls).toBe(2);
  });

  it("an open after a failed call that is still asking again when the menu shows: unknown, and the next open takes it", async () => {
    const slow = answerWhenReleased();
    state.server = () => (state.calls === 1 ? fail("transient") : slow.server());
    expect(await open()).toEqual(OLDER);
    expect(await open()).toEqual(LATE);
    await vi.advanceTimersByTimeAsync(100);
    slow.release();
    await vi.advanceTimersByTimeAsync(100);
    expect(await open()).toEqual(ANSWERED);
    expect(state.calls).toBe(2);
  });

  it("a late answer is unknown, even while an earlier answer for the same threads is cached", async () => {
    expect(await open()).toEqual(ANSWERED);
    // Past the time an answer counts as fresh, with something else keeping the cache.
    const query = mcpProfileMenuFactsQuery(environmentId, ["child"]);
    const release = registry().mount(query);
    await vi.advanceTimersByTimeAsync(16_000);
    state.server = () => Effect.never;
    registry().refresh(query);
    expect(await open()).toEqual(LATE);
    release();
  });

  it("a failed refresh is unknown, never the answer from before it", async () => {
    expect(await open()).toEqual(ANSWERED);
    const query = mcpProfileMenuFactsQuery(environmentId, ["child"]);
    const release = registry().mount(query);
    state.server = () => fail("unknown method");
    registry().refresh(query);
    await vi.advanceTimersByTimeAsync(0);
    expect(await open()).toEqual(OLDER);
    release();
  });

  it("an environment that is offline or not connected: unknown, for that reason", async () => {
    const { AVAILABLE_CONNECTION_STATE } = await import("@t3tools/client-runtime/connection");
    state.connection = { ...AVAILABLE_CONNECTION_STATE, phase: "offline" };
    expect(await open()).toEqual({
      _tag: "Unknown",
      message:
        "The server cannot be reached now (offline or not connected), so the MCP profile it applies is not known here.",
    });
    expect(state.calls).toBe(0);
  });

  it("nothing to ask: no picks and no marks, without a call", async () => {
    expect(await readMcpProfileFacts(environmentId, [], 300)).toMatchObject({ _tag: "Answered" });
    expect(state.calls).toBe(0);
  });
});
