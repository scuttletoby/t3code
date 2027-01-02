/**
 * Fork: the T3 of Free time at work. It answers Work on its own computer (`POST
 * /api/fork/free-time`), and each side's statement of which one it is goes to signed-in devices with
 * the server's configuration. Without a protected project the route is not there and nothing is said.
 */
import {
  type ProtectedSide,
  type ServerConfig,
  type ServerConfigStreamEvent,
} from "@t3tools/contracts";
import { hostKeyThumbprint, hostRequestCode } from "@t3tools/shared/hostRequest";
import * as RelayClient from "@t3tools/shared/relayClient";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import packageJson from "../../package.json" with { type: "json" };
import { EnvironmentSigningKey } from "../cloud/environmentKeys.ts";
import * as HostEnrollment from "../cloud/HostEnrollment.ts";
import { hasCloudPublicConfig, relayUrlConfig } from "../cloud/publicConfig.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as ServerSettings from "../serverSettings.ts";
import { isLocalProbeRequest } from "./activityProbe.ts";
import { keep, stopLeftOver } from "./freeTimeKeeper.ts";
import type { FreeTimeDesk } from "./freeTimePass.ts";
import { type Answer, Ask, FREE_TIME_PATH, readOrder, signWho } from "./freeTimeTalk.ts";
import { recordIn } from "./protectedAccount.ts";

type RecordCarrier = Parameters<typeof recordIn>[0];

const decodeAsk = Schema.decodeUnknownOption(Schema.fromJsonString(Ask));
const refused = (why: string): Answer => ({ refused: why });

/**
 * What `t3 connect --for` does, without the command: this account has no sign-in of the person and
 * never gets one. The server's own poller links after the person approved it on their device.
 */
const connect = Effect.fn("FreeTimeSide.connect")(function* (address: string) {
  if (!hasCloudPublicConfig) return refused("T3 Connect is unavailable in this build.");
  if (yield* HostEnrollment.isLinkedLocally) {
    return { done: "connect", request: { status: "linked" } } satisfies Answer;
  }
  const relay = yield* RelayClient.RelayClient;
  if ((yield* relay.resolve).status !== "available") yield* relay.install;
  const record = yield* HostEnrollment.createHostRequest({
    relayUrl: yield* relayUrlConfig,
    address: address.trim(),
    reported: yield* HostEnrollment.hostReported(packageJson.version),
  });
  return {
    done: "connect",
    request: {
      status: record.status,
      code: hostRequestCode(record),
      for: record.maskedAddress,
      expiresAt: record.expiresAt,
    },
  } satisfies Answer;
});

/** The answer to one question on the route. Only a signed order changes anything here. */
export const answerAsk = Effect.fn("FreeTimeSide.answer")(
  function* (desk: FreeTimeDesk, ask: typeof Ask.Type) {
    if (ask.ask === "who") {
      const { getEnvironmentId } = yield* ServerEnvironment.ServerEnvironmentIdentity;
      const who = yield* signWho(yield* EnvironmentSigningKey, {
        nonce: ask.nonce,
        environmentId: yield* getEnvironmentId,
        question: yield* desk.question,
      });
      return { who } satisfies Answer;
    }
    const order = yield* readOrder(desk, ask.order);
    if (order === undefined) return refused("This order is not from Work, or too old.");
    if (order.do === "connect") return yield* connect(order.address);
    return (yield* desk.pass(order.question))
      ? ({ done: "pass" } satisfies Answer)
      : refused("This pass is too old.");
  },
  Effect.catch((error) =>
    Effect.logWarning("Free time could not do what Work asked.", { error }).pipe(
      Effect.as(refused(error.message)),
    ),
  ),
);

const notFound = HttpServerResponse.text("Not Found", { status: 404 });

