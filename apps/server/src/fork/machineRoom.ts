/**
 * Fork (issue 2855): what the slot filler's `make-room` and `give-back` ask of one machine, here or
 * over its link (`POST /api/fork/machine-room`): hold its new work with the machine drain, name what
 * runs, and stop one delegated child so that it can go on later in its own thread and worktree.
 */
import { type EnvironmentId, ThreadId } from "@t3tools/contracts";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import {
  FetchHttpClient,
  HttpClient,
  HttpClientRequest,
  HttpRouter,
  HttpServerRequest,
  HttpServerResponse,
} from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { WorkAdmission, type WorkAdmissionGate } from "../workAdmission.ts";
import { makeMachineDrain } from "./machineDrain.ts";
import { foldText } from "./remoteTaskPrompts.ts";
import { whyNotPaused } from "./updateBarrier.ts";

const MACHINE_ROOM_PATH = "/api/fork/machine-room";
/** The `by` of its drain: `release` ends only that one, never the owner's or a sleep's. */
export const MACHINE_ROOM_BY = "slot-filler make-room";

export const MachineRoomAsk = Schema.Union([
  Schema.Struct({ action: Schema.Literals(["status", "hold", "release"]) }),
  Schema.Struct({ action: Schema.Literals(["stop", "first-turn"]), threadId: ThreadId }),
]);
export type MachineRoomAsk = typeof MachineRoomAsk.Type;

const RunningThread = Schema.Struct({
  threadId: Schema.String,
  title: Schema.String,
  why: Schema.String,
});

export const MachineRoomAnswer = Schema.Struct({
  /**
   * `held` / `open`: whether new work starts there. `stopped`: the child's turn and process ended.
   * `not_running`: nothing to stop. `kept`: it runs on, `why` says why. `refused`: nothing was done.
   */
  state: Schema.Literals([
    "held",
    "open",
    "stopped",
    "not_running",
    "kept",
    "refused",
    "started",
    "unstarted",
  ]),
  /** `held`: who drained it (`MACHINE_ROOM_BY`, or someone else's drain, which `release` leaves). */
  by: Schema.optional(Schema.String),
  /** Every thread there with a live run. */
  running: Schema.optional(Schema.Array(RunningThread)),
  why: Schema.optional(Schema.String),
  /**
   * `refused` by the asking side: `older` (no such route there), `unlinked`, `link_refused` (it does not let the link
   * in), `unreadable` or `unreachable`. An older T3 answers a failed sign-in as `older` too.
   */
  code: Schema.optional(Schema.String),
});
export type MachineRoomAnswer = typeof MachineRoomAnswer.Type;

const refused = (why: string): MachineRoomAnswer => ({ state: "refused", why });

const LIVE_RUNS: ReadonlySet<string> = new Set(["preparing", "starting", "running", "waiting"]);

type Projections = Pick<
  ProjectionStore.ProjectionStoreV2["Service"],
  "getRecoveryThreadIds" | "getRuntimeRecoveryProjection"
>;
type RecoveryState = Effect.Success<ReturnType<Projections["getRuntimeRecoveryProjection"]>>;

const liveRun = (projection: RecoveryState) =>
  projection.runs.findLast((run) => LIVE_RUNS.has(run.status));

/**
 * Why a stop now would lose work that a later message cannot bring back, or null. The rules a restart
 * continuation has (`restartContinuationRun`): an open question or approval loses its answer, a turn
 * still starting has no session to go on in, and nor has a provider without a thread it can resume.
 */
function whyKept(projection: RecoveryState): string | null {
  const { thread } = projection;
  if (thread.lineage.relationshipToParent !== "subagent" && thread.delegatedFrom == null) {
    return "not a delegated job: nobody would tell it to go on";
  }
  const run = liveRun(projection);
  if (run?.status === "preparing" || run?.status === "starting") return "its turn is only starting";
  if (
    projection.runtimeRequests.some((request) => request.status === "pending") ||
    projection.turnItems.some(
      (item) => item.type === "secret_request" && item.secretStatus === "pending",
    )
  ) {
    return "it waits for an answer, which a stop would lose";
  }
  const session = projection.providerThreads.find((entry) => entry.id === run?.providerThreadId);
  if (session?.nativeThreadRef?.nativeId == null || session.nativeThreadRef.strength !== "strong") {
    return `its provider (${session?.driver ?? "unknown"}) has no session it could resume`;
  }
  return null;
}

