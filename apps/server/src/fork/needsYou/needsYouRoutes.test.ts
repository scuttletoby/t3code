// The needs-you step routes in a real router and HTTP server, with a fake auth, store and threads:
// who may list and press Done, what a bad request gets, that an unreadable file is never listed as
// empty, that Done settles a step once, and that `fork.ownerRead` / `fork.ownerAct` (fork issue 2269)
// read and press the same store.
import { describe, expect, it } from "@effect/vitest";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import { AuthOrchestrationOperateScope, AuthOrchestrationReadScope } from "@t3tools/contracts/auth";
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { NEEDS_YOU_STEP_DONE_PATH, NEEDS_YOU_STEPS_PATH } from "@t3tools/contracts/settings";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import type * as EnvironmentAuth from "../../auth/EnvironmentAuth.ts";
import * as OwnerViews from "../ownerViews/ownerViewsRpc.ts";
import { handleDone, handleList, listSteps, markDone } from "./needsYouRoutes.ts";
import type { NeedsYouStore, StepsRead } from "./needsYouStore.ts";
import type { StepRecord } from "./needsYouSteps.ts";

/** `authorization: Bearer <scopes, comma separated>`; no header is no session. */
const auth = {
  authenticateHttpRequest: (request: { readonly headers: Record<string, string | undefined> }) => {
    const header = request.headers["authorization"];
    return header === undefined
      ? Effect.fail("no session")
      : Effect.succeed({ scopes: header.replace("Bearer ", "").split(",") });
  },
} as unknown as Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;

const READ = { authorization: `Bearer ${AuthOrchestrationReadScope}` };
const OPERATE = {
  authorization: `Bearer ${AuthOrchestrationReadScope},${AuthOrchestrationOperateScope}`,
};

const step = (id: string, threadId: string, createdAt: number): StepRecord => ({
  id,
  threadId,
  step: `do ${id}`,
  why: "",
  createdAt,
  state: "open",
  settledAt: null,
});

/** `thread:a` is titled "Build", `thread:broken` dies on read, any other thread is gone. */
const threads = {
  getThreadShell: (threadId: ThreadId) =>
    threadId === "thread:broken"
      ? Effect.die("read failed")
      : Effect.succeed(
          threadId === "thread:a"
            ? ({ title: "Build", deletedAt: null } as unknown as OrchestrationV2ThreadShell)
            : null,
        ),
};

const serve = (initial: StepsRead) =>
  Effect.gen(function* () {
    let current = initial;
    const store: NeedsYouStore = {
      read: Effect.sync(() => current),
      update: (change) =>
        Effect.suspend(() => {
          if (!current.ok) return Effect.fail(`unreadable: ${current.issue}`);
          const decided = change(current.records);
          if (decided.records !== null) current = { ok: true, records: decided.records };
          return Effect.succeed(decided.answer);
        }),
    };
    const routes = Layer.mergeAll(
      HttpRouter.add("GET", NEEDS_YOU_STEPS_PATH, handleList(auth, store, threads)),
      HttpRouter.add("POST", NEEDS_YOU_STEP_DONE_PATH, handleDone(auth, store)),
    );
    const services = yield* Layer.build(
      HttpRouter.serve(routes, { disableListenLog: true, disableLogger: true }).pipe(
        Layer.provideMerge(NodeHttpServer.layerTest),
      ),
    );
    return {
      client: Context.get(services, HttpClient.HttpClient),
      records: () => current,
      store,
    };
  });

