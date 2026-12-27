import type { ServerProvider } from "@t3tools/contracts/server";
import type { ServerSettingsError } from "@t3tools/contracts/settings";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Random from "effect/Random";
import * as Ref from "effect/Ref";
import type * as Semaphore from "effect/Semaphore";

// The drivers return ordinary snapshots even for deadlines. Match only their own status
// diagnostics, never a timeout mentioned in arbitrary CLI output or an optional usage read.
function timedOut(probe: ServerProvider) {
  if (!probe.enabled || probe.auth.status === "unauthenticated") return false;
  return (
    (probe.driver === "codex" &&
      probe.message === "Timed out while checking Codex app-server provider status.") ||
    (probe.driver === "claudeAgent" &&
      (probe.message ===
        "Claude Agent CLI is installed but failed to run. Timed out while running command." ||
        /^Timed out after [\d.]+s while checking Claude account status\.$/.test(
          probe.message ?? "",
        )))
  );
}

export const makeProbeRecovery = Effect.fn("makeProbeRecovery")(function* <
  A extends { readonly snapshot: ServerProvider },
>(state: Ref.Ref<A>) {
  let lastReady: string | undefined;
  let retryAt: bigint | undefined;
  const initialDelay = 30_000;
  let delay = initialDelay;
  yield* Effect.addFinalizer(() =>
    Effect.sync(() => {
      retryAt = undefined;
    }),
  );

  // Full checks share the instance lock. Count from completion on a monotonic clock.
  const postpone = Effect.gen(function* () {
    const wait = yield* Random.nextIntBetween(delay, delay + delay / 2);
    retryAt = (yield* Clock.currentTimeNanos) + BigInt(wait) * 1_000_000n;
    delay = Math.min(delay * 2, 20 * 60_000);
  });

  const record = Effect.fn("ProbeRecovery.record")(function* (probe: ServerProvider) {
    if (!timedOut(probe)) {
      retryAt = undefined;
      delay = initialDelay;
      if (probe.status === "ready") lastReady = probe.checkedAt;
      if (!probe.enabled || probe.auth.status === "unauthenticated") lastReady = undefined;
      return probe;
    }
    yield* postpone;
    return {
      ...probe,
      status: "warning" as const,
      message:
        "Could not check provider status in time." +
        (lastReady ? ` Last successful check at ${lastReady}.` : ""),
    };
  });

  const checks = (
    usage: (row: ServerProvider) => unknown,
    health: (row: ServerProvider) => boolean,
  ) =>
    Ref.get(state).pipe(
      Effect.map(
        ({ snapshot }) =>
          retryAt === undefined &&
          snapshot.enabled &&
          (Boolean(usage(snapshot)) || health(snapshot)),
      ),
    );

  // The server sweeps instances serially. Skip a busy provider and revalidate under the
  // same permit as manual refresh, which may have already repaired or disabled it.
  const retry = (lock: Semaphore.Semaphore, check: Effect.Effect<void, ServerSettingsError>) =>
    Effect.fnUntraced(function* (allowed: Effect.Effect<boolean>) {
      const due = retryAt;
      if (due === undefined || (yield* Clock.currentTimeNanos) < due || !(yield* allowed)) return;
      yield* lock.withPermitsIfAvailable(1)(
        Effect.suspend(() =>
          retryAt === due ? check.pipe(Effect.catch(() => postpone)) : Effect.void,
        ),
      );
    });

  return { checks, record, retry };
});
