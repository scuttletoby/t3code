import * as Clock from "effect/Clock";
import * as Console from "effect/Console";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as ScopedRef from "effect/ScopedRef";

import { EnvironmentAuth } from "../auth/EnvironmentAuth.ts";
import { SessionStore } from "../auth/SessionStore.ts";
import {
  AcpMcpBridgeError,
  type McpToolSession,
  type mcpToolSession,
} from "../mcp/AcpMcpStdioBridge.ts";

const ttl = Duration.minutes(5);

/** What went wrong at the bottom, such as SQLite's "database is locked"; the wrappers hide it. */
const rootReason = (error: Error): string => {
  let root = error;
  for (let depth = 0; depth < 10 && root.cause instanceof Error; depth++) root = root.cause;
  return root.message.replace(/\.$/, "");
};

export const connect = Effect.fn("cli.thread.connect")(function* (
  origin: string,
  access: "read-only" | "full-access",
  connector: typeof mcpToolSession,
) {
  const auth = yield* EnvironmentAuth;
  const store = yield* SessionStore;
  const open = Effect.gen(function* () {
    const issued = yield* Effect.acquireRelease(
      auth
        .issueMcpClientSession({
          label: "t3 thread cli",
          access,
          ttl,
          peerLink: false,
          client: { deviceType: "bot" },
        })
        .pipe(
          Effect.mapError(
            (cause) =>
              new AcpMcpBridgeError({
                message: `Could not sign in through the database: ${rootReason(cause)}.`,
                cause,
              }),
          ),
        ),
      ({ sessionId }) =>
        auth
          .revokeSession(sessionId)
          .pipe(
            Effect.catch(() =>
              Console.error(
                "Warning: could not revoke the CLI session. It will expire automatically.",
              ),
            ),
          ),
    );
    // The server watches the row until a streaming response finishes. A slow
    // request can outlast the token that admitted it. Start at minute three,
    // after ordinary waits have already rotated, and retry every minute.
    yield* Effect.gen(function* () {
      yield* Effect.sleep("1 minute");
      const now = yield* DateTime.now;
      yield* store
        .extend(issued.sessionId, DateTime.addDuration(now, ttl), Duration.zero)
        .pipe(Effect.ignore);
    }).pipe(Effect.forever, Effect.delay("2 minutes"), Effect.forkScoped);
    const session = yield* connector({
      endpoint: new URL("/mcp", origin).href,
      authorization: `Bearer ${issued.token}`,
      clientName: "t3-thread-cli",
    }).pipe(Effect.interruptible);
    return { session, expiresAt: issued.expiresAt };
  });
  // The token itself has a signed expiry. Rotate between calls so a suspended
  // CLI can resume without resurrecting an expired credential.
  const current = yield* ScopedRef.fromAcquire(open);
  const rotate = ScopedRef.set(current, open).pipe(
    Effect.retry({ times: 1 }),
    Effect.mapError(
      (cause) => new AcpMcpBridgeError({ message: "Could not renew the CLI session.", cause }),
    ),
  );
  return {
    call: Effect.fn("cli.thread.sessionCall")(function* (
      tool: string,
      args: Readonly<Record<string, unknown>>,
    ) {
      const active = yield* ScopedRef.get(current);
      if (
        active.expiresAt.epochMilliseconds - (yield* Clock.currentTimeMillis) <=
        Duration.toMillis(ttl) / 2
      ) {
        yield* rotate;
      }
      const call = Effect.flatMap(ScopedRef.get(current), ({ session }) =>
        session.call(tool, args),
      );
      // A server restart can drop the HTTP session. Never replay a mutation.
      return yield* call.pipe(
        Effect.catchIf(
          (error) =>
            (tool === "t3_thread_wait" || tool === "t3_thread_read") &&
            error.rpcError === undefined,
          () => Effect.andThen(rotate, call),
        ),
      );
    }),
  } satisfies McpToolSession;
});