describe("needs-you step routes (#808 row 7)", () => {
  it.effect("the list: read scope, open steps oldest first with titles, gone threads removed", () =>
    Effect.gen(function* () {
      const { client } = yield* serve({
        ok: true,
        records: [
          step("late", "thread:a", 20),
          { ...step("settled", "thread:a", 5), state: "done", settledAt: 6 },
          step("early", "thread:broken", 10),
          step("gone", "thread:gone", 15),
        ],
      });
      const get = (headers: Record<string, string> = {}) =>
        client.execute(
          HttpClientRequest.get(NEEDS_YOU_STEPS_PATH).pipe(HttpClientRequest.setHeaders(headers)),
        );
      expect((yield* get()).status).toBe(401);
      expect((yield* get({ authorization: "Bearer other" })).status).toBe(403);
      const response = yield* get(READ);
      expect(response.status).toBe(200);
      expect(response.headers["cache-control"]).toBe("no-store");
      const body = (yield* response.json) as {
        state: string;
        steps: ReadonlyArray<{ id: string; threadTitle: string | null }>;
      };
      expect(body.state).toBe("read");
      expect(body.steps.map((s) => [s.id, s.threadTitle])).toEqual([
        ["early", null],
        ["late", "Build"],
      ]);
    }),
  );

  it.effect("Waiting on you retains open steps after Stop and interrupted runs", () =>
    Effect.gen(function* () {
      const store = {
        read: Effect.succeed<StepsRead>({ ok: true, records: [step("login", "thread:a", 1)] }),
      };
      for (const status of ["cancelled", "interrupted"] as const) {
        const result = yield* listSteps(store, {
          getThreadShell: () =>
            Effect.succeed({
              status,
              title: "Build",
              archivedAt: null,
              deletedAt: null,
            } as OrchestrationV2ThreadShell),
        });
        expect(result).toMatchObject({
          state: "read",
          steps: [{ id: "login", threadTitle: "Build" }],
        });
      }
    }),
  );

  it.effect("a thread read that dies lists its step without a title, not a 500", () =>
    Effect.gen(function* () {
      const store = {
        read: Effect.succeed<StepsRead>({ ok: true, records: [step("s", "thread:broken", 1)] }),
      };
      const request = HttpServerRequest.fromWeb(
        new Request(`http://localhost${NEEDS_YOU_STEPS_PATH}`, { headers: READ }),
      );
      const response = HttpServerResponse.toWeb(
        yield* handleList(auth, store, threads).pipe(
          Effect.provideService(HttpServerRequest.HttpServerRequest, request),
        ),
      );
      expect(response.status).toBe(200);
      const body = (yield* Effect.promise(() => response.json())) as {
        steps: ReadonlyArray<{ id: string; threadTitle: string | null }>;
      };
      expect(body.steps.map((s) => [s.id, s.threadTitle])).toEqual([["s", null]]);
    }),
  );

  it.effect("an unreadable file answers unreadable with the reason, never an empty list", () =>
    Effect.gen(function* () {
      const { client } = yield* serve({ ok: false, issue: "it is not JSON" });
      const response = yield* client.execute(
        HttpClientRequest.get(NEEDS_YOU_STEPS_PATH).pipe(HttpClientRequest.setHeaders(READ)),
      );
      expect(yield* response.json).toEqual({ state: "unreadable", issue: "it is not JSON" });
      const done = yield* client.execute(
        HttpClientRequest.post(NEEDS_YOU_STEP_DONE_PATH).pipe(
          HttpClientRequest.setHeaders(OPERATE),
          HttpClientRequest.bodyJsonUnsafe({ id: "x" }),
        ),
      );
      expect(yield* done.json).toEqual({ state: "unreadable" });
    }),
  );

  it.effect("Done: operate scope, an id, and a step settled once", () =>
    Effect.gen(function* () {
      const { client, records } = yield* serve({ ok: true, records: [step("s1", "thread:a", 1)] });
      const post = (body: unknown, headers: Record<string, string> = OPERATE) =>
        client.execute(
          HttpClientRequest.post(NEEDS_YOU_STEP_DONE_PATH).pipe(
            HttpClientRequest.setHeaders(headers),
            HttpClientRequest.bodyJsonUnsafe(body),
          ),
        );
      expect((yield* post({ id: "s1" }, {})).status).toBe(401);
      expect((yield* post({ id: "s1" }, READ)).status).toBe(403);
      expect((yield* post({})).status).toBe(400);
      expect((yield* post({ id: "" })).status).toBe(400);
      expect(yield* (yield* post({ id: "s1" })).json).toEqual({ state: "done" });
      expect(yield* (yield* post({ id: "s1" })).json).toEqual({ state: "already" });
      expect(yield* (yield* post({ id: "nope" })).json).toEqual({ state: "unknown" });
      const after = records();
      expect(after.ok && after.records.map((r) => r.state)).toEqual(["done"]);
    }),
  );

  it.effect("over the RPC: the same steps, one Done for both ways, a press again already", () =>
    Effect.gen(function* () {
      const { client, store } = yield* serve({
        ok: true,
        records: [step("s1", "thread:a", 1), step("s2", "thread:a", 2)],
      });
      // As the layer registers them: the route's own store.
      yield* OwnerViews.register({
        steps: listSteps(store, threads),
        stepDone: (id) => markDone(store, id),
      });
      const read = yield* OwnerViews.read({ view: "steps" });
      expect(read.view === "steps" && read.steps.state === "read" && read.steps.steps.length).toBe(
        2,
      );
      expect(yield* OwnerViews.act({ act: "stepDone", id: "s1" })).toEqual({
        act: "stepDone",
        answer: { state: "done" },
      });
      // A second press, from another device over HTTP, finds it settled.
      const again = yield* client.execute(
        HttpClientRequest.post(NEEDS_YOU_STEP_DONE_PATH).pipe(
          HttpClientRequest.setHeaders(OPERATE),
          HttpClientRequest.bodyJsonUnsafe({ id: "s1" }),
        ),
      );
      expect(yield* again.json).toEqual({ state: "already" });
      const after = yield* OwnerViews.read({ view: "steps" });
      expect(
        after.view === "steps" &&
          after.steps.state === "read" &&
          after.steps.steps.map((s) => s.id),
      ).toEqual(["s2"]);
    }).pipe(Effect.provide(OwnerViews.layer)),
  );
});
