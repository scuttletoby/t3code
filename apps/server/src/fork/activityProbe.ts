/**
 * Fork: read-only "is T3 busy?" endpoint for local programs (loopback or this machine's own
 * interface addresses, no proxy or browser headers). Remote callers get a plain 404 on or off.
 */
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import type * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import type * as Scope from "effect/Scope";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import packageJson from "../../package.json" with { type: "json" };
import {
  type AutoUpdateActivity,
  type BusyThread,
  activityReason,
  makeActivityBreakdown,
} from "../cloud/autoUpdate.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as TerminalManager from "../terminal/Manager.ts";

export const ACTIVITY_PROBE_PATH = "/api/fork/activity";
/** Bumped when a field changes meaning; a reader that does not know the version says "unknown". */
export const ACTIVITY_PROBE_VERSION = 1;

/**
 * There is no "starting": upstream holds every HTTP request until the server accepts commands
 * (server.ts, `layerCommandReadiness`), so a server that is starting does not answer at all.
 */
export type ActivityProbeServerState = "running" | "stopping";

/**
 * The counts and the threads that hold them (fields added, none changed), so a reader can leave out
 * always-on threads; terminal commands are not split by thread. Tasks on other machines are only in
 * `remoteDelegates` (issue 2627); an older build counts them in `backgroundTasks`, so it stays busy.
 */
export interface ActivityProbeActivity extends AutoUpdateActivity {
  /** The per-thread fields after the counts are missing from builds older than each. */
  readonly busyThreads?: ReadonlyArray<
    Omit<BusyThread, OptionalBusyThreadField> & Partial<Pick<BusyThread, OptionalBusyThreadField>>
  >;
  readonly remoteDelegates?: number;
}

type OptionalBusyThreadField =
  | "openBackgroundTasks"
  | "title"
  | "remoteDelegates"
  | "backgroundWork";

export interface ActivityProbeAnswer {
  readonly probeVersion: typeof ACTIVITY_PROBE_VERSION;
  /** True only while running with nothing working. */
  readonly quiet: boolean;
  /** Why it is not quiet, or null when it is. */
  readonly reason: string | null;
  readonly state: ActivityProbeServerState;
  /** This server's process: a reader checks it against the home's `server-runtime.json`. */
  readonly pid: number;
  readonly serverVersion: string;
  /** The counts, or null when they were not read (stopping, or thread state unreadable). */
  readonly activity: ActivityProbeActivity | null;
}

export function activityProbeAnswer(input: {
  readonly pid: number;
  readonly serverVersion: string;
  readonly state: ActivityProbeServerState;
  readonly activity: ActivityProbeActivity | null;
}): ActivityProbeAnswer {
  const activity = input.state === "running" ? input.activity : null;
  const reason =
    input.state === "stopping"
      ? "T3 is stopping"
      : activity === null
        ? "thread state could not be read"
        : activityReason(activity);
  return {
    probeVersion: ACTIVITY_PROBE_VERSION,
    quiet: reason === null,
    reason,
    state: input.state,
    pid: input.pid,
    serverVersion: input.serverVersion,
    activity,
  };
}

const parseIpv4Octets = (raw: string): readonly [number, number, number, number] | null => {
  const parts = raw.split(".");
  if (parts.length !== 4) return null;
  const nums: Array<number> = [];
  for (const part of parts) {
    if (!/^(0|[1-9]\d{0,2})$/.test(part)) return null;
    const value = Number(part);
    if (value > 255) return null;
    nums.push(value);
  }
  return [nums[0]!, nums[1]!, nums[2]!, nums[3]!];
};

/**
 * Canonical IP string: strips `[...]`, `%zone`, and IPv4-mapped `::ffff:` prefix; expands IPv6
 * to 8 lowercase hex groups. Null for anything that is not an IP literal.
 */
