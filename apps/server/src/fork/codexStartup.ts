import { resolveProviderProbeTimeoutMs } from "@t3tools/provider-core/server/snapshotProbe";
import * as Effect from "effect/Effect";
import * as Schedule from "effect/Schedule";
import type * as Scope from "effect/Scope";
import type { CodexAppServerError } from "effect-codex-app-server/errors";

const started = new WeakSet<Scope.Scope>();
const firstCheckMs = 5 * 60_000;

export const pending: { message?: string } = {
  message: "Codex is getting ready. Checking saved chats can take a few minutes.",
};

// Both drivers serialize checks under the instance refresh permit and pass the same
// lifetime scope until the instance is replaced. Only extend the probe's private env.
export function prepare(scope: Scope.Scope, env: NodeJS.ProcessEnv) {
  const first = !started.has(scope);
  started.add(scope);
  if (first)
    env.T3CODE_CODEX_PROBE_TIMEOUT_MS = String(
      resolveProviderProbeTimeoutMs("codex", firstCheckMs, env),
    );

  // Codex can exit while waiting on a previous index writer. Retry only after that
  // process exits and its scope closes. The caller's deadline bounds all attempts.
  return <A, R>(probe: Effect.Effect<A, CodexAppServerError, R | Scope.Scope>) =>
    probe.pipe(
      Effect.scoped,
      Effect.retry({
        while: (error) =>
          first &&
          error._tag === "CodexAppServerProcessExitedError" &&
          error.stderr?.includes("timed out waiting for state db backfill") === true,
        times: 8,
        schedule: Schedule.spaced("5 seconds"),
      }),
      Effect.tapError((error) =>
        Effect.sync(() => {
          if (first && error._tag === "CodexAppServerSpawnError") started.delete(scope);
        }),
      ),
    );
}
