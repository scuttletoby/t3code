/**
 * Fork (issue 884 S3): drain this machine before it goes away. The drain closes the work gate
 * (workAdmission.ts) with no time limit and keeps it in its own file, so a restart boots drained;
 * this machine's facts say it is not available and new agent starts are refused, so placement
 * sends work elsewhere. `status` says which threads a stop now would still cut.
 */
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { type MachineDrain, WorkAdmission, type WorkAdmissionGate } from "../workAdmission.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";
import {
  handleLocalWithToken,
  json,
  type NotPausedThread,
  readThreadsAtStop,
} from "./updateBarrier.ts";

export const MACHINE_DRAIN_PATH = "/api/fork/machine-drain";
export const MACHINE_DRAIN_START_PATH = `${MACHINE_DRAIN_PATH}/start`;
export const MACHINE_DRAIN_END_PATH = `${MACHINE_DRAIN_PATH}/end`;
/** `<stateDir>/secrets/machine-drain-token.bin`; the caller sends its bytes base64url-encoded. */
export const MACHINE_DRAIN_TOKEN_SECRET = "machine-drain-token";

/** Why a drained machine is not available, first in its placement facts' reason. */
export const drainingReason = (drain: MachineDrain) =>
  `This machine is draining (since ${drain.since}, ${drain.trigger === "sleep" ? "its sleep" : drain.by}): it takes no new work until it is undrained.`;

/**
 * A new agent start on a drained machine: `slots_full`, the code a start refused before anything
 * started has, so `delegate_task` here and a sender on another machine try the next machine.
 */
export const refuseWhileDrained = Effect.gen(function* () {
  const drain = yield* (yield* WorkAdmission).drain;
  if (drain === undefined) return;
  return yield* new OrchestratorMcpFailure({
    code: "slots_full",
    message: `No agent was started: the machine asked to start it is draining (since ${drain.since}) and starts no new agent until it is undrained.`,
  });
});

export interface MachineDrainStatus {
  readonly draining: boolean;
  readonly drain: MachineDrain | null;
  /** Draining, nothing still starting through the gate, and every thread at a safe point. */
  readonly drained: boolean;
  readonly startingWork: number;
  readonly notPaused: ReadonlyArray<NotPausedThread>;
}

export type DrainAnswer =
  | { readonly state: "draining"; readonly alreadyDraining: boolean; readonly drain: MachineDrain }
  | { readonly state: "refused"; readonly reason: string };

export type UndrainAnswer =
  | { readonly state: "undrained"; readonly drain: MachineDrain }
  /** `drain`: the one still on, which this call does not end (an owner's, asked by a wake). */
  | { readonly state: "none"; readonly drain: MachineDrain | null }
  | { readonly state: "refused"; readonly reason: string };

export class MachineDrainService extends Context.Service<
  MachineDrainService,
  {
    readonly drain: (input: {
      readonly by: string;
      readonly trigger: MachineDrain["trigger"];
    }) => Effect.Effect<DrainAnswer>;
    /** `onlyTrigger: "sleep"`: a wake, which ends only a drain its sleep started. */
    readonly undrain: (input: {
      readonly onlyTrigger?: MachineDrain["trigger"] | undefined;
    }) => Effect.Effect<UndrainAnswer>;
    /** Fails when thread state cannot be read: a reader must never take that for drained. */
    readonly status: Effect.Effect<MachineDrainStatus, ProjectionStore.ProjectionStoreV2Error>;
  }
>()("t3/fork/machineDrain/MachineDrainService") {}

export const makeMachineDrain = (deps: {
  readonly gate: WorkAdmissionGate;
  readonly projections: Pick<
    ProjectionStore.ProjectionStoreV2["Service"],
    "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
  >;
}) => {
  const { gate, projections } = deps;
  const drain = Effect.fn("fork.machineDrain.drain")(function* (input: {
    readonly by: string;
    readonly trigger: MachineDrain["trigger"];
  }) {
    // A gate that some consumer does not use would let that work start on a machine going away.
    const missing = gate.enforced ? yield* gate.missingConsumers : ["shared gate"];
    if (missing.length > 0) {
      return {
        state: "refused",
        reason: `new work cannot be held: ${missing.join(", ")} not using the work gate`,
      } satisfies DrainAnswer;
    }
    return yield* gate.startDrain(input).pipe(
      Effect.tap(({ started, drain, inFlight }) =>
        started
          ? Effect.logInfo("Machine drained: no new work starts here until it is undrained.", {
              ...drain,
              startingWork: inFlight,
            })
          : Effect.void,
      ),
      Effect.map(({ started, drain }): DrainAnswer => ({
        state: "draining",
        alreadyDraining: !started,
        drain,
      })),
      Effect.catchTags({
        UpdateHoldMarkerError: (error) =>
          Effect.succeed<DrainAnswer>({ state: "refused", reason: error.reason }),
      }),
    );
  });
  const undrain = Effect.fn("fork.machineDrain.undrain")(function* (input: {
    readonly onlyTrigger?: MachineDrain["trigger"] | undefined;
  }) {
    return yield* gate.endDrain(input).pipe(
      Effect.tap((ended) =>
        ended.ended
          ? Effect.logInfo("Machine undrained: held work and continuations start.", ended.drain)
          : Effect.void,
      ),
      Effect.map((ended): UndrainAnswer =>
        ended.ended
          ? { state: "undrained", drain: ended.drain }
          : { state: "none", drain: ended.drain ?? null },
      ),
      Effect.catchTags({
        UpdateHoldMarkerError: (error) =>
          Effect.succeed<UndrainAnswer>({ state: "refused", reason: error.reason }),
      }),
    );
  });
  const status = Effect.gen(function* () {
    const current = yield* gate.drain;
    const startingWork = yield* gate.inFlight;
    // A drain holds no tool call (only the update barrier does), so a turn between model outputs
    // reads as drained on every provider, as before the barrier's safe points.
    const startsHeld = current !== undefined && startingWork === 0;
    const notPaused = (yield* readThreadsAtStop(projections, () => true, true, startsHeld)).flatMap(
      (thread) => thread.notPaused,
    );
    return {
      draining: current !== undefined,
      drain: current ?? null,
      drained: current !== undefined && startingWork === 0 && notPaused.length === 0,
      startingWork,
      notPaused,
    } satisfies MachineDrainStatus;
  }).pipe(Effect.withSpan("fork.machineDrain.status"));
  return MachineDrainService.of({ drain, undrain, status });
};

