import { describe, expect, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Effect from "effect/Effect";
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import * as Layer from "effect/Layer";
import * as Ref from "effect/Ref";
import { HttpClient, HttpClientRequest, HttpRouter, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  makeWorkAdmissionGate,
  memoryDrainStore,
  WORK_ADMISSION_CONSUMERS,
  WorkAdmission,
} from "../workAdmission.ts";
import {
  layerRoute,
  MACHINE_DRAIN_END_PATH,
  MACHINE_DRAIN_PATH,
  MACHINE_DRAIN_START_PATH,
  MACHINE_DRAIN_TOKEN_SECRET,
  MachineDrainService,
  makeMachineDrain,
} from "./machineDrain.ts";
import * as MachineRoom from "./machineRoom.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";

const at = (iso: string) => DateTime.makeUnsafe(iso);
const projection = (toolStatus: string) =>
  ({
    thread: { title: "Build thread", activeProviderThreadId: null },
    runs: [{ id: "run-1", status: "running", requestedAt: at("2026-12-22T10:00:00Z") }],
    runtimeRequests: [],
    providerThreads: [],
    turnItems: [
      {
        id: "item-1",
        type: "command_execution",
        status: toolStatus,
        title: "npm run build",
        runId: "run-1",
        nativeItemRef: null,
        startedAt: at("2026-12-22T10:01:00Z"),
      },
    ],
  }) as never;

const fakeProjections = (threads: Ref.Ref<Record<string, never>>) =>
  ({
    getRecoveryThreadIds: () => Ref.get(threads).pipe(Effect.map(Object.keys)),
    getRuntimeRecoveryProjection: (threadId: string) =>
      Ref.get(threads).pipe(Effect.map((current) => current[threadId]!)),
  }) as never;

/** A gate every consumer uses, with its drain file in memory. */
const drainableGate = Effect.gen(function* () {
  const gate = yield* makeWorkAdmissionGate({ drainStore: yield* memoryDrainStore });
  for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
  return gate;
});

describe("machine drain service", () => {
  it.effect("names a running tool call, reads drained once it ends, and undrain opens", () =>
    Effect.gen(function* () {
      const gate = yield* drainableGate;
      const threads = yield* Ref.make<Record<string, never>>({
        "thread-a": projection("running"),
      });
      const machine = makeMachineDrain({ gate, projections: fakeProjections(threads) });
      expect(yield* machine.status).toMatchObject({ draining: false, drained: false });
      expect(yield* machine.drain({ by: "owner", trigger: "owner" })).toMatchObject({
        state: "draining",
        alreadyDraining: false,
      });
      expect(yield* machine.status).toMatchObject({
        draining: true,
        drained: false,
        notPaused: [{ threadId: "thread-a", why: "tool call running: npm run build" }],
      });
      yield* Ref.set(threads, { "thread-a": projection("completed") });
      expect(yield* machine.status).toMatchObject({ drained: true, notPaused: [] });
      expect(yield* machine.undrain({ onlyTrigger: "sleep" })).toMatchObject({
        state: "none",
        drain: { trigger: "owner" },
      });
      expect(yield* machine.undrain({})).toMatchObject({ state: "undrained" });
      expect(yield* gate.isHeld).toBe(false);
      expect(yield* machine.undrain({})).toEqual({ state: "none", drain: null });
      // A gate some work does not go through cannot drain the machine.
      const partial = yield* makeWorkAdmissionGate({ drainStore: yield* memoryDrainStore });
      expect(
        yield* makeMachineDrain({ gate: partial, projections: fakeProjections(threads) }).drain({
          by: "owner",
          trigger: "owner",
        }),
      ).toMatchObject({ state: "refused" });
      expect(yield* partial.isHeld).toBe(false);
    }),
  );
});

describe("machine drain route", () => {
  it.effect("answers only a local program with its token: drain, status, a wake, undrain", () =>
    Effect.gen(function* () {
      const gate = yield* drainableGate;
      const machine = makeMachineDrain({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
      });
      const services = yield* Layer.build(
        HttpRouter.serve(layerRoute, { disableListenLog: true, disableLogger: true }).pipe(
          Layer.provideMerge(Layer.succeed(MachineDrainService, machine)),
          Layer.provideMerge(
            ServerSecretStore.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
          ),
          Layer.provideMerge(NodeHttpServer.layerTest),
        ),
      );
      const client = Context.get(services, HttpClient.HttpClient);
      const secrets = Context.get(services, ServerSecretStore.ServerSecretStore);
      const bytes = yield* secrets.getOrCreateRandom(MACHINE_DRAIN_TOKEN_SECRET, 32);
      const token = { authorization: `Bearer ${Base64Url.encode(bytes)}` };
      const send = (request: HttpClientRequest.HttpClientRequest) =>
        client
          .execute(request)
          .pipe(
            Effect.flatMap((response) =>
              response.text.pipe(Effect.map((text) => ({ status: response.status, text }))),
            ),
          );
      const post = (path: string, body: unknown) =>
        send(
          HttpClientRequest.post(path, { headers: token }).pipe(
            HttpClientRequest.bodyJsonUnsafe(body),
          ),
        );

      expect((yield* send(HttpClientRequest.get(MACHINE_DRAIN_PATH))).status).toBe(401);
      expect(
        yield* send(
          HttpClientRequest.get(MACHINE_DRAIN_PATH, {
            headers: { ...token, origin: "http://evil" },
          }),
        ),
      ).toEqual({ status: 404, text: "Not Found" });
      expect((yield* post(MACHINE_DRAIN_START_PATH, { by: "" })).status).toBe(400);
      const slept = yield* post(MACHINE_DRAIN_START_PATH, { by: "desktop", trigger: "sleep" });
      expect(slept.status).toBe(200);
      expect(JSON.parse(slept.text)).toMatchObject({
        state: "draining",
        drain: { trigger: "sleep" },
      });
      const status = yield* send(HttpClientRequest.get(MACHINE_DRAIN_PATH, { headers: token }));
      expect(JSON.parse(status.text)).toMatchObject({ draining: true, drained: true });
      const woke = yield* post(MACHINE_DRAIN_END_PATH, { onlyTrigger: "sleep" });
      expect(JSON.parse(woke.text)).toMatchObject({ state: "undrained" });
      expect(yield* gate.isHeld).toBe(false);
      // The owner's drain takes no trigger; an end with no body undrains it.
      yield* post(MACHINE_DRAIN_START_PATH, { by: "owner" });
      expect(yield* gate.drain).toMatchObject({ trigger: "owner" });
      const ended = yield* send(HttpClientRequest.post(MACHINE_DRAIN_END_PATH, { headers: token }));
      expect(JSON.parse(ended.text)).toMatchObject({ state: "undrained" });
      expect(yield* gate.isHeld).toBe(false);
    }).pipe(
      Effect.scoped,
      Effect.provide(
        ServerConfig.layerTest(process.cwd(), { prefix: "t3-machine-drain-" }).pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );

  it.effect("the app's Drain and Undrain reach it through the owner views (fork.ownerAct)", () =>
    Effect.gen(function* () {
      const gate = yield* drainableGate;
      const machine = makeMachineDrain({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
      });
      const services = yield* Layer.build(
        HttpRouter.serve(layerRoute, { disableListenLog: true, disableLogger: true }).pipe(
          Layer.provideMerge(Layer.succeed(MachineDrainService, machine)),
          Layer.provideMerge(OwnerViews.layer),
          Layer.provideMerge(
            ServerSecretStore.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
          ),
          Layer.provideMerge(NodeHttpServer.layerTest),
        ),
      );
      const views = Context.get(services, OwnerViews.OwnerViews);
      const read = OwnerViews.read({ view: "machineDrain" }).pipe(
        Effect.provideService(OwnerViews.OwnerViews, views),
      );
      const act = (input: Parameters<typeof OwnerViews.act>[0]) =>
        OwnerViews.act(input).pipe(Effect.provideService(OwnerViews.OwnerViews, views));

      expect(yield* read).toMatchObject({ view: "machineDrain", status: { draining: false } });
      // The machine slept first: the owner's Drain takes it over, so the wake leaves it on.
      yield* machine.drain({ by: "desktop", trigger: "sleep" });
      expect(yield* act({ act: "drain" })).toMatchObject({
        act: "drain",
        answer: { state: "draining", drain: { trigger: "owner" } },
      });
      expect(yield* machine.undrain({ onlyTrigger: "sleep" })).toMatchObject({ state: "none" });
      // A second client's press: one drain, answered as already on.
      expect(yield* act({ act: "drain" })).toMatchObject({
        answer: { state: "draining", alreadyDraining: true },
      });
      expect(yield* read).toMatchObject({ status: { draining: true, drained: true } });
      expect(yield* act({ act: "undrain" })).toMatchObject({
        act: "undrain",
        answer: { state: "undrained" },
      });
      expect(yield* act({ act: "undrain" })).toEqual({
        act: "undrain",
        answer: { state: "none", drain: null },
      });
      expect(yield* gate.isHeld).toBe(false);
      // The owner's Undrain ends a sleep's drain too.
      yield* machine.drain({ by: "desktop", trigger: "sleep" });
      expect(yield* act({ act: "undrain" })).toMatchObject({ answer: { state: "undrained" } });
    }).pipe(
      Effect.scoped,
      Effect.provide(
        ServerConfig.layerTest(process.cwd(), { prefix: "t3-machine-drain-" }).pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );
});

/** A running child (or, with `lineage: "root"`, someone's own thread) in a provider session it can resume. */
const job = (over: { lineage?: string; status?: string; strength?: string; asks?: boolean } = {}) =>
  ({
    thread: {
      title: "Writer",
      activeProviderThreadId: null,
      lineage: { relationshipToParent: over.lineage ?? "subagent" },
    },
    runs: [
      {
        id: "run-1",
        status: over.status ?? "running",
        providerThreadId: "session-1",
        requestedAt: at("2026-12-22T10:00:00Z"),
      },
    ],
    runtimeRequests: over.asks === true ? [{ id: "ask-1", status: "pending" }] : [],
    providerThreads: [
      {
        id: "session-1",
        driver: "claudeAgent",
        nativeThreadRef: { nativeId: "native-1", strength: over.strength ?? "strong" },
      },
    ],
    turnItems: [],
  }) as never;

describe("machine room route", () => {
  it.effect("over a link: holds and releases its own drain, stops only a job that can go on", () =>
    Effect.gen(function* () {
      const gate = yield* drainableGate;
      const killed: Array<unknown> = [];
      const threads = yield* Ref.make<Record<string, never>>({
        child: job(),
        starting: job({ status: "starting" }),
        asking: job({ asks: true }),
        sessionless: job({ strength: "weak" }),
        own: job({ lineage: "root" }),
        ended: job({ status: "completed" }),
      });
      const services = yield* Layer.build(
        HttpRouter.serve(
          Layer.mergeAll(
            MachineRoom.layer,
            // What a proxy before that T3, or another program at its address, can answer.
            HttpRouter.add("POST", "/moved/*", HttpServerResponse.redirect("/")),
            HttpRouter.add("POST", "/denied/*", HttpServerResponse.text("no", { status: 403 })),
            HttpRouter.add("POST", "/other/*", HttpServerResponse.text("hello")),
          ),
          { disableListenLog: true, disableLogger: true },
        ).pipe(
          Layer.provide(
            Layer.mergeAll(
              Layer.succeed(WorkAdmission, gate),
              Layer.succeed(ProjectionStore.ProjectionStoreV2, fakeProjections(threads)),
              Layer.succeed(ThreadManagement.ThreadManagementService, {
                getThreadRecords: (threadId: string) => {
                  const failed = { status: "failed", startedAt: null };
                  const ran = { ...failed, startedAt: at("2026-12-22T10:00:00Z") };
                  return Effect.succeed({
                    runs:
                      threadId === "unopened"
                        ? [failed]
                        : threadId === "retried"
                          ? [ran, failed]
                          : [],
                  });
                },
                forceStopThread: (input: unknown) =>
                  Effect.sync(() => {
                    killed.push(input);
                    return { outcome: "killed" };
                  }),
              } as never),
              ServerSettings.ServerSettingsService.layerTest(),
              Layer.succeed(EnvironmentAuth.EnvironmentAuth, {
                authenticateMcpClient: (request: { headers: Record<string, string | undefined> }) =>
                  request.headers.authorization === "Bearer revoked"
                    ? Effect.fail("revoked" as never)
                    : request.headers.authorization === "Bearer link"
                      ? Effect.succeed({ peerLink: true, access: "full-access" } as never)
                      : request.headers.authorization === "Bearer limited-link"
                        ? Effect.succeed({ peerLink: true, access: "read-only" } as never)
                        : Effect.succeed({ peerLink: false, access: "full-access" } as never),
              } as never),
            ),
          ),
          Layer.provideMerge(NodeHttpServer.layerTest),
        ),
      );
      const http = Context.get(services, HttpClient.HttpClient);
      const linked = (token: string, path = "") =>
        MachineRoom.askLinked(
          { resolve: () => Effect.succeed({ url: path, token }) as never },
          http,
        );
      const ask = (body: MachineRoom.MachineRoomAsk) =>
        linked("link")(EnvironmentId.make("env-pc"), body);
      const stop = (threadId: string) => ask({ action: "stop", threadId: ThreadId.make(threadId) });
      const firstTurn = (threadId: string) =>
        ask({ action: "first-turn", threadId: ThreadId.make(threadId) });

      expect(yield* firstTurn("unopened")).toEqual({ state: "unstarted" });
      expect(yield* firstTurn("retried")).toEqual({ state: "started" });
      expect(yield* firstTurn("gone")).toMatchObject({ state: "refused" });

      // No link, a link without full access, and a T3 without the route: nothing is held. Only the last one is `older`:
      // the slot filler takes that for a machine that holds nothing.
      const hold = { action: "hold" } as const;
      const codes: Record<string, string | undefined> = {};
      for (const path of ["", "/old", "/moved", "/denied", "/other"]) {
        const answer = yield* linked(path === "" ? "revoked" : "link", path)(
          EnvironmentId.make("env-pc"),
          hold,
        );
        codes[path] = answer.code;
      }
      expect(codes).toEqual({
        "": "link_refused",
        "/old": "older",
        "/moved": "unreadable",
        "/denied": "link_refused",
        "/other": "unreadable",
      });
      expect(yield* linked("limited-link")(EnvironmentId.make("env-pc"), hold)).toMatchObject({
        state: "refused",
      });
      expect(yield* gate.isHeld).toBe(false);

      const held = yield* ask(hold);
      expect(held).toMatchObject({ state: "held", by: MachineRoom.MACHINE_ROOM_BY });
      expect(held.running?.map((thread) => thread.threadId)).toEqual([
        "child",
        "starting",
        "asking",
        "sessionless",
        "own",
      ]);
      expect(yield* ask(hold)).toMatchObject({ state: "held", by: MachineRoom.MACHINE_ROOM_BY });

      for (const kept of ["starting", "asking", "sessionless", "own"]) {
        expect(yield* stop(kept)).toMatchObject({ state: "kept", why: expect.any(String) });
      }
      expect(yield* stop("ended")).toEqual({ state: "not_running" });
      expect(yield* stop("gone")).toEqual({ state: "not_running" });
      expect(killed).toEqual([]);
      expect(yield* stop("child")).toMatchObject({ state: "stopped" });
      expect(killed).toEqual([{ threadId: "child", runId: "run-1" }]);

      expect(yield* ask({ action: "release" })).toMatchObject({ state: "open" });
      expect(yield* ask({ action: "release" })).toMatchObject({ state: "open" });
      // The owner's own drain is neither taken over nor ended.
      yield* gate.startDrain({ by: "owner", trigger: "owner" } as never);
      expect(yield* ask(hold)).toMatchObject({ state: "held", by: "owner" });
      expect(yield* ask({ action: "release" })).toMatchObject({ state: "held", by: "owner" });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );
});
