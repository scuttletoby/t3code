/**
 * Fork (issue 2269): the `owner_device` tool. Which connected T3 app the person uses now, from
 * upstream's activity reports (BackgroundPolicy) and session labels (SessionStore). Read per call.
 */
import type { AuthClientSession } from "@t3tools/contracts/auth";
import type { ClientActivityLease, ClientKind } from "@t3tools/contracts/background";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import * as SessionStore from "../../auth/SessionStore.ts";
import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";

/** At most this many apps are listed; an owner rarely has more open at once. */
const MAX_DEVICES = 8;

const DeviceState = Schema.Literals(["in use", "open", "in background"]);
type DeviceState = typeof DeviceState.Type;

export const OwnerDevice = Schema.Struct({
  name: Schema.String,
  app: Schema.Literals(["desktop app", "browser", "phone app", "unknown"]),
  os: Schema.NullOr(Schema.String),
  state: DeviceState,
  lastReportAt: Schema.String,
});
export type OwnerDevice = typeof OwnerDevice.Type;

export const OwnerDeviceToolResult = Schema.Struct({
  inUse: Schema.NullOr(OwnerDevice),
  devices: Schema.Array(OwnerDevice),
  next: Schema.String,
});
export type OwnerDeviceToolResult = typeof OwnerDeviceToolResult.Type;

const APP: Record<ClientKind, OwnerDevice["app"]> = {
  "desktop-renderer": "desktop app",
  web: "browser",
  mobile: "phone app",
  unknown: "unknown",
};

const RANK: Record<DeviceState, number> = { "in use": 0, open: 1, "in background": 2 };

/** Recent input in a visible window (the app reports it for two minutes) is "in use". */
const stateOf = (lease: ClientActivityLease): DeviceState =>
  lease.visible && lease.recentlyInteracted ? "in use" : lease.visible ? "open" : "in background";

/** Better first: the state, then a focused window, then the newer report. */
const compare = (a: ClientActivityLease, b: ClientActivityLease): number =>
  RANK[stateOf(a)] - RANK[stateOf(b)] ||
  Number(b.focused) - Number(a.focused) ||
  DateTime.toEpochMillis(b.updatedAt) - DateTime.toEpochMillis(a.updatedAt);

const nameOf = (session: AuthClientSession | undefined, lease: ClientActivityLease): string =>
  session?.client.label ??
  ([session?.client.os, session?.client.browser].filter(Boolean).join(" ") ||
    `unnamed ${APP[lease.clientKind]}`);

/**
 * One row per signed-in app with a live report, best first; an app with several windows counts
 * once, by its best window. An expired report (the app closed, slept or lost its connection) is
 * left out.
 */
export function ownerDevices(
  leases: ReadonlyArray<ClientActivityLease>,
  sessions: ReadonlyArray<AuthClientSession>,
  now: DateTime.Utc,
): OwnerDeviceToolResult {
  const live = leases
    .filter((lease) => DateTime.isGreaterThan(lease.expiresAt, now))
    .toSorted(compare);
  const seen = new Set<string>();
  const devices: Array<OwnerDevice> = [];
  for (const lease of live) {
    if (seen.has(lease.sessionId)) continue;
    seen.add(lease.sessionId);
    const session = sessions.find((candidate) => candidate.sessionId === lease.sessionId);
    devices.push({
      name: nameOf(session, lease),
      app: APP[lease.clientKind],
      os: session?.client.os ?? null,
      state: stateOf(lease),
      lastReportAt: DateTime.formatIso(lease.updatedAt),
    });
    if (devices.length === MAX_DEVICES) break;
  }
  const inUse = devices[0]?.state === "in use" ? devices[0] : null;
  return {
    inUse,
    devices,
    next:
      inUse !== null
        ? `The person is using ${inUse.name} now. A step only a person at another machine can take waits until they go there: say which machine in the step.`
        : devices.length > 0
          ? "No app shows recent input: the person may be away. Owner asks reach every connected app."
          : "No T3 app is connected to this server now. Owner asks wait in the orchestrator thread.",
  };
}

export const ownerDeviceCall = Effect.fn("fork.ownerDeviceCall")(function* () {
  const policy = yield* BackgroundPolicy.BackgroundPolicy;
  const sessionStore = yield* SessionStore.SessionStore;
  const snapshot = yield* policy.snapshot;
  // Labels only name the apps; without them the rows still say which app is in use.
  const sessions = yield* sessionStore
    .listActive()
    .pipe(
      Effect.catch((error) =>
        Effect.logWarning("owner_device: the sign-in sessions could not be read", error).pipe(
          Effect.as([] as ReadonlyArray<AuthClientSession>),
        ),
      ),
    );
  return ownerDevices(snapshot.leases, sessions, yield* DateTime.now);
});
