/**
 * Fork (NF10): mounts `/mcp` at boot but imports McpHttpServer.ts and registers its tools only
 * later, so the window does not wait for them: at the first request, or a few seconds after the
 * server is ready, whichever comes first. McpOAuth.ts takes the client tag from here too, since
 * importing it from McpHttpServer.ts would load that file at boot again.
 */
import * as Cause from "effect/Cause";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import type * as Layer from "effect/Layer";
import * as Scope from "effect/Scope";
import * as SynchronizedRef from "effect/SynchronizedRef";
import { HttpRouter, HttpServerResponse } from "effect/http";

import { MCP_HTTP_PATH } from "../httpCors.ts";
import type * as McpHttpServer from "../mcp/McpHttpServer.ts";
import { withoutParentSpan } from "../serverActivation.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";

/** Upstream's tag: services are found by key, and the type import is erased at run time. */
export const McpClientAuthenticator = Context.Service(
  "t3/mcp/McpHttpServer/McpClientAuthenticator",
) as unknown as typeof McpHttpServer.McpClientAuthenticator;

/** The methods upstream's transport answers (405 for most); any other one never reached it. */
const METHODS = ["GET", "PUT", "PATCH", "OPTIONS", "DELETE", "POST"] as const;

/** Long enough for the window to draw: loading keeps the event loop busy for a moment. */
const LOAD_AFTER_READY = Duration.seconds(5);

const notLoaded = HttpServerResponse.jsonUnsafe(
  { error: "mcp_not_loaded", message: "T3's tools could not be loaded. Try again." },
  { status: 503, headers: { "cache-control": "no-store", "retry-after": "1" } },
);

let loadNow: Effect.Effect<void> | undefined;

/**
 * Loads the tools now and waits for them, for the server's own calls to a tool, which make no
 * `/mcp` request (fillerDelegate.ts, reviewRules/lensStartServer.ts). Does nothing once they are
 * loaded, or where no server mounts them; after a failed load the caller finds no tool server.
 */
export const loadTools = Effect.suspend(() => loadNow ?? Effect.void);

export const makeLayer = <A, E, R>(
  importModule: () => Promise<{ readonly layer: Layer.Layer<A, E, R> }>,
) =>
  HttpRouter.use((router) =>
    Effect.gen(function* () {
      const serverScope = yield* Effect.scope;
      const services =
        yield* Effect.context<
          Exclude<Effect.Services<ReturnType<typeof HttpRouter.toHttpEffect<A, E, R>>>, Scope.Scope>
        >();
      // Its own scope, so a failed try leaves nothing behind for the next one.
      const load = Effect.gen(function* () {
        const scope = yield* Scope.fork(serverScope);
        return yield* Effect.promise(importModule).pipe(
          Effect.flatMap((module) => HttpRouter.toHttpEffect(module.layer)),
          Scope.provide(scope),
          Effect.onError((cause) => Scope.close(scope, Exit.failCause(cause))),
        );
      }).pipe(
        Effect.tapCause((cause) =>
          Cause.hasInterruptsOnly(cause)
            ? Effect.void
            : Effect.logError("T3's MCP server failed to load; the next request tries again", {
                cause: Cause.pretty(cause),
              }),
        ),
        Effect.withSpan("fork.lazyMcpHttpServer.load"),
        withoutParentSpan,
        // The server's services only: the first request's must not stay with the tools.
        Effect.updateContext((_request: Context.Context<never>) => services),
      );

      // Owned by the server, not by the request that starts it, which may be given up.
      const current = yield* SynchronizedRef.make<
        Fiber.Fiber<Effect.Success<typeof load>, Effect.Error<typeof load>> | undefined
      >(undefined);
      const start = SynchronizedRef.modifyEffect(current, (fiber) => {
        const exit = fiber?.pollUnsafe();
        return fiber !== undefined && (exit === undefined || Exit.isSuccess(exit))
          ? Effect.succeed([fiber, fiber] as const)
          : Effect.map(Effect.forkIn(load, serverScope), (next) => [next, next] as const);
      }).pipe(Effect.uninterruptible);

      const loaded = Effect.flatMap(start, Fiber.await);
      const own = Effect.asVoid(loaded);
      yield* Effect.acquireRelease(
        Effect.sync(() => {
          loadNow = own;
        }),
        () =>
          Effect.sync(() => {
            if (loadNow === own) loadNow = undefined;
          }),
      );

      const handler = loaded.pipe(
        Effect.flatMap((exit) => (Exit.isSuccess(exit) ? exit.value : Effect.succeed(notLoaded))),
      );
      for (const method of METHODS) yield* router.add(method, MCP_HTTP_PATH, handler);

      const lifecycle = yield* ServerLifecycleEvents.ServerLifecycleEvents;
      yield* lifecycle.awaitReady.pipe(
        Effect.andThen(Effect.sleep(LOAD_AFTER_READY)),
        Effect.andThen(start),
        withoutParentSpan,
        Effect.forkScoped,
      );
    }),
  );

export const layer = makeLayer(() => import("../mcp/McpHttpServer.ts"));