/** The machine this server runs on. */
export const makeMachineRoom = (deps: {
  readonly gate: WorkAdmissionGate;
  readonly projections: Projections;
  readonly threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "forceStopThread" | "getThreadRecords"
  >;
}) => {
  const { gate, projections, threads } = deps;
  const machine = makeMachineDrain({ gate, projections });

  const here = Effect.gen(function* () {
    const threadIds = yield* projections.getRecoveryThreadIds("runtime");
    const running = yield* Effect.forEach(
      threadIds,
      (threadId) =>
        projections.getRuntimeRecoveryProjection(threadId).pipe(
          Effect.map((projection) =>
            liveRun(projection) === undefined
              ? []
              : [
                  {
                    threadId: String(threadId),
                    title: projection.thread.title,
                    why:
                      whyNotPaused(projection, new Set(), () => true, true)?.why ?? "turn running",
                  },
                ],
          ),
        ),
      { concurrency: 2 },
    );
    const drain = yield* gate.drain;
    return {
      ...(drain === undefined
        ? { state: "open" as const }
        : { state: "held" as const, by: drain.by }),
      running: running.flat(),
    } satisfies MachineRoomAnswer;
  });

  const stop = Effect.fn("fork.machineRoom.stop")(function* (threadId: ThreadId) {
    const known = yield* projections.getRecoveryThreadIds("runtime");
    if (!known.includes(threadId)) return { state: "not_running" } satisfies MachineRoomAnswer;
    const projection = yield* projections.getRuntimeRecoveryProjection(threadId);
    const run = liveRun(projection);
    if (run === undefined) return { state: "not_running" } satisfies MachineRoomAnswer;
    const why = whyKept(projection);
    if (why !== null) return { state: "kept", why } satisfies MachineRoomAnswer;
    // Not `run.interrupt`: its effect waits at the gate the drain closed, and it leaves the process.
    const { outcome } = yield* threads.forceStopThread({ threadId, runId: run.id });
    return { state: "stopped", why: outcome } satisfies MachineRoomAnswer;
  });

  return Effect.fn("fork.machineRoom.ask")(
    function* (ask: MachineRoomAsk) {
      switch (ask.action) {
        case "first-turn": {
          // The parent's task starts at delegation, before the child opens a provider session.
          const { runs } = yield* threads.getThreadRecords(ask.threadId, ["runs"]);
          if (runs.some((run) => run.startedAt !== null)) return { state: "started" } as const;
          if (runs.length > 0 && runs.every((run) => run.status === "failed")) {
            return { state: "unstarted" } as const;
          }
          return refused("no confirmed first-turn failure");
        }
        case "status":
          return yield* here;
        case "hold": {
          const answer = yield* machine.drain({ by: MACHINE_ROOM_BY, trigger: "owner" });
          return answer.state === "refused" ? refused(answer.reason) : yield* here;
        }
        case "release": {
          const drain = yield* gate.drain;
          if (drain?.by === MACHINE_ROOM_BY) {
            const answer = yield* machine.undrain({});
            if (answer.state === "refused") return refused(answer.reason);
          }
          return yield* here;
        }
        case "stop":
          return yield* stop(ask.threadId);
      }
    },
    (effect, ask) =>
      effect.pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("machine room: an ask failed", { action: ask.action, cause }).pipe(
            Effect.as(refused("that machine could not do it (see its log)")),
          ),
        ),
      ),
  );
};
export type MachineRoom = ReturnType<typeof makeMachineRoom>;

const decodeAsk = Schema.decodeUnknownOption(Schema.fromJsonString(MachineRoomAsk));
const decodeAnswer = Schema.decodeUnknownOption(MachineRoomAnswer);
const notFound = () => HttpServerResponse.text("Not Found", { status: 404 });

