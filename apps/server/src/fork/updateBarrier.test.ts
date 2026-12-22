import { describe, expect, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import { HttpClient, HttpClientRequest, HttpRouter } from "effect/http";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import {
  makeWorkAdmissionGate,
  memoryUpdateHoldStore,
  WORK_ADMISSION_CONSUMERS,
} from "../workAdmission.ts";
import {
  layerRoute,
  makeUpdateBarrier,
  UPDATE_BARRIER_LIFT_PATH,
  UPDATE_BARRIER_PATH,
  UPDATE_BARRIER_RAISE_PATH,
  UPDATE_BARRIER_TOKEN_SECRET,
  UpdateBarrierService,
  whyNotPaused,
} from "./updateBarrier.ts";

const at = (iso: string) => DateTime.makeUnsafe(iso);
const run = (id: string, status: string) => ({
  id,
  status,
  requestedAt: at("2026-12-22T10:00:00Z"),
});
const item = (fields: Record<string, unknown>) => ({
  id: "item-1",
  type: "command_execution",
  status: "running",
  title: "npm run build",
  runId: "run-1",
  nativeItemRef: null,
  input: "npm run build",
  startedAt: at("2026-12-22T10:01:00Z"),
  ...fields,
});
const projection = (fields: Record<string, ReadonlyArray<unknown>> = {}) =>
  ({
    thread: { title: "Build thread", activeProviderThreadId: null },
    runs: [run("run-1", "running")],
    runtimeRequests: [],
    providerThreads: [],
    turnItems: [],
    ...fields,
  }) as never;

/** A gate after a startup that started what the last update held, every consumer on it. */
const startedGate = Effect.gen(function* () {
  const gate = yield* makeWorkAdmissionGate({ marker: yield* memoryUpdateHoldStore });
  for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
  yield* gate.finishHeldWork;
  return gate;
});

const fakeProjections = (threads: Ref.Ref<Record<string, never>>) =>
  ({
    getRecoveryThreadIds: () => Ref.get(threads).pipe(Effect.map(Object.keys)),
    getRuntimeRecoveryProjection: (threadId: string) =>
      Ref.get(threads).pipe(Effect.map((current) => current[threadId]!)),
  }) as never;

/** The outbox's restart continuations by source run id, with their status. */
const fakeOutbox = (continuations: Record<string, string> = {}) =>
  ({
    get: (effectId: string) => {
      const status = continuations[effectId.replace("effect:restart-continuation:", "")];
      return Effect.succeed(status === undefined ? Option.none() : Option.some({ status }));
    },
  }) as never;

describe("whyNotPaused", () => {
  it("cuts own session work, not a delegated child, a wait or model output", () => {
    // Between model outputs: the restart continues the turn in its session.
    expect(whyNotPaused(projection())).toBeNull();
    const childOf = item({ type: "subagent", origin: "app_owned", subagentId: "task-1" });
    const wait = item({
      type: "dynamic_tool",
      toolName: "mcp__t3-code__t3_thread_wait",
      input: {},
    });
    expect(whyNotPaused(projection({ turnItems: [childOf, wait] }))).toBeNull();
    expect(
      whyNotPaused(
        projection({
          runtimeRequests: [{ status: "pending", createdAt: at("2026-12-22T10:02:00Z") }],
        }),
      ),
    ).toEqual({ why: "waiting for an approval or answer", since: "2026-12-22T10:02:00.000Z" });
    expect(whyNotPaused(projection({ runs: [run("run-1", "starting")] }))?.why).toBe(
      "turn starting",
    );
    // A build an older provider thread still runs after its turn ended.
    const roster = {
      id: "pt-old",
      pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command", description: "vp run build" }],
    };
    expect(
      whyNotPaused(projection({ runs: [run("run-1", "completed")], providerThreads: [roster] })),
    ).toEqual({ why: "background work running: vp run build", since: null });
  });
});

describe("update barrier service", () => {
  it.effect("names a running tool call, reads paused once it ends, and only while raised", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const threads = yield* Ref.make<Record<string, never>>({
        "thread-a": projection({ turnItems: [item({})] }),
      });
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(threads),
        outbox: fakeOutbox(),
      });
      expect(yield* barrier.raise({ by: "golive", targetVersion: "2" })).toMatchObject({
        state: "raised",
        alreadyRaised: false,
      });
      expect(yield* barrier.status).toMatchObject({
        raised: true,
        paused: false,
        notPaused: [
          {
            threadId: "thread-a",
            title: "Build thread",
            why: "tool call running: npm run build",
            since: "2026-12-22T10:01:00.000Z",
          },
        ],
      });
      yield* Ref.set(threads, {
        "thread-a": projection({ turnItems: [item({ status: "completed" })] }),
      });
      expect(yield* barrier.status).toMatchObject({ paused: true, notPaused: [] });
      // Lifted without a stop: the run it saw live is still running.
      expect(yield* barrier.lift).toEqual({
        state: "lifted",
        heldRuns: [],
        runs: [{ threadId: "thread-a", runId: "run-1", outcome: "running" }],
      });
      expect(yield* barrier.status).toMatchObject({ raised: false, paused: false });
      expect(yield* barrier.lift).toEqual({ state: "none" });
    }),
  );

  it.effect("the lift's resume check says what became of each run seen live, after a restart", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
      yield* gate.finishHeldWork;
      const live = (id: string) => projection({ runs: [run(id, "running")] });
      const threads = yield* Ref.make<Record<string, never>>({
        "thread-a": live("run-a"),
        "thread-b": live("run-b"),
        "thread-c": live("run-c"),
        "thread-d": live("run-d"),
      });
      const before = makeUpdateBarrier({
        gate,
        projections: fakeProjections(threads),
        outbox: fakeOutbox(),
      });
      yield* before.raise({ by: "golive", targetVersion: "2" });
      expect(yield* before.status).toMatchObject({ paused: true });
      // The stop and the restart: the new process boots behind the barrier the marker holds.
      const restarted = yield* makeWorkAdmissionGate({ marker });
      yield* restarted.heldForUpdate;
      yield* Ref.set(threads, {
        "thread-a": projection({ runs: [run("run-a", "interrupted")] }),
        "thread-b": projection({ runs: [run("run-b", "interrupted")] }),
        "thread-c": projection({ runs: [run("run-c", "completed")] }),
        "thread-d": projection({ runs: [run("run-d", "interrupted")] }),
      });
      const after = makeUpdateBarrier({
        gate: restarted,
        projections: fakeProjections(threads),
        outbox: fakeOutbox({ "run-a": "pending", "run-d": "cancelled" }),
      });
      expect(yield* after.status).toMatchObject({ raised: true, paused: true });
      const lifted = yield* after.lift;
      expect(lifted).toMatchObject({
        state: "lifted",
        runs: [
          { runId: "run-a", outcome: "continues" },
          { runId: "run-b", outcome: "not-continued" },
          { runId: "run-c", outcome: "ended" },
          { runId: "run-d", outcome: "not-continued", why: "its restart continuation cancelled" },
        ],
      });
      // Startup has not started what the update held yet: the marker keeps that, not the barrier.
      expect(yield* marker.current).not.toHaveProperty("barrier");
    }),
  );

  it.effect("is not paused while work the gate let in before it closed still starts", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
      });
      const starting = yield* Effect.forkChild(gate.admit(Effect.never));
      for (let i = 0; i < 20; i++) yield* Effect.yieldNow;
      yield* barrier.raise({ by: "golive", targetVersion: "2" });
      expect(yield* barrier.status).toMatchObject({ paused: false, startingWork: 1 });
      yield* Fiber.interrupt(starting);
      expect(yield* barrier.status).toMatchObject({ paused: true, startingWork: 0 });
    }),
  );

  it.effect("refuses to raise on a gate some work does not go through", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      yield* gate.finishHeldWork;
      yield* gate.register("outbox");
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
      });
      expect(yield* barrier.raise({ by: "golive", targetVersion: "2" })).toEqual({
        state: "refused",
        reason:
          "new work cannot be held: thread-launch, recovery, scheduler not using the work gate",
      });
      expect(yield* gate.isHeld).toBe(false);
    }),
  );
});