export function canonicalIp(raw: string): string | null {
  const trimmed = raw.trim().toLowerCase();
  const unbracketed =
    trimmed.startsWith("[") && trimmed.endsWith("]") ? trimmed.slice(1, -1) : trimmed;
  const bare = unbracketed.split("%", 1)[0] ?? "";
  if (bare.length === 0) return null;

  if (bare.startsWith("::ffff:")) {
    const suffix = bare.slice("::ffff:".length);
    const dotted = parseIpv4Octets(suffix);
    if (dotted) return dotted.join(".");
    const hextets = suffix.split(":");
    if (hextets.length === 2 && hextets.every((part) => /^[\da-f]{1,4}$/.test(part))) {
      const high = Number.parseInt(hextets[0]!, 16);
      const low = Number.parseInt(hextets[1]!, 16);
      return `${high >>> 8}.${high & 0xff}.${low >>> 8}.${low & 0xff}`;
    }
  }

  const ipv4 = parseIpv4Octets(bare);
  if (ipv4) return ipv4.join(".");

  if (!bare.includes(":")) return null;
  const halves = bare.split("::");
  if (halves.length > 2) return null;
  const head = halves[0] ? halves[0].split(":") : [];
  const tail = halves[1] ? halves[1].split(":") : [];
  if ([...head, ...tail].some((part) => !/^[\da-f]{1,4}$/.test(part))) return null;
  const missing = 8 - head.length - tail.length;
  if ((halves.length === 1 && missing !== 0) || (halves.length === 2 && missing < 1)) return null;
  const groups = [
    ...head.map((part) => Number.parseInt(part, 16)),
    ...Array.from({ length: missing }, () => 0),
    ...tail.map((part) => Number.parseInt(part, 16)),
  ];
  if (
    groups[0] === 0 &&
    groups[1] === 0 &&
    groups[2] === 0 &&
    groups[3] === 0 &&
    groups[4] === 0 &&
    groups[5] === 0xffff
  ) {
    return `${groups[6]! >>> 8}.${groups[6]! & 0xff}.${groups[7]! >>> 8}.${groups[7]! & 0xff}`;
  }
  return groups.map((group) => group.toString(16)).join(":");
}

const UNSPECIFIED_IPS = new Set(["0.0.0.0", "0:0:0:0:0:0:0:0"]);

export const isLoopbackIp = (canonical: string): boolean =>
  canonical === "0:0:0:0:0:0:0:1" || canonical.startsWith("127.");

export const collectOwnIps = (addresses: Iterable<string>): ReadonlySet<string> => {
  const own = new Set<string>();
  for (const address of addresses) {
    const ip = canonicalIp(address);
    if (ip !== null && !UNSPECIFIED_IPS.has(ip)) own.add(ip);
  }
  return own;
};

const readInterfaceAddresses = (
  networkInterfaces: () => Readonly<
    Record<string, ReadonlyArray<{ readonly address: string }> | undefined>
  >,
): ReadonlyArray<string> => {
  try {
    return Object.values(networkInterfaces())
      .flat()
      .flatMap((entry) => (entry ? [entry.address] : []));
  } catch {
    return [];
  }
};

const isLocalAddress = (address: string, ownIps: ReadonlySet<string>): boolean => {
  const ip = canonicalIp(address);
  if (ip === null || UNSPECIFIED_IPS.has(ip)) return false;
  return isLoopbackIp(ip) || ownIps.has(ip);
};

/**
 * A Host header naming loopback or one of this machine's own IP addresses (any port); a missing
 * one is a non-browser client.
 */
const isLocalHost = (host: string | undefined, ownIps: ReadonlySet<string>): boolean => {
  if (host === undefined) return true;
  let name: string;
  if (host.startsWith("[")) {
    const close = host.indexOf("]");
    if (close === -1) return false;
    const rest = host.slice(close + 1);
    if (rest !== "" && !/^:\d+$/.test(rest)) return false;
    name = host.slice(1, close);
  } else {
    name = host.replace(/:\d+$/, "");
  }
  return name.toLowerCase() === "localhost" || isLocalAddress(name, ownIps);
};

/**
 * Headers a local proxy adds for a caller it forwards: Tailscale Serve, cloudflared and SSH or
 * reverse proxies connect locally on behalf of other machines.
 */
const PROXY_HEADERS = [
  "x-forwarded-for",
  "x-forwarded-host",
  "x-forwarded-proto",
  "x-forwarded-port",
  "forwarded",
  "x-real-ip",
  "true-client-ip",
  "cf-connecting-ip",
  "tailscale-user-login",
  "via",
] as const;

/**
 * A browser page's request: an Origin, or fetch metadata. Browsers send `sec-fetch-site` and
 * `sec-fetch-dest` on every request, including no-cors ones such as `<img src>` that carry no
 * Origin. Node's own `fetch` (undici, which the reader uses) sends `sec-fetch-mode: cors` and
 * neither of the others, so that one value alone is a program.
 */
