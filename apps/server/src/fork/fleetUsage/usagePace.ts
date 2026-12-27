/**
 * Fork (waste report, fork issue 871 S2): `usage-pace.json` in the server's state folder, each
 * account's standing against its pace, written whole again at each new usage read, for the
 * gardener's `usage-pace` check. Ids are hashed as in usageSnapshot.ts: the report may be public.
 */
import type { ServerProvider } from "@t3tools/contracts/server";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import { ServerConfig } from "../../config.ts";
import { ProviderRegistry } from "../../provider/ProviderRegistry.ts";
import { forkParked } from "../../serverActivation.ts";
import { type InstancePace, UsagePacer } from "../../usage/UsagePacer.ts";
import { standingOf } from "../../usage/UsagePacingGate.ts";
import { accountKey, providerIdentity } from "./usageSnapshot.ts";

export const USAGE_PACE_FILE = "usage-pace.json";

const PaceWindow = Schema.Struct({
  id: Schema.String,
  kind: Schema.String,
  label: Schema.String,
  verdict: Schema.Literals(["ahead", "onPace", "behind", "unknown"]),
  unknownReason: Schema.optional(Schema.String),
  usedPercent: Schema.NullOr(Schema.Number),
  /** The share of the window that has passed: the even pace. */
  elapsedPercent: Schema.NullOr(Schema.Number),
  /** `usedPercent - elapsedPercent`; null when either is unknown. */
  aheadPoints: Schema.NullOr(Schema.Number),
  resetsAt: Schema.NullOr(Schema.String),
});

const PaceAccount = Schema.Struct({
  key: Schema.String,
  driver: Schema.String,
  standing: Schema.Literals(["ahead", "room", "noLimits", "unknown"]),
  unknownReason: Schema.optional(Schema.String),
  /** The newest usage read of the account; null when it was never read. */
  checkedAt: Schema.NullOr(Schema.String),
  windows: Schema.Array(PaceWindow),
});

export const UsagePaceFile = Schema.Struct({
  version: Schema.Literal(1),
  writtenAt: Schema.String,
  accounts: Schema.Array(PaceAccount),
});
export type UsagePaceFile = typeof UsagePaceFile.Type;
type PaceAccount = typeof PaceAccount.Type;
const encodeFile = Schema.encodeEffect(Schema.fromJsonString(UsagePaceFile));

const accountOf = (provider: ServerProvider, pace: InstancePace, nowMs: number): PaceAccount => {
  const standing = standingOf(pace, nowMs);
  return {
    key: accountKey({ ...providerIdentity(provider), local: provider.instanceId }),
    driver: provider.driver,
    standing: standing.kind,
    ...(standing.kind === "unknown" ? { unknownReason: standing.reason } : {}),
    checkedAt: pace.checkedAt,
    windows: pace.windows.map((window) => ({
      id: window.id,
      kind: window.kind,
      label: window.label,
      verdict: window.verdict,
      ...(window.unknownReason === undefined ? {} : { unknownReason: window.unknownReason }),
      usedPercent: window.usedPercent,
      elapsedPercent: window.pacePercent,
      aheadPoints:
        window.usedPercent === null || window.pacePercent === null
          ? null
          : window.usedPercent - window.pacePercent,
      resetsAt: window.resetsAt,
    })),
  };
};

const readMs = (account: PaceAccount) =>
  account.checkedAt === null ? Number.NEGATIVE_INFINITY : Date.parse(account.checkedAt);

/**
 * One entry per account: two instances of one login share its limits, so the newest read stands.
 * An instance that is not configured (only its pacing settings are left) has no account.
 */
export function paceFileContents(
  providers: ReadonlyArray<ServerProvider>,
  paces: ReadonlyArray<InstancePace>,
  nowMs: number,
): UsagePaceFile {
  const byKey = new Map<string, PaceAccount>();
  for (const pace of paces) {
    const provider = providers.find((entry) => entry.instanceId === pace.instanceId);
    if (provider === undefined) continue;
    const account = accountOf(provider, pace, nowMs);
    const seen = byKey.get(account.key);
    if (seen === undefined || readMs(account) > readMs(seen)) byKey.set(account.key, account);
  }
  return {
    version: 1,
    writtenAt: DateTime.formatIso(DateTime.makeUnsafe(nowMs)),
    accounts: [...byKey.values()],
  };
}

const usageStamps = (providers: ReadonlyArray<ServerProvider>) =>
  providers
    .map((provider) => `${provider.instanceId}\n${provider.usageLimits?.checkedAt ?? ""}`)
    .toSorted()
    .join("\n");

/**
 * Rewrites the file at the first snapshot and at each one with a new usage read; a provider change
 * that read no usage writes nothing. A failed write only logs: the next read writes it again.
 */
export const writeOnUsageReads = Effect.fn("fork.usagePaceFile.writeOnUsageReads")(function* <E>(
  snapshots: Stream.Stream<ReadonlyArray<ServerProvider>, E>,
) {
  const config = yield* ServerConfig;
  const path = yield* Path.Path;
  const pacer = yield* UsagePacer;
  const filePath = path.join(config.stateDir, USAGE_PACE_FILE);
  let written: string | undefined;
  const write = Effect.fn("fork.usagePaceFile.write")(
    function* (providers: ReadonlyArray<ServerProvider>) {
      const paces = yield* pacer.paceAll;
      const nowMs = yield* Clock.currentTimeMillis;
      const json = yield* encodeFile(paceFileContents(providers, paces, nowMs));
      yield* writeFileStringAtomically({ filePath, contents: `${json}\n` });
    },
    Effect.catchCause((cause) =>
      Effect.logWarning("usage pace file: write failed", { filePath, cause }),
    ),
  );
  yield* Stream.runForEach(snapshots, (providers) => {
    const stamps = usageStamps(providers);
    if (stamps === written) return Effect.void;
    written = stamps;
    return write(providers);
  });
});

/** In server.ts's runtime services, beside the usage pacer (fork/forkLayers.ts). */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const registry = yield* ProviderRegistry;
    yield* forkParked(
      Effect.gen(function* () {
        // Subscribed before the first read, so no snapshot published in between is missed.
        const changes = yield* registry.subscribeChanges;
        const first = yield* registry.getProviders;
        yield* writeOnUsageReads(Stream.concat(Stream.make(first), changes));
      }),
    );
  }),
);
