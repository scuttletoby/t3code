/**
 * Fork (issue 1824): `GET /api/fork/guard-approvals` (read scope) and `POST .../decide` (operate
 * scope). Only a person's session reaches these, no MCP tool; an agent of the same user could still
 * write `decisions/` itself: the guard hook is what is trusted, and T3 relays only its own ledger.
 */
import { ThreadStarters } from "../threadStarters.ts";
import { inactiveThread } from "../needsYou/needsYouSteps.ts";
import {
  AuthOrchestrationOperateScope,
  AuthOrchestrationReadScope,
  GUARD_APPROVAL_CONSUME_PATH,
  GUARD_APPROVAL_DECIDE_PATH,
  GUARD_APPROVALS_PATH,
  GuardApprovalConsumeInput,
  GuardApprovalDecideInput,
  ThreadId,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import type * as EnvironmentAuth from "../../auth/EnvironmentAuth.ts";
import { forkParked } from "../../serverActivation.ts";
import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import type { ServerSettingsService } from "../../serverSettings.ts";
import { isLocalProbeRequest } from "../activityProbe.ts";
import {
  cleanGuardRequests,
  consumeGuardOverride,
  decideGuardApproval,
  type GuardApprovalsWorld,
  type GuardThread,
  listGuardApprovals,
  sweepGuardApprovals,
} from "./guardApprovals.ts";
import {
  type GuardApprovalsStore,
  makeGuardApprovalsStore,
  makeOverrideMemoryStore,
  type OverrideMemoryStore,
} from "./guardApprovalsStore.ts";
import * as OwnerViews from "../ownerViews/ownerViewsRpc.ts";
import type { ProjectTitles } from "../projectTitles.ts";

/** An override lives 15 minutes, so its file is gone at most this long after. */
const CLEAN_EVERY = "5 minutes";

const noStore = { headers: { "cache-control": "no-store" } };
const decodeDecideBody = Schema.decodeUnknownOption(GuardApprovalDecideInput);
const decodeConsumeBody = Schema.decodeUnknownOption(GuardApprovalConsumeInput);

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;
type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadShell">;
type Settings = Pick<ServerSettingsService["Service"], "getSettings">;

/** The request's session holds `scope`; else the response to send instead. */
const authorize = Effect.fn("fork.guardApprovals.authorize")(function* (
  auth: Auth,
  scope: typeof AuthOrchestrationReadScope | typeof AuthOrchestrationOperateScope,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const session = yield* auth.authenticateHttpRequest(request).pipe(Effect.option);
  if (Option.isNone(session)) return HttpServerResponse.text("Unauthorized", { status: 401 });
  if (!session.value.scopes.includes(scope)) {
    return HttpServerResponse.text("Forbidden", { status: 403 });
  }
  return null;
});

/** The orchestrator `threadId` is marked to work for (`threadRoles.subOrchestrators`); unread: none. */
const orchestratorOf = (settings: Settings, threadId: string) =>
  settings.getSettings.pipe(
    Effect.map((value) => value.threadRoles.subOrchestrators?.[ThreadId.make(threadId)] ?? null),
    Effect.orElseSucceed(() => null),
  );

/** A thread as the walk reads it; `null` when it is not there or its read failed. */
const shellOf =
  (threads: Threads, settings: Settings) =>
  (threadId: string): Effect.Effect<GuardThread | null> =>
    threads.getThreadShell(ThreadId.make(threadId)).pipe(
      Effect.flatMap((shell) =>
        shell === null
          ? Effect.succeed(null)
          : orchestratorOf(settings, threadId).pipe(
              Effect.map((orchestratorThreadId): GuardThread => ({
                title: shell.deletedAt === null ? shell.title : null,
                projectId: shell.projectId,
                parentThreadId: shell.lineage.parentThreadId ?? null,
                fork: shell.lineage.relationshipToParent === "fork",
                archived: inactiveThread(shell),
                orchestratorThreadId,
              })),
            ),
      ),
      Effect.orElseSucceed(() => null),
      Effect.catchDefect(() => Effect.succeed(null)),
    );

const handleList = Effect.fn("fork.guardApprovals.list.route")(function* (
  auth: Auth,
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
) {
  const refused = yield* authorize(auth, AuthOrchestrationReadScope);
  if (refused !== null) return refused;
  const answer = yield* listGuardApprovals(store, world, yield* Clock.currentTimeMillis);
  return HttpServerResponse.jsonUnsafe(answer, noStore);
});

/** A person's tap, logged when it decided (or found decided) the request. */
const decide = Effect.fn("fork.guardApprovals.decide")(function* (
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  overrides: OverrideMemoryStore,
  input: GuardApprovalDecideInput,
) {
  const answer = yield* decideGuardApproval(
    store,
    world,
    input,
    yield* Clock.currentTimeMillis,
    overrides,
  );
  if (answer.state === "decided" || answer.state === "already") {
    yield* Effect.logInfo("guard approval decided", {
      id: input.id,
      state: answer.state,
      decision: answer.decision,
      wake: answer.wake.type,
    });
  }
  return answer;
});

const handleDecide = Effect.fn("fork.guardApprovals.decide.route")(function* (
  auth: Auth,
  store: GuardApprovalsStore,
  world: GuardApprovalsWorld,
  overrides: OverrideMemoryStore,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeDecideBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  return HttpServerResponse.jsonUnsafe(yield* decide(store, world, overrides, body.value), noStore);
});

/**
 * Loopback-only guard hook check-and-consume (`POST /api/fork/guard-approvals/consume`).
 * Only consumes an existing in-memory UI approval; never creates one. Non-local, proxy or browser
 * callers get plain 404.
 */
const handleConsume = Effect.fn("fork.guardApprovals.consume.route")(function* (
  overrides: OverrideMemoryStore,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  if (!isLocalProbeRequest(request.peerAddress, request.headers)) {
    return HttpServerResponse.text("Not Found", { status: 404 });
  }
  const body = decodeConsumeBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  const now = yield* Clock.currentTimeMillis;
  const answer = consumeGuardOverride(overrides, body.value, now);
  if (answer.approved) {
    yield* Effect.logInfo("guard override used", {
      id: answer.id,
      guard: answer.guard,
      threadId: body.value.threadId,
      title: answer.title,
      approvedAt: answer.approvedAt,
      usedAt: now,
      expiresAt: answer.expiresAt,
    });
  }
  return HttpServerResponse.jsonUnsafe(answer, noStore);
});

/**
 * The routes, given how to wake a thread. `sweep`: at the server's start, the folders are made and
 * pruned and each decision's wake that never went out is sent (off when the server holds work).
 */
export const makeLayer = Effect.fn("fork.guardApprovals.layer")(function* (input: {
  readonly auth: Auth;
  readonly threads: Threads;
  readonly settings: Settings;
  readonly notify: GuardApprovalsWorld["notify"];
  readonly textMax: number;
  readonly projectTitles?: ProjectTitles;
  readonly sweep: boolean;
}) {
  const store = yield* makeGuardApprovalsStore;
  const overrides = makeOverrideMemoryStore();
  const starters = yield* Effect.serviceOption(ThreadStarters);
  const world: GuardApprovalsWorld = {
    startedBy: (id) =>
      Option.isNone(starters)
        ? Effect.undefined
        : starters.value
            .startedBy(ThreadId.make(id))
            .pipe(
              Effect.map((starter) =>
                starter === null
                  ? undefined
                  : starter.environmentId === null
                    ? starter.threadId
                    : null,
              ),
            ),
    shell: shellOf(input.threads, input.settings),
    ...(input.projectTitles === undefined ? {} : { projectTitles: input.projectTitles }),
    notify: input.notify,
    textMax: input.textMax,
  };
  // The folders exist from the start (0700): a guard writes requests only where they are read.
  // A broken folder is named on the page; it never stops the server.
  yield* Clock.currentTimeMillis.pipe(
    Effect.flatMap(store.tidy),
    Effect.catchCause((cause) =>
      Effect.logWarning("guard approvals: the folders could not be made or tidied", { cause }),
    ),
  );
  if (input.sweep) {
    yield* forkParked(
      Clock.currentTimeMillis.pipe(
        Effect.flatMap((now) => sweepGuardApprovals(store, world, now, overrides)),
        Effect.catchCause((cause) =>
          Effect.logWarning("guard approvals: the start's sweep failed", { cause }),
        ),
      ),
    );
  }
  // Requests nobody answered or used go while the server runs, not only at its start.
  yield* forkParked(
    Clock.currentTimeMillis.pipe(
      Effect.flatMap((now) => cleanGuardRequests(store, now, overrides)),
      Effect.catchCause((cause) =>
        Effect.logWarning("guard approvals: old requests could not be removed", { cause }),
      ),
      Effect.repeat(Schedule.spaced(CLEAN_EVERY)),
    ),
  );
  // The same list and tap for fork.ownerRead / fork.ownerAct (fork issue 2269), with this store
  // and the filler's wake.
  yield* OwnerViews.register({
    guardApprovals: Effect.flatMap(Clock.currentTimeMillis, (now) =>
      listGuardApprovals(store, world, now),
    ),
    guardDecide: (decided) => decide(store, world, overrides, decided),
  });
  return Layer.mergeAll(
    HttpRouter.add("GET", GUARD_APPROVALS_PATH, handleList(input.auth, store, world)),
    HttpRouter.add(
      "POST",
      GUARD_APPROVAL_DECIDE_PATH,
      handleDecide(input.auth, store, world, overrides),
    ),
    HttpRouter.add("POST", GUARD_APPROVAL_CONSUME_PATH, handleConsume(overrides)),
  );
});