export const layer = Layer.effect(
  MachineDrainService,
  Effect.gen(function* () {
    return makeMachineDrain({
      gate: yield* WorkAdmission,
      projections: yield* ProjectionStore.ProjectionStoreV2,
    });
  }),
);

/** The `by` of a drain the app's Drain button started (fork.ownerAct). */
const APP_DRAIN_BY = "the owner, from the app";

const Trigger = Schema.Literals(["owner", "sleep"]);
const StartBody = Schema.Struct({
  by: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(200)),
  trigger: Schema.optional(Trigger),
});
const EndBody = Schema.Struct({ onlyTrigger: Schema.optional(Trigger) });
const decodeStartBody = Schema.decodeUnknownOption(Schema.fromJsonString(StartBody));
const decodeEndBody = Schema.decodeUnknownOption(Schema.fromJsonString(EndBody));

/** GET status, POST start `{by, trigger?}`, POST end `{onlyTrigger?}`. */
export const layerRoute = Layer.unwrap(
  Effect.gen(function* () {
    const machineDrain = yield* MachineDrainService;
    const secrets = yield* ServerSecretStore.ServerSecretStore;
    // Made at start so a caller finds it; read again per request, so a failure refuses only that.
    const readToken = secrets
      .getOrCreateRandom(MACHINE_DRAIN_TOKEN_SECRET, 32)
      .pipe(Effect.map(Base64Url.encode));
    yield* readToken.pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("the machine drain token could not be made", { cause }),
      ),
    );
    // The app's Drain button (fork.ownerAct): an owner's drain, whose undrain ends any drain.
    yield* OwnerViews.register({
      machineDrain: machineDrain.status.pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("machine drain could not read thread state", { cause }).pipe(
            Effect.as("failed" as const),
          ),
        ),
      ),
      drain: machineDrain.drain({ by: APP_DRAIN_BY, trigger: "owner" }),
      undrain: machineDrain.undrain({}),
    });
    const handle = <R>(answer: Effect.Effect<HttpServerResponse.HttpServerResponse, never, R>) =>
      handleLocalWithToken("machine drain", readToken, answer);
    const status = machineDrain.status.pipe(
      Effect.map((current) => json(current, 200)),
      Effect.catchCause((cause) =>
        Effect.logWarning("machine drain could not read thread state", { cause }).pipe(
          Effect.as(json({ error: "thread state could not be read" }, 503)),
        ),
      ),
    );
    // No body (an end with nothing to narrow) reads as `{}`; an unreadable one fails to decode.
    const bodyOf = HttpServerRequest.HttpServerRequest.pipe(
      Effect.flatMap((request) => request.text),
      Effect.map((text) => (text.trim() === "" ? "{}" : text)),
      Effect.orElseSucceed(() => ""),
    );
    const start = Effect.gen(function* () {
      const body = decodeStartBody(yield* bodyOf);
      if (body._tag === "None") {
        return json({ error: 'body must be {by, trigger?: "owner" | "sleep"}' }, 400);
      }
      const answer = yield* machineDrain.drain({
        by: body.value.by,
        trigger: body.value.trigger ?? "owner",
      });
      return json(answer, answer.state === "draining" ? 200 : 409);
    });
    const end = Effect.gen(function* () {
      const body = decodeEndBody(yield* bodyOf);
      if (body._tag === "None") {
        return json({ error: 'body must be {onlyTrigger?: "owner" | "sleep"}' }, 400);
      }
      const answer = yield* machineDrain.undrain(body.value);
      return json(answer, answer.state === "refused" ? 409 : 200);
    });
    return Layer.mergeAll(
      HttpRouter.add("GET", MACHINE_DRAIN_PATH, handle(status)),
      HttpRouter.add("POST", MACHINE_DRAIN_START_PATH, handle(start)),
      HttpRouter.add("POST", MACHINE_DRAIN_END_PATH, handle(end)),
    );
  }),
);