describe("update barrier route", () => {
  it.effect("answers only a local program with the home's 0600 token", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
      });
      const services = yield* Layer.build(
        HttpRouter.serve(layerRoute, { disableListenLog: true, disableLogger: true }).pipe(
          Layer.provideMerge(Layer.succeed(UpdateBarrierService, barrier)),
          Layer.provideMerge(
            ServerSecretStore.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
          ),
          Layer.provideMerge(NodeHttpServer.layerTest),
        ),
      );
      const client = Context.get(services, HttpClient.HttpClient);
      const secrets = Context.get(services, ServerSecretStore.ServerSecretStore);
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const tokenFile = path.join(config.secretsDir, `${UPDATE_BARRIER_TOKEN_SECRET}.bin`);
      if ((yield* HostProcess.Platform) !== "win32") {
        expect((yield* fs.stat(tokenFile)).mode & 0o777).toBe(0o600);
      }
      const bytes = yield* secrets.getOrCreateRandom(UPDATE_BARRIER_TOKEN_SECRET, 32);
      const token = { authorization: `Bearer ${Base64Url.encode(bytes)}` };
      const send = (request: HttpClientRequest.HttpClientRequest) =>
        client
          .execute(request)
          .pipe(
            Effect.flatMap((response) =>
              response.text.pipe(Effect.map((text) => ({ status: response.status, text }))),
            ),
          );

      expect(yield* send(HttpClientRequest.get(UPDATE_BARRIER_PATH))).toMatchObject({
        status: 401,
      });
      expect(
        yield* send(
          HttpClientRequest.post(UPDATE_BARRIER_LIFT_PATH, {
            headers: { authorization: "Bearer AAAA" },
          }),
        ),
      ).toMatchObject({ status: 401 });
      // A browser page on this machine learns nothing.
      expect(
        yield* send(
          HttpClientRequest.get(UPDATE_BARRIER_PATH, {
            headers: { ...token, origin: "http://evil" },
          }),
        ),
      ).toEqual({ status: 404, text: "Not Found" });
      expect(
        (yield* send(
          HttpClientRequest.post(UPDATE_BARRIER_RAISE_PATH, { headers: token }).pipe(
            HttpClientRequest.bodyJsonUnsafe({ by: "" }),
          ),
        )).status,
      ).toBe(400);
      const raised = yield* send(
        HttpClientRequest.post(UPDATE_BARRIER_RAISE_PATH, { headers: token }).pipe(
          HttpClientRequest.bodyJsonUnsafe({ by: "golive", targetVersion: "2" }),
        ),
      );
      expect(raised.status).toBe(200);
      expect(JSON.parse(raised.text)).toMatchObject({ state: "raised", alreadyRaised: false });
      const status = yield* send(HttpClientRequest.get(UPDATE_BARRIER_PATH, { headers: token }));
      expect(JSON.parse(status.text)).toMatchObject({ raised: true, paused: true });
      const lifted = yield* send(
        HttpClientRequest.post(UPDATE_BARRIER_LIFT_PATH, { headers: token }),
      );
      expect(JSON.parse(lifted.text)).toEqual({ state: "lifted", heldRuns: [], runs: [] });
      expect(yield* gate.isHeld).toBe(false);
    }).pipe(
      Effect.scoped,
      Effect.provide(
        ServerConfig.layerTest(process.cwd(), { prefix: "t3-update-barrier-" }).pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );
});