const handle = Effect.fn("FreeTimeSide.handle")(function* (desk: FreeTimeDesk) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  if (!isLocalProbeRequest(request.peerAddress, request.headers)) return notFound;
  const ask = Option.flatMap(yield* request.text.pipe(Effect.option), decodeAsk);
  if (Option.isNone(ask)) return HttpServerResponse.text("bad ask", { status: 400 });
  return HttpServerResponse.jsonUnsafe(yield* answerAsk(desk, ask.value), {
    headers: { "cache-control": "no-store" },
  });
});

/** In the server's routes (fork/forkLayers.ts): Free time's answers, and Work's keeper. */
export const layer = HttpRouter.use((router) =>
  Effect.gen(function* () {
    const record = recordIn(yield* ServerSettings.ServerSettingsService);
    if (record.kind === "recorded" && record.freeTime !== undefined) {
      yield* keep(record.freeTime).pipe(Effect.forkScoped);
    }
    if (record.kind === "unreadable" && record.freeTime !== undefined) {
      yield* stopLeftOver(record.freeTime).pipe(Effect.forkScoped);
    }
    if (record.kind !== "free-time") return;
    const key = hostKeyThumbprint((yield* EnvironmentSigningKey).publicKey);
    if (key !== null) {
      yield* SubscriptionRef.set(record.side, {
        side: "free-time",
        key,
        work: record.desk.work.thumbprint,
      });
    }
    yield* router.add("POST", FREE_TIME_PATH, handle(record.desk));
  }),
);

const sideRef = (settings: RecordCarrier) => {
  const record = recordIn(settings);
  return record.kind === "free-time"
    ? record.side
    : record.kind === "recorded"
      ? record.freeTime?.side
      : undefined;
};

/** What the configuration of a signed-in device says about this machine. */
export const inConfig = (
  settings: RecordCarrier,
): Effect.Effect<{ readonly protectedSide?: ProtectedSide }> => {
  const ref = sideRef(settings);
  return ref === undefined
    ? Effect.succeed({})
    : Effect.map(SubscriptionRef.get(ref), (protectedSide) =>
        protectedSide === undefined ? {} : { protectedSide },
      );
};

/** What one device asked of its configuration, as `loadServerConfig` in ws.ts takes it. */
interface Asked {
  readonly usageLimitsCommand: boolean;
  readonly workspaceSnapshotsOnDemand: boolean;
  readonly deferOpenDiscovery: boolean;
  readonly omitKeybindings: boolean;
  readonly catalogsPerCwd: ReadonlySet<string>;
  readonly catalogDigests: boolean;
}

interface DeviceInput {
  readonly usageLimitsCommand?: boolean | undefined;
  readonly workspaceSnapshotsOnDemand?: boolean | undefined;
  readonly omitKeybindings?: boolean | undefined;
  readonly providerCatalogDigests?: boolean | undefined;
}

/** A device that is connected already learns of a new Free time before that one can appear in its list. */
export const configChanges =
  <E, R>(settings: RecordCarrier, load: (asked: Asked) => Effect.Effect<ServerConfig, E, R>) =>
  (
    input: DeviceInput,
    catalogsPerCwd: Effect.Effect<ReadonlySet<string>>,
  ): Stream.Stream<ServerConfigStreamEvent, E, R> => {
    const ref = sideRef(settings);
    if (ref === undefined) return Stream.empty;
    const loaded = Effect.flatMap(catalogsPerCwd, (catalogs) =>
      load({
        usageLimitsCommand: input.usageLimitsCommand === true,
        workspaceSnapshotsOnDemand: input.workspaceSnapshotsOnDemand === true,
        deferOpenDiscovery: false,
        omitKeybindings: input.omitKeybindings === true,
        catalogsPerCwd: catalogs,
        catalogDigests: input.providerCatalogDigests === true,
      }),
    );
    return SubscriptionRef.changes(ref).pipe(
      Stream.drop(1),
      Stream.mapEffect(() => loaded),
      Stream.map((config) => ({ version: 1, type: "snapshot", config })),
    );
  };
