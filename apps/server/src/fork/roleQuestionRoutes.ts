/**
 * Fork (issue 808): the answer card's routes over the kept owner questions (ownerQuestionStore.ts).
 * `GET ROLE_QUESTIONS_PATH?threadId=` lists a thread's open ones (read scope). `POST
 * ROLE_QUESTION_ANSWER_PATH` with `{ id, answers }` sends the answer to the thread as one message
 * and then records it answered; `POST ROLE_QUESTION_DISMISS_PATH` with `{ id }` closes it with no
 * message (operate scope). Other callers get 401 or 403.
 *
 * The message goes before the record is written, under a command id made from the record's id: a
 * stop between the two leaves the card open, and answering again sends no second message (the
 * engine replays that command) and then records the answer. A record answered or withdrawn first
 * takes no answer and sends nothing.
 */
import {
  AuthOrchestrationOperateScope,
  AuthOrchestrationReadScope,
  CommandId,
  MessageId,
  ROLE_QUESTION_ANSWER_PATH,
  ROLE_QUESTION_DISMISS_PATH,
  ROLE_QUESTIONS_PATH,
  RoleQuestionAnswerBody,
  type RoleQuestionActionAnswer,
  type RoleQuestionsRead,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";
import { HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { OwnerQuestionStore } from "./ownerQuestionStore.ts";
import { answerOwnerQuestion, type OwnerQuestionAnswerRefusal } from "./roleQuestion.ts";

const noStore = { headers: { "cache-control": "no-store" } };
const decodeAnswerBody = Schema.decodeUnknownOption(RoleQuestionAnswerBody);
const decodeDismissBody = Schema.decodeUnknownOption(
  Schema.Struct({ id: Schema.String.check(Schema.isNonEmpty()) }),
);

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;
type Store = OwnerQuestionStore["Service"];
type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "dispatch">;
type State = RoleQuestionActionAnswer["state"];

/** The message's ids: one per record, so a second send of the same answer is the same command. */
const answerCommandId = (id: string) => CommandId.make(`fork:role-question-answer:${id}`);
const answerMessageId = (id: string) => MessageId.make(`message:role-question-answer:${id}`);

const REFUSED: Record<OwnerQuestionAnswerRefusal | "unknown_record", State> = {
  answered: "already_answered",
  withdrawn: "withdrawn",
  empty: "empty",
  unknown_question: "unknown_question",
  unknown_record: "unknown",
};

/** The request's session holds `scope`; else the response to send instead. */
const authorize = Effect.fn("fork.roleQuestions.authorize")(function* (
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

const reply = (state: State) =>
  HttpServerResponse.jsonUnsafe({ state } satisfies RoleQuestionActionAnswer, noStore);

/** A store step that fails is `unreadable`: logged, nothing changed by this call. */
const orUnreadable = <A>(what: string) =>
  Effect.catch((reason: unknown) =>
    Effect.logWarning(`role question: ${what}`, { reason }).pipe(
      Effect.as<A | "unreadable">("unreadable"),
    ),
  );

export const handleList = Effect.fn("fork.roleQuestions.list")(function* (
  auth: Auth,
  store: Pick<Store, "listOpen">,
) {
  const refused = yield* authorize(auth, AuthOrchestrationReadScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const threadId = new URL(request.url, "http://localhost").searchParams.get("threadId")?.trim();
  if (!threadId) return HttpServerResponse.text("Bad Request", { status: 400 });
  const open = yield* store.listOpen.pipe(orUnreadable("the open questions cannot be read"));
  if (open === "unreadable") {
    return HttpServerResponse.jsonUnsafe(
      { state: "unreadable" } satisfies RoleQuestionsRead,
      noStore,
    );
  }
  const answer: RoleQuestionsRead = {
    state: "read",
    threadId: ThreadId.make(threadId),
    questions: open
      .filter((record) => record.threadId === threadId)
      .map(({ id, threadId: of, role, questions, askedAt }) => ({
        id,
        threadId: of,
        role,
        questions,
        askedAt,
      })),
  };
  return HttpServerResponse.jsonUnsafe(answer, noStore);
});

/** One answer at a time in this process, so two presses cannot each send their own message. */
export const handleAnswer = Effect.fn("fork.roleQuestions.answer")(function* (
  auth: Auth,
  store: Pick<Store, "get" | "answer">,
  threads: Threads,
  lock: Semaphore.Semaphore,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeAnswerBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  const { id, answers } = body.value;
  const state = yield* Effect.gen(function* () {
    const record = yield* store.get(id).pipe(orUnreadable("the question cannot be read"));
    if (record === "unreadable") return record;
    if (record === null) return REFUSED.unknown_record;
    const at = DateTime.formatIso(yield* DateTime.now);
    // Checked before anything is sent: a closed record, an empty answer or a stray id sends nothing.
    const plan = answerOwnerQuestion(record, answers, at);
    if (plan.type === "refused") return REFUSED[plan.reason];
    const sent = yield* threads
      .dispatch({
        type: "message.dispatch",
        commandId: answerCommandId(record.id),
        threadId: record.threadId,
        messageId: answerMessageId(record.id),
        text: plan.message,
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "user",
        creationSource: "web",
      })
      .pipe(
        Effect.as(true),
        Effect.catch((reason) =>
          Effect.logWarning("role question: the answer could not be sent; nothing changed", {
            reason,
          }).pipe(Effect.as(false)),
        ),
      );
    if (!sent) return "unsent" as const;
    const saved = yield* store
      .answer(record.id, answers, at)
      .pipe(orUnreadable("the answer was sent but its record cannot be written"));
    if (saved === "unreadable") return saved;
    return saved.type === "answered" ? "answered" : REFUSED[saved.reason];
  }).pipe(lock.withPermits(1));
  return reply(state);
});

export const handleDismiss = Effect.fn("fork.roleQuestions.dismiss")(function* (
  auth: Auth,
  store: Pick<Store, "get" | "withdraw">,
  lock: Semaphore.Semaphore,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeDismissBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  const state = yield* Effect.gen(function* () {
    const record = yield* store
      .get(body.value.id)
      .pipe(orUnreadable("the question cannot be read"));
    if (record === "unreadable") return record;
    if (record === null) return REFUSED.unknown_record;
    if (record.status !== "open") return REFUSED[record.status];
    const at = DateTime.formatIso(yield* DateTime.now);
    const after = yield* store
      .withdraw(record.id, "dismissed", at)
      .pipe(orUnreadable("the question cannot be dismissed"));
    return after === "unreadable" ? after : ("dismissed" as const);
  }).pipe(lock.withPermits(1));
  return reply(state);
});

/** In the server's routes (fork/forkLayers.ts `layerRoutes`), with the store provided there. */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const store = yield* OwnerQuestionStore;
    const lock = yield* Semaphore.make(1);
    return Layer.mergeAll(
      HttpRouter.add("GET", ROLE_QUESTIONS_PATH, handleList(auth, store)),
      HttpRouter.add("POST", ROLE_QUESTION_ANSWER_PATH, handleAnswer(auth, store, threads, lock)),
      HttpRouter.add("POST", ROLE_QUESTION_DISMISS_PATH, handleDismiss(auth, store, lock)),
    );
  }),
);
