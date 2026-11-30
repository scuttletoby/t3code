/**
 * Fork: `GET /api/fork/needs-you-steps` lists this machine's open steps (read scope) and `POST
 * /api/fork/needs-you-steps/done` with `{ id }` is a person's Done (operate scope); other callers
 * get 401 or 403. An unreadable file answers `unreadable`, never an empty list.
 */
import {
  AuthOrchestrationOperateScope,
  AuthOrchestrationReadScope,
  NEEDS_YOU_STEP_DONE_PATH,
  NEEDS_YOU_STEPS_PATH,
  type NeedsYouStepDoneAnswer,
  type NeedsYouSteps,
  ThreadId,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../../auth/EnvironmentAuth.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { makeNeedsYouStore, type NeedsYouStore } from "./needsYouStore.ts";
import { openStepsForPage, settleStep } from "./needsYouSteps.ts";

const noStore = { headers: { "cache-control": "no-store" } };
const decodeDoneBody = Schema.decodeUnknownOption(
  Schema.Struct({ id: Schema.String.check(Schema.isNonEmpty()) }),
);

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;
type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadShell">;

/** The request's session holds `scope`; else the response to send instead. */
const authorize = Effect.fn("fork.needsYou.authorize")(function* (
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

/**
 * A thread's title now; `null` when it is gone or its read failed, a defect included: one broken
 * thread read must not turn the whole list into a 500.
 */
const titleOf = (threads: Threads, threadId: string) =>
  threads.getThreadShell(ThreadId.make(threadId)).pipe(
    Effect.map((shell) => (shell === null || shell.deletedAt !== null ? null : shell.title)),
    Effect.orElseSucceed(() => null),
    Effect.catchDefect(() => Effect.succeed(null)),
  );

export const handleList = Effect.fn("fork.needsYou.list")(function* (
  auth: Auth,
  store: Pick<NeedsYouStore, "read">,
  threads: Threads,
) {
  const refused = yield* authorize(auth, AuthOrchestrationReadScope);
  if (refused !== null) return refused;
  const loaded = yield* store.read;
  if (!loaded.ok) {
    return HttpServerResponse.jsonUnsafe(
      { state: "unreadable", issue: loaded.issue } satisfies NeedsYouSteps,
      noStore,
    );
  }
  const open = loaded.records.filter((record) => record.state === "open");
  const ids = Array.from(new Set(open.map((record) => record.threadId)));
  const titles = new Map(
    yield* Effect.forEach(
      ids,
      (id) => titleOf(threads, id).pipe(Effect.map((t) => [id, t] as const)),
      {
        concurrency: 4,
      },
    ),
  );
  const answer: NeedsYouSteps = {
    state: "read",
    steps: openStepsForPage(open, (id) => titles.get(id) ?? null),
  };
  return HttpServerResponse.jsonUnsafe(answer, noStore);
});

export const handleDone = Effect.fn("fork.needsYou.done")(function* (
  auth: Auth,
  store: Pick<NeedsYouStore, "update">,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeDoneBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  const now = yield* Clock.currentTimeMillis;
  const answer = yield* store
    .update((records): { records: typeof records | null; answer: NeedsYouStepDoneAnswer } => {
      const settled = settleStep(records, { id: body.value.id, by: { kind: "person" }, now });
      switch (settled.type) {
        case "settled":
          return { records: settled.records, answer: { state: "done" } };
        case "already":
          return { records: null, answer: { state: "already" } };
        case "unknown":
          return { records: null, answer: { state: "unknown" } };
      }
    })
    .pipe(
      Effect.catch((reason) =>
        Effect.logWarning("needs-you step: Done could not be saved", { reason }).pipe(
          Effect.as<NeedsYouStepDoneAnswer>({ state: "unreadable" }),
        ),
      ),
    );
  return HttpServerResponse.jsonUnsafe(answer, noStore);
});

/** In the server's routes (fork/forkLayers.ts `layerRoutes`). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const store = yield* makeNeedsYouStore;
    return Layer.mergeAll(
      HttpRouter.add("GET", NEEDS_YOU_STEPS_PATH, handleList(auth, store, threads)),
      HttpRouter.add("POST", NEEDS_YOU_STEP_DONE_PATH, handleDone(auth, store)),
    );
  }),
);
