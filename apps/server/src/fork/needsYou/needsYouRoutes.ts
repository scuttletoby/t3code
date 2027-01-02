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
  type ProjectId,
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
import * as OwnerViews from "../ownerViews/ownerViewsRpc.ts";
import { makeProjectTitles, noProjectTitles, type ProjectTitles } from "../projectTitles.ts";
import { makeNeedsYouStore, type NeedsYouStore } from "./needsYouStore.ts";
import { inactiveThread, openStepsForPage, settleStep } from "./needsYouSteps.ts";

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
 * Omit a gone or archived chat (undefined). A failed read keeps the step with no title (null).
 */
const titleOf = (threads: Threads, threadId: string) =>
  threads.getThreadShell(ThreadId.make(threadId)).pipe(
    Effect.map((shell): { title: string; projectId: ProjectId } | undefined =>
      shell === null || inactiveThread(shell)
        ? undefined
        : { title: shell.title, projectId: shell.projectId },
    ),
    Effect.orElseSucceed(() => null),
    Effect.catchDefect(() => Effect.succeed(null)),
  );

/** The open steps with their threads' titles now, or why the file cannot be read. */
export const listSteps = Effect.fn("fork.needsYou.listSteps")(function* (
  store: Pick<NeedsYouStore, "read">,
  threads: Threads,
  projectTitles: ProjectTitles = noProjectTitles,
) {
  const loaded = yield* store.read;
  if (!loaded.ok) return { state: "unreadable", issue: loaded.issue } satisfies NeedsYouSteps;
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
  const projects = yield* projectTitles([...titles.values()].flatMap((t) => t?.projectId ?? []));
  return {
    state: "read",
    steps: openStepsForPage(
      open.filter((record) => titles.get(record.threadId) !== undefined),
      (id) => titles.get(id)?.title ?? null,
      (id) => {
        const thread = titles.get(id);
        return thread ? projects.get(thread.projectId) : undefined;
      },
    ),
  } satisfies NeedsYouSteps;
});

export const handleList = Effect.fn("fork.needsYou.list")(function* (
  auth: Auth,
  store: Pick<NeedsYouStore, "read">,
  threads: Threads,
) {
  const refused = yield* authorize(auth, AuthOrchestrationReadScope);
  if (refused !== null) return refused;
  return HttpServerResponse.jsonUnsafe(yield* listSteps(store, threads), noStore);
});

/** A person's Done; settled once (a second press answers `already`). */
export const markDone = Effect.fn("fork.needsYou.markDone")(function* (
  store: Pick<NeedsYouStore, "update">,
  id: string,
) {
  const now = yield* Clock.currentTimeMillis;
  const answer = yield* store
    .update((records): { records: typeof records | null; answer: NeedsYouStepDoneAnswer } => {
      const settled = settleStep(records, { id, by: { kind: "person" }, now });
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
  return answer;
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
  return HttpServerResponse.jsonUnsafe(yield* markDone(store, body.value.id), noStore);
});

/** In the server's routes (fork/forkLayers.ts `layerRoutes`). */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const store = yield* makeNeedsYouStore;
    const projectTitles = yield* makeProjectTitles;
    // The same reads and Done for fork.ownerRead / fork.ownerAct (fork issue 2269).
    yield* OwnerViews.register({
      steps: listSteps(store, threads, projectTitles),
      stepDone: (id) => markDone(store, id),
    });
    return Layer.mergeAll(
      HttpRouter.add("GET", NEEDS_YOU_STEPS_PATH, handleList(auth, store, threads)),
      HttpRouter.add("POST", NEEDS_YOU_STEP_DONE_PATH, handleDone(auth, store)),
    );
  }),
);
