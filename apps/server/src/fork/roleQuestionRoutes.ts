/**
 * Fork (issue 808): the answer card's routes over the kept owner questions. The answer message goes
 * before the record is written, under command ids made from the record's id, so after a stop between
 * the two the next press finds the message the thread already got, sends no second one and records it.
 */
import { AuthOrchestrationOperateScope, AuthOrchestrationReadScope } from "@t3tools/contracts/auth";
import { CommandId, MessageId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  ROLE_QUESTION_ANSWER_PATH,
  ROLE_QUESTION_DISMISS_PATH,
  ROLE_QUESTIONS_PATH,
  RoleQuestionAnswerBody,
  type RoleQuestionActionAnswer,
  type RoleQuestionsRead,
} from "@t3tools/contracts/rpc";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";
import * as Stream from "effect/Stream";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { OwnerQuestionStore } from "./ownerQuestionStore.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";
import {
  answerOwnerQuestion,
  type OwnerQuestionAnswerRefusal,
  type OwnerQuestionRecord,
  sentAnswers,
} from "./roleQuestion.ts";

const noStore = { headers: { "cache-control": "no-store" } };
const decodeAnswerBody = Schema.decodeUnknownOption(RoleQuestionAnswerBody);
const decodeDismissBody = Schema.decodeUnknownOption(
  Schema.Struct({ id: Schema.String.check(Schema.isNonEmpty()) }),
);

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;
type Store = OwnerQuestionStore["Service"];
type Threads = Pick<ThreadManagement.ThreadManagementService["Service"], "dispatch">;
/** What the engine keeps of a command: whether it was accepted or refused, and the events it made. */
interface Engine {
  readonly receipts: Pick<CommandReceiptStore.CommandReceiptStoreV2["Service"], "getByCommandId">;
  readonly events: Pick<EventSink.EventSinkV2["Service"], "readByCommandId">;
}
type State = RoleQuestionActionAnswer["state"];

/**
 * The message's ids come from the record alone. The engine keeps a refusal under its command id for
 * good (also after a restart), so each refused try moves on to the next number.
 */
const answerCommandId = (id: string, attempt: number) =>
  CommandId.make(`fork:role-question-answer:${id}${attempt === 1 ? "" : `:${attempt}`}`);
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
const orUnreadable =
  (what: string) =>
  <A, E>(step: Effect.Effect<A, E>): Effect.Effect<A | "unreadable"> =>
    step.pipe(
      Effect.catch((reason) =>
        Effect.logWarning(`role question: ${what}`, { reason }).pipe(
          Effect.as("unreadable" as const),
        ),
      ),
    );

/**
 * Whether the record's answer message reached its thread already (with its text, null when the
 * engine no longer has it), else the command id the next try goes under: the first not refused yet.
 */
const findSend = Effect.fn("fork.roleQuestions.findSend")(function* (engine: Engine, id: string) {
  for (let attempt = 1; ; attempt += 1) {
    const commandId = answerCommandId(id, attempt);
    const receipt = yield* engine.receipts.getByCommandId(commandId);
    if (Option.isNone(receipt)) return { type: "unsent", commandId } as const;
    if (receipt.value.status === "rejected") continue;
    const events = yield* Stream.runCollect(engine.events.readByCommandId({ commandId }));
    const messageId = answerMessageId(id);
    for (const { event } of events) {
      if (event.type === "message.updated" && event.payload.id === messageId) {
        return { type: "sent", text: event.payload.text } as const;
      }
    }
    return { type: "sent", text: null } as const;
  }
});

/** Closes an open record whose answer the thread already got, with the answer it got. */
const recordSent = (
  store: Pick<Store, "answer">,
  record: OwnerQuestionRecord,
  text: string | null,
  at: string,
) =>
  store
    .answer(record.id, sentAnswers(record, text), at)
    .pipe(orUnreadable("an answer sent before cannot be recorded"));

/** A thread's open kept questions, or `unreadable` (never shown as "none"). */
const listQuestions = Effect.fn("fork.roleQuestions.listQuestions")(function* (
  store: Pick<Store, "listOpen">,
  threadId: string,
) {
  const open = yield* store.listOpen.pipe(orUnreadable("the open questions cannot be read"));
  if (open === "unreadable") return { state: "unreadable" } satisfies RoleQuestionsRead;
  return {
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
  } satisfies RoleQuestionsRead;
});

