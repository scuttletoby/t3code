import { NodeHttpServer } from "@effect/platform-node";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { ProviderInstanceId, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Scope from "effect/Scope";
import {
  HttpBody,
  HttpClient,
  HttpClientRequest,
  HttpRouter,
  HttpServerResponse,
} from "effect/http";
import { TestClock } from "effect/testing";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as McpOAuth from "../auth/McpOAuth.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpSessionRegistry from "../mcp/McpSessionRegistry.ts";
import { descriptorOf } from "../peer/PeerLinks.testkit.ts";
import * as Sqlite from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as LazyMcpHttpServer from "./lazyMcpHttpServer.ts";

const box = descriptorOf("environment", "Box");
const post = Effect.flatMap(HttpClient.HttpClient, (client) => client.post("/mcp"));
const status = Effect.map(post, (response) => response.status);

/** A module whose tools answer 200 once `build` ran, and how often it was imported and closed. */
const fakeModule = (build: Effect.Effect<void>) => {
  const counts = { imports: 0, closed: 0 };
  const layer = HttpRouter.use((router) =>
    Effect.gen(function* () {
      yield* Effect.addFinalizer(() => Effect.sync(() => (counts.closed += 1)));
      yield* build;
      yield* router.add("POST", "/mcp", HttpServerResponse.text("tools"));
    }),
  );
  return { counts, layer };
};

const serve = <E, R>(layer: Layer.Layer<never, E, R>) =>
  HttpRouter.serve(layer, { disableListenLog: true, disableLogger: true }).pipe(Layer.build);

const layerServer = Layer.merge(NodeHttpServer.layerTest, ServerLifecycleEvents.layer);

it.effect("many first requests share one load, also when the one that started it is given up", () =>
  Effect.gen(function* () {
    const building = yield* Deferred.make<void>();
    const finish = yield* Deferred.make<void>();
    const fake = fakeModule(
      Deferred.succeed(building, undefined).pipe(Effect.andThen(Deferred.await(finish))),
    );
    yield* serve(
      LazyMcpHttpServer.makeLayer(async () => {
        fake.counts.imports += 1;
        return fake;
      }),
    );
    expect(fake.counts.imports).toBe(0);

    const first = yield* Effect.forkChild(status);
    yield* Deferred.await(building);
    const others = yield* Effect.forkChild(
      Effect.all(
        Array.from({ length: 20 }, () => status),
        { concurrency: "unbounded" },
      ),
    );
    yield* Fiber.interrupt(first);
    yield* Deferred.succeed(finish, undefined);

    expect(new Set(yield* Fiber.join(others))).toEqual(new Set([200]));
    expect(yield* status).toBe(200);
    expect(fake.counts).toEqual({ imports: 1, closed: 0 });
  }).pipe(Effect.scoped, Effect.provide(layerServer)),
);

it.effect("a load that failed answers 503, leaves nothing open, and the next request loads", () =>
  Effect.gen(function* () {
    let built = 0;
    const fake = fakeModule(
      Effect.suspend(() => ((built += 1) === 1 ? Effect.die("half-way") : Effect.void)),
    );
    yield* serve(
      LazyMcpHttpServer.makeLayer(async () => {
        fake.counts.imports += 1;
        if (fake.counts.imports === 1) throw new Error("file is missing");
        return fake;
      }),
    );
    expect(yield* status).toBe(503);
    expect(yield* status).toBe(503);
    expect(fake.counts).toEqual({ imports: 2, closed: 1 });
    expect(yield* status).toBe(200);
    expect(yield* status).toBe(200);
    expect(fake.counts).toEqual({ imports: 3, closed: 1 });
  }).pipe(Effect.scoped, Effect.provide(layerServer)),
);

it.effect(
  "the server's own call to a tool loads the tools, and a failed load does not end it",
  () =>
    Effect.gen(function* () {
      yield* LazyMcpHttpServer.loadTools;
      const fake = fakeModule(Effect.void);
      yield* serve(
        LazyMcpHttpServer.makeLayer(async () => {
          fake.counts.imports += 1;
          if (fake.counts.imports === 1) throw new Error("file is missing");
          return fake;
        }),
      );
      yield* LazyMcpHttpServer.loadTools;
      expect(fake.counts.imports).toBe(1);
      yield* LazyMcpHttpServer.loadTools;
      yield* LazyMcpHttpServer.loadTools;
      expect(yield* status).toBe(200);
      expect(fake.counts.imports).toBe(2);
    }).pipe(Effect.scoped, Effect.provide(layerServer)),
);

it.effect("a server that stops in the middle of the load closes what was opened", () =>
  Effect.gen(function* () {
    const building = yield* Deferred.make<void>();
    const fake = fakeModule(
      Deferred.succeed(building, undefined).pipe(Effect.andThen(Effect.never)),
    );
    const scope = yield* Scope.make();
    yield* serve(LazyMcpHttpServer.makeLayer(async () => fake)).pipe(Scope.provide(scope));
    const waiting = yield* Effect.forkChild(Effect.exit(post));
    yield* Deferred.await(building);
    const stopped = yield* Effect.forkChild(Scope.close(scope, Exit.void));
    // The stop first gives the open request its time to end.
    yield* TestClock.adjust("1 minute");
    yield* Fiber.join(stopped);
    yield* Fiber.join(waiting);
    expect(fake.counts.closed).toBe(1);
  }).pipe(Effect.scoped, Effect.provide(layerServer)),
);

it.effect("loads by itself a few seconds after the server is ready, not before", () =>
  Effect.gen(function* () {
    const loaded = yield* Deferred.make<void>();
    const fake = fakeModule(Deferred.succeed(loaded, undefined).pipe(Effect.asVoid));
    yield* serve(
      LazyMcpHttpServer.makeLayer(async () => {
        fake.counts.imports += 1;
        return fake;
      }),
    );
    yield* TestClock.adjust("1 hour");
    expect(fake.counts.imports).toBe(0);

    const events = yield* ServerLifecycleEvents.ServerLifecycleEvents;
    yield* events.publish({
      version: 1,
      type: "ready",
      payload: { at: "2027-01-02T00:00:00.000Z", environment: box },
    });
    yield* TestClock.adjust("4 seconds");
    expect(fake.counts.imports).toBe(0);
    yield* TestClock.adjust("1 second");
    yield* Deferred.await(loaded);
    expect(yield* status).toBe(200);
    expect(fake.counts.imports).toBe(1);
  }).pipe(Effect.scoped, Effect.provide(layerServer)),
);

it.effect("an agent and a signed-in outside client are let in by the first request and later", () =>
  Effect.gen(function* () {
    const registry = yield* McpSessionRegistry.McpSessionRegistry;
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const agent = yield* registry.issue({
      threadId: ThreadId.make("thread-lazy"),
      providerInstanceId: ProviderInstanceId.make("codex"),
    });
    const outside = yield* auth.issueMcpClientSession({
      label: "Script",
      access: "read-only",
      peerLink: false,
      client: { deviceType: "bot" },
    });
    const request = (method: "GET" | "PUT" | "PATCH" | "OPTIONS" | "POST", token?: string) =>
      HttpClient.execute(
        HttpClientRequest.make(method)("/mcp", {
          headers: {
            accept: "application/json, text/event-stream",
            ...(token === undefined ? {} : { authorization: token }),
          },
          ...(method === "POST"
            ? {
                body: HttpBody.text(
                  `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"lazy","version":"1"}}}`,
                  "application/json",
                ),
              }
            : {}),
        }),
      );

    // Each caller as the very first request of a fresh server, then again on a loaded one.
    for (const [token, expected] of [
      [agent.config.authorizationHeader, 200],
      [`Bearer ${outside.token}`, 200],
      [undefined, 401],
    ] as const) {
      yield* Effect.gen(function* () {
        yield* serve(
          LazyMcpHttpServer.makeLayer(async () => ({
            layer: McpHttpServer.layerMcpTransport(Layer.empty),
          })).pipe(Layer.provide(McpOAuth.layerMcpClientAuthenticator)),
        );
        for (const turn of ["first", "later"]) {
          const response = yield* request("POST", token);
          expect(response.status, turn).toBe(expected);
          // How an outside client finds the sign-in page.
          if (expected === 401) {
            expect(response.headers["www-authenticate"]).toContain("resource_metadata=");
          }
        }
        for (const method of ["GET", "PUT", "PATCH", "OPTIONS"] as const) {
          const response = yield* request(method, agent.config.authorizationHeader);
          expect(response.status, method).toBe(405);
        }
      }).pipe(Effect.scoped, Effect.provide(Layer.fresh(layerServer)));
    }
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(EnvironmentAuth.layer, McpSessionRegistry.layer).pipe(
        Layer.provideMerge(
          Layer.succeed(ServerEnvironment.ServerEnvironment, {
            getEnvironmentId: Effect.succeed(box.environmentId),
            getDescriptor: Effect.succeed(box),
          }),
        ),
        Layer.provideMerge(Sqlite.layerMemory),
        Layer.provide(ServerSecretStore.layer),
        Layer.provideMerge(ManagedPolicy.layerTest()),
        Layer.provideMerge(ServerSettings.layerTest()),
        Layer.provideMerge(ServerEnvironment.layerIdentity),
        Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "t3-lazy-mcp-test-" })),
        Layer.provideMerge(
          Layer.mergeAll(NodeHttpServer.layerTest, NodeServices.layer, NodeCrypto.layer),
        ),
      ),
    ),
  ),
);

it("uses upstream's client tag: a service given under one is found under the other", () => {
  const given = { authenticate: () => Effect.undefined };
  expect(
    Context.get(
      Context.make(LazyMcpHttpServer.McpClientAuthenticator, given),
      McpHttpServer.McpClientAuthenticator,
    ),
  ).toBe(given);
});