const isBrowserRequest = (headers: Readonly<Record<string, string | undefined>>): boolean =>
  headers.origin !== undefined ||
  headers["sec-fetch-site"] !== undefined ||
  headers["sec-fetch-dest"] !== undefined ||
  (headers["sec-fetch-mode"] !== undefined && headers["sec-fetch-mode"] !== "cors");

/**
 * Only a local program: peer is loopback or one of this machine's own interface addresses, with
 * no proxy or browser headers and a local Host. Raw TCP forwards look local; anyone who can open
 * one can already reach this machine's local addresses.
 */
export function isLocalProbeRequest(
  peerAddress: Option.Option<string>,
  headers: Readonly<Record<string, string | undefined>>,
  ownAddresses: Iterable<string> = [],
): boolean {
  if (peerAddress._tag === "None") return false;
  const ownIps = collectOwnIps(ownAddresses);
  if (!isLocalAddress(peerAddress.value, ownIps)) return false;
  if (PROXY_HEADERS.some((header) => headers[header] !== undefined)) return false;
  if (isBrowserRequest(headers)) return false;
  return isLocalHost(headers.host, ownIps);
}

/** What any caller that is not local gets, on or off: upstream's plain "no such route". */
const notFound = () => HttpServerResponse.text("Not Found", { status: 404 });

/** "running" while the routes are up, "stopping" once their scope closes (the server shuts down). */
export const trackServerState: Effect.Effect<
  Effect.Effect<ActivityProbeServerState>,
  never,
  Scope.Scope
> = Effect.gen(function* () {
  const state = yield* Ref.make<ActivityProbeServerState>("running");
  yield* Effect.addFinalizer(() => Ref.set(state, "stopping"));
  return Ref.get(state);
});

const json = (body: unknown, status: number) =>
  HttpServerResponse.jsonUnsafe(body, { status, headers: { "cache-control": "no-store" } });

/**
 * The route's work, with the setting, state and counter passed in. Reads nothing it refuses.
 * The caller is checked first, so a remote caller cannot learn that this is the fork or how the
 * setting is set: it always gets the plain 404.
 */
export const handleActivityProbe = Effect.fn("fork.activityProbe.handle")(function* <E>(deps: {
  readonly pid: number;
  readonly serverVersion: string;
  readonly enabled: Effect.Effect<boolean>;
  readonly state: Effect.Effect<ActivityProbeServerState>;
  readonly activity: Effect.Effect<ActivityProbeActivity, E>;
  readonly ownAddresses?: Effect.Effect<Iterable<string>>;
}) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const ownAddresses = deps.ownAddresses ? yield* deps.ownAddresses : [];
  if (!isLocalProbeRequest(request.peerAddress, request.headers, ownAddresses)) return notFound();
  if (!(yield* deps.enabled)) {
    return json({ error: "activity probe is off (server.activityProbe)" }, 404);
  }
  const state = yield* deps.state;
  const activity =
    state === "running"
      ? yield* deps.activity.pipe(
          Effect.catch((error) =>
            Effect.logWarning("activity probe could not read thread state", { error }).pipe(
              Effect.as(null),
            ),
          ),
        )
      : null;
  return json(
    activityProbeAnswer({ pid: deps.pid, serverVersion: deps.serverVersion, state, activity }),
    200,
  );
});

/**
 * `GET /api/fork/activity`; the setting is read on each request, so switching it needs no restart.
 * Takes the projection store from outside; `layer` below gives it the server's.
 */
export const layerRoute = Layer.unwrap(
  Effect.gen(function* () {
    const settings = yield* ServerSettings.ServerSettingsService;
    const projections = yield* ProjectionStore.ProjectionStoreV2;
    const terminals = yield* TerminalManager.TerminalManager;
    const networkInterfaces = yield* HostProcess.NetworkInterfaces;
    const state = yield* trackServerState;
    const activity = yield* makeActivityBreakdown({ projections, terminals });
    const enabled = settings.getSettings.pipe(
      Effect.map((current) => current.activityProbe),
      Effect.orElseSucceed(() => false),
    );
    const ownAddresses = Effect.sync(() => readInterfaceAddresses(networkInterfaces));
    return HttpRouter.add(
      "GET",
      ACTIVITY_PROBE_PATH,
      handleActivityProbe({
        pid: process.pid,
        serverVersion: packageJson.version,
        enabled,
        state,
        activity,
        ownAddresses,
      }),
    );
  }),
);

export const layer = layerRoute.pipe(Layer.provide(ProjectionStore.layer));