export const handleList = Effect.fn("fork.roleQuestions.list")(function* (
  auth: Auth,
  store: Pick<Store, "listOpen">,
) {
  const refused = yield* authorize(auth, AuthOrchestrationReadScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const threadId = new URL(request.url, "http://localhost").searchParams.get("threadId")?.trim();
  if (!threadId) return HttpServerResponse.text("Bad Request", { status: 400 });
  return HttpServerResponse.jsonUnsafe(yield* listQuestions(store, threadId), noStore);
});

/** One answer at a time in this process, so two presses cannot each send their own message. */
const answerQuestion = Effect.fn("fork.roleQuestions.answerQuestion")(function* (
  store: Pick<Store, "get" | "answer">,
  threads: Threads,
  lock: Semaphore.Semaphore,
  engine: Engine,
  { id, answers }: RoleQuestionAnswerBody,
) {
  return yield* Effect.gen(function* () {
    const record = yield* store.get(id).pipe(orUnreadable("the question cannot be read"));
    if (record === "unreadable") return record;
    if (record === null) return REFUSED.unknown_record;
    const at = DateTime.formatIso(yield* DateTime.now);
    // Checked before anything is sent: a closed record, an empty answer or a stray id sends nothing.
    const plan = answerOwnerQuestion(record, answers, at);
    if (plan.type === "refused") return REFUSED[plan.reason];
    const before = yield* findSend(engine, record.id).pipe(
      orUnreadable("whether the answer was sent before cannot be read"),
    );
    if (before === "unreadable") return before;
    if (before.type === "sent") {
      const kept = yield* recordSent(store, record, before.text, at);
      if (kept === "unreadable") return kept;
      return before.text === plan.message ? "answered" : "already_answered";
    }
    const sent = yield* threads
      .dispatch({
        type: "message.dispatch",
        commandId: before.commandId,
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
});

export const handleAnswer = Effect.fn("fork.roleQuestions.answer")(function* (
  auth: Auth,
  store: Pick<Store, "get" | "answer">,
  threads: Threads,
  lock: Semaphore.Semaphore,
  engine: Engine,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeAnswerBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  return reply(yield* answerQuestion(store, threads, lock, engine, body.value));
});

/** A person's Dismiss; one at a time with the answers (the same lock). */
const dismissQuestion = Effect.fn("fork.roleQuestions.dismissQuestion")(function* (
  store: Pick<Store, "get" | "answer" | "withdraw">,
  lock: Semaphore.Semaphore,
  engine: Engine,
  id: string,
) {
  return yield* Effect.gen(function* () {
    const record = yield* store.get(id).pipe(orUnreadable("the question cannot be read"));
    if (record === "unreadable") return record;
    if (record === null) return REFUSED.unknown_record;
    if (record.status !== "open") return REFUSED[record.status];
    const at = DateTime.formatIso(yield* DateTime.now);
    const before = yield* findSend(engine, record.id).pipe(
      orUnreadable("whether the answer was sent before cannot be read"),
    );
    if (before === "unreadable") return before;
    // The thread has its answer: the question closes as answered, not as dismissed.
    if (before.type === "sent") {
      const kept = yield* recordSent(store, record, before.text, at);
      return kept === "unreadable" ? kept : REFUSED.answered;
    }
    const after = yield* store
      .withdraw(record.id, "dismissed", at)
      .pipe(orUnreadable("the question cannot be dismissed"));
    return after === "unreadable" ? after : ("dismissed" as const);
  }).pipe(lock.withPermits(1));
});

export const handleDismiss = Effect.fn("fork.roleQuestions.dismiss")(function* (
  auth: Auth,
  store: Pick<Store, "get" | "answer" | "withdraw">,
  lock: Semaphore.Semaphore,
  engine: Engine,
) {
  const refused = yield* authorize(auth, AuthOrchestrationOperateScope);
  if (refused !== null) return refused;
  const request = yield* HttpServerRequest.HttpServerRequest;
  const body = decodeDismissBody(yield* request.json.pipe(Effect.orElseSucceed(() => null)));
  if (Option.isNone(body)) return HttpServerResponse.text("Bad Request", { status: 400 });
  return reply(yield* dismissQuestion(store, lock, engine, body.value.id));
});

/** In the server's routes (fork/forkLayers.ts `layerRoutes`), with the store provided there. */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const store = yield* OwnerQuestionStore;
    const engine: Engine = {
      receipts: yield* CommandReceiptStore.CommandReceiptStoreV2,
      events: yield* EventSink.EventSinkV2,
    };
    const lock = yield* Semaphore.make(1);
    // The same reads and presses for fork.ownerRead / fork.ownerAct (fork issue 2269): one lock.
    yield* OwnerViews.register({
      roleQuestions: (threadId) => listQuestions(store, threadId),
      roleAnswer: (body) => answerQuestion(store, threads, lock, engine, body),
      roleDismiss: (id) => dismissQuestion(store, lock, engine, id),
    });
    return Layer.mergeAll(
      HttpRouter.add("GET", ROLE_QUESTIONS_PATH, handleList(auth, store)),
      HttpRouter.add(
        "POST",
        ROLE_QUESTION_ANSWER_PATH,
        handleAnswer(auth, store, threads, lock, engine),
      ),
      HttpRouter.add("POST", ROLE_QUESTION_DISMISS_PATH, handleDismiss(auth, store, lock, engine)),
    );
  }),
).pipe(
  Layer.provide(
    // The runtime's own event sink: layers memoize by reference.
    Layer.merge(CommandReceiptStore.layerFromApplicationReceipts, RuntimeLayer.layerEventSink),
  ),
);
