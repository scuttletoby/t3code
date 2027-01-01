import { resolveProviderProbeTimeoutMs } from "@t3tools/provider-core/server/snapshotProbe";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schedule from "effect/Schedule";
import type * as Scope from "effect/Scope";
import type { CodexAppServerError } from "effect-codex-app-server/errors";

const checked = new WeakSet<Scope.Scope>();
const firstCheckMs = 5 * 60_000;

// Codex 0.180.0 reserves the writer for 900 seconds after its last checkpoint
// (codex-rs/rollout/src/metadata.rs). Only Codex can decide when to reclaim it.
// Back off between exited waiters and give a new writer its full probe budget.
const writerWait = Schedule.exponential("5 seconds").pipe(
  Schedule.modifyDelay(({ duration }) =>
    Effect.succeed(Duration.min(duration, Duration.minutes(1))),
  ),
  Schedule.upTo({ duration: "15 minutes" }),
);

export const pending: { message?: string } = {
  message:
    "Codex is getting ready. After an interrupted start, checking saved chats can take 15 minutes or more.",
};

// Both drivers serialize checks under the instance refresh permit and pass the same
// lifetime scope until the instance is replaced. Only extend the probe's private env.
export function prepare(scope: Scope.Scope, env: NodeJS.ProcessEnv) {
  const first = !checked.has(scope);
  if (first)
    env.T3CODE_CODEX_PROBE_TIMEOUT_MS = String(
      resolveProviderProbeTimeoutMs("codex", firstCheckMs, env),
    );

  // Each attempt already has a deadline and closes its scope before we retry.
  // An interruption, timeout or failed start leaves the cold allowance intact.
  return <A, R>(probe: Effect.Effect<Option.Option<A>, CodexAppServerError, R>) =>
    probe.pipe(
      Effect.retry({
        while: (error) =>
          first &&
          error._tag === "CodexAppServerProcessExitedError" &&
          error.stderr?.includes("timed out waiting for state db backfill") === true,
        times: 20,
        schedule: writerWait,
      }),
      Effect.tap((snapshot) =>
        Effect.sync(() => {
          if (Option.isSome(snapshot)) checked.add(scope);
        }),
      ),
    );
}