/** A link that may start agents here may hold and stop them; a browser or another kind of token gets a 404. */
const handlePeer = Effect.fn("fork.machineRoom.handlePeer")(function* (
  auth: Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateMcpClient">,
  linksOff: boolean,
  room: MachineRoom,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  if (request.headers.origin !== undefined) return notFound();
  const client = yield* auth.authenticateMcpClient(request).pipe(Effect.option);
  // Not a 404: the asker would take that for a T3 without this route, which holds nothing.
  if (Option.isNone(client)) return HttpServerResponse.text("Unauthorized", { status: 401 });
  if (!client.value.peerLink) return notFound();
  if (linksOff || client.value.access !== "full-access") {
    return HttpServerResponse.jsonUnsafe(
      refused("the link to that machine does not have full access"),
    );
  }
  const ask = Option.flatMap(yield* request.text.pipe(Effect.option), decodeAsk);
  if (Option.isNone(ask)) return HttpServerResponse.text("bad ask", { status: 400 });
  return HttpServerResponse.jsonUnsafe(yield* room(ask.value), {
    headers: { "cache-control": "no-store" },
  });
});

/** `POST /api/fork/machine-room` in the server's routes (fork/forkLayers.ts). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    return HttpRouter.add(
      "POST",
      MACHINE_ROOM_PATH,
      handlePeer(
        yield* EnvironmentAuth.EnvironmentAuth,
        settings.managedPolicy?.limits?.linkedEnvironments === false,
        makeMachineRoom({
          gate: yield* WorkAdmission,
          projections: yield* ProjectionStore.ProjectionStoreV2,
          threads: yield* ThreadManagement.ThreadManagementService,
        }),
      ),
    );
  }),
);

/** Past upstream's own wait for a force-stopped process (10 seconds), with a slow link beside it. */
const ASK_TIMEOUT = Duration.seconds(30);
const TEXT_MAX = 200;

const folded = (answer: MachineRoomAnswer): MachineRoomAnswer => ({
  ...answer,
  ...(answer.by === undefined ? {} : { by: foldText(answer.by, TEXT_MAX) }),
  ...(answer.why === undefined ? {} : { why: foldText(answer.why, TEXT_MAX) }),
  ...(answer.running === undefined
    ? {}
    : {
        running: answer.running.map((thread) => ({
          threadId: foldText(thread.threadId, TEXT_MAX),
          title: foldText(thread.title, TEXT_MAX),
          why: foldText(thread.why, TEXT_MAX),
        })),
      }),
});

const refusedBy = (
  code: "older" | "unlinked" | "link_refused" | "unreadable" | "unreachable",
  why: string,
): MachineRoomAnswer => ({
  state: "refused",
  code,
  why,
});

/** Asks a linked machine, with the link's own token and no redirect. */
export const askLinked = (
  links: Pick<PeerLinks.PeerLinks["Service"], "resolve">,
  http: HttpClient.HttpClient,
) =>
  Effect.fn("fork.machineRoom.askLinked")(
    function* (environmentId: EnvironmentId, ask: MachineRoomAsk) {
      const peer = yield* links.resolve(environmentId).pipe(Effect.option);
      if (Option.isNone(peer)) return refusedBy("unlinked", "its link does not answer");
      const response = yield* HttpClient.transform(http, (sent) =>
        Effect.provideService(sent, FetchHttpClient.RequestInit, { redirect: "manual" }),
      ).execute(
        HttpClientRequest.post(`${peer.value.url}${MACHINE_ROOM_PATH}`).pipe(
          HttpClientRequest.bearerToken(peer.value.token),
          HttpClientRequest.bodyJsonUnsafe(ask),
        ),
      );
      if (response.status >= 500) return refusedBy("unreachable", "it could not answer");
      if (response.status === 404 || response.status === 405)
        return refusedBy("older", "its T3 has no machine-room route: update T3 there");
      if (response.status === 401 || response.status === 403)
        return refusedBy("link_refused", "it does not let this link in: link the machines again");
      const answer = Option.flatMap(yield* response.json.pipe(Effect.option), decodeAnswer);
      return response.status !== 200 || Option.isNone(answer)
        ? refusedBy("unreadable", `its answer could not be read (HTTP ${response.status})`)
        : folded(answer.value);
    },
    (effect, _environmentId, ask) =>
      effect.pipe(
        Effect.timeout(ask.action === "first-turn" ? Duration.seconds(3) : ASK_TIMEOUT),
        Effect.orElseSucceed(() => refusedBy("unreachable", "it did not answer in time")),
      ),
  );
