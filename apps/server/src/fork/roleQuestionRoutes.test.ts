/**
 * Fork (issue 808): the answer card's routes over a real owner-question store, with a fake auth and
 * a fake thread send: who may list and act, that an answer reaches its thread once and only after
 * every check, and what a refused send or a failed write leaves.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { AuthOrchestrationOperateScope, AuthOrchestrationReadScope } from "@t3tools/contracts/auth";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import {
  ROLE_QUESTION_ANSWER_PATH,
  ROLE_QUESTION_DISMISS_PATH,
  ROLE_QUESTIONS_PATH,
} from "@t3tools/contracts/rpc";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";
import * as Stream from "effect/Stream";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import type * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as OwnerQuestionStore from "./ownerQuestionStore.ts";
import { type OwnerQuestionRecord, ownerQuestionId, ownerQuestionReply } from "./roleQuestion.ts";
import { handleAnswer, handleDismiss, handleList } from "./roleQuestionRoutes.ts";

/** `authorization: Bearer <scopes, comma separated>`; no header is no session. */
const auth = {
  authenticateHttpRequest: (request: { readonly headers: Record<string, string | undefined> }) => {
    const header = request.headers["authorization"];
    return header === undefined
      ? Effect.fail("no session")
      : Effect.succeed({ scopes: header.replace("Bearer ", "").split(",") });
  },
} as unknown as Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;

const READ = `Bearer ${AuthOrchestrationReadScope}`;
const OPERATE = `Bearer ${AuthOrchestrationReadScope},${AuthOrchestrationOperateScope}`;

const ORCHESTRATOR = ThreadId.make("thread-orchestrator");
const OTHER = ThreadId.make("thread-other");

const branch: OrchestrationV2UserInputQuestion = {
  id: "branch",
  header: "Branch",
  question: "Which branch?",
  options: [
    { label: "main", description: "the default branch" },
    { label: "next", description: "the next release" },
  ],
};
const why: OrchestrationV2UserInputQuestion = {
  id: "why",
  header: "Why",
  question: "Why now?",
  options: [],
};

const open = (
  threadId: ThreadId,
  toolCallId: string,
  askedAt = "2026-12-12T10:00:00.000Z",
): OwnerQuestionRecord & { readonly status: "open" } => ({
  id: ownerQuestionId(threadId, toolCallId),
  threadId,
  role: "orchestrator",
  toolCallId,
  questions: [branch, why],
  askedAt,
  status: "open",
});

const PATHS = {
  list: ROLE_QUESTIONS_PATH,
  answer: ROLE_QUESTION_ANSWER_PATH,
  dismiss: ROLE_QUESTION_DISMISS_PATH,
};

interface Sent {
  readonly commandId: string;
  readonly threadId: string;
  readonly messageId: string;
  readonly text: string;
  readonly dispatchMode: unknown;
  readonly createdBy: unknown;
}

/** JSON, or the text itself for a plain-text refusal. */
const parseBody = (text: string): unknown => {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
};

/**
 * A real store in a temp folder, and an engine that keeps a receipt per command id as the real one
 * does: an accepted id is replayed and a refused one is refused for good. `sent` holds the messages
 * the threads got.
 */
const harness = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const real = yield* OwnerQuestionStore.make({
    directory: path.join(yield* fs.makeTempDirectoryScoped({ prefix: "role-q-" }), "q"),
  });
  const failing = { send: false, write: false };
  const sent: Array<Sent> = [];
  const receipts = new Map<string, "accepted" | "rejected">();
  const store: OwnerQuestionStore.OwnerQuestionStore["Service"] = {
    ...real,
    answer: (id, answers, at) =>
      failing.write
        ? Effect.fail(
            new OwnerQuestionStore.OwnerQuestionStoreError({
              reason: "unwritable",
              detail: "full",
            }),
          )
        : real.answer(id, answers, at),
  };
  const threads = {
    dispatch: (command: Sent) =>
      Effect.suspend(() => {
        const known = receipts.get(command.commandId);
        if (known === "accepted") return Effect.succeed({ replayed: true });
        if (known === "rejected") return Effect.fail("previously rejected");
        receipts.set(command.commandId, failing.send ? "rejected" : "accepted");
        if (failing.send) return Effect.fail("thread is being moved");
        sent.push(command);
        return Effect.succeed({});
      }),
  } as unknown as Parameters<typeof handleAnswer>[2];
  const engine = {
    receipts: {
      getByCommandId: (commandId: string) =>
        Effect.sync(() =>
          Option.fromUndefinedOr(receipts.get(commandId)).pipe(
            Option.map((status) => ({ status })),
          ),
        ),
    },
    events: {
      readByCommandId: ({ commandId }: { readonly commandId: string }) =>
        Stream.fromIterable(
          sent
            .filter((command) => command.commandId === commandId)
            .map(({ messageId, text }) => ({
              event: { type: "message.updated", payload: { id: messageId, text } },
            })),
        ),
    },
  } as unknown as Parameters<typeof handleAnswer>[4];
  const lock = yield* Semaphore.make(1);
  const call = Effect.fn("test.roleQuestions.call")(function* (
    route: "list" | "answer" | "dismiss",
    input: { readonly session?: string; readonly query?: string; readonly body?: unknown },
  ) {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (input.session !== undefined) headers["authorization"] = input.session;
    const url = `http://127.0.0.1:3773${PATHS[route]}${input.query ?? ""}`;
    const request = new Request(
      url,
      route === "list"
        ? { headers }
        : { method: "POST", headers, body: JSON.stringify(input.body ?? null) },
    );
    const handled =
      route === "list"
        ? handleList(auth, store)
        : route === "answer"
          ? handleAnswer(auth, store, threads, lock, engine)
          : handleDismiss(auth, store, lock, engine);
    const response = yield* handled.pipe(
      Effect.provideService(
        HttpServerRequest.HttpServerRequest,
        HttpServerRequest.fromWeb(request),
      ),
    );
    const web = HttpServerResponse.toWeb(response);
    const text = yield* Effect.promise(() => web.text());
    return { status: web.status, body: parseBody(text) };
  });
  return { real, failing, sent, call };
});

it.layer(NodeServices.layer)("role question routes", (it) => {
  it.effect("who may list, answer and dismiss; a bad request is 400", () =>
    Effect.gen(function* () {
      const { call } = yield* harness;
      const rows: ReadonlyArray<
        [route: "list" | "answer" | "dismiss", session: string | undefined, status: number]
      > = [
        ["list", undefined, 401],
        ["list", "Bearer other", 403],
        ["answer", undefined, 401],
        ["answer", READ, 403],
        ["dismiss", READ, 403],
      ];
      for (const [route, session, status] of rows) {
        const got = yield* call(route, {
          ...(session === undefined ? {} : { session }),
          query: `?threadId=${ORCHESTRATOR}`,
          body: { id: "x", answers: {} },
        });
        assert.strictEqual(got.status, status, `${route} ${session ?? "no session"}`);
      }
      assert.strictEqual((yield* call("list", { session: READ })).status, 400);
      assert.strictEqual(
        (yield* call("answer", { session: OPERATE, body: { id: 1 } })).status,
        400,
      );
      assert.strictEqual((yield* call("dismiss", { session: OPERATE, body: {} })).status, 400);
    }),
  );

  it.effect("lists one thread's open questions, oldest first, closed ones left out", () =>
    Effect.gen(function* () {
      const { real, call } = yield* harness;
      const late = open(ORCHESTRATOR, "toolu_late", "2026-12-12T11:00:00.000Z");
      const early = open(ORCHESTRATOR, "toolu_early", "2026-12-12T09:00:00.000Z");
      const answered = open(ORCHESTRATOR, "toolu_answered");
      for (const record of [late, early, answered, open(OTHER, "toolu_other")]) {
        yield* real.insertNew(record);
      }
      yield* real.answer(answered.id, { branch: "main" }, "2026-12-12T12:00:00.000Z");

      const got = yield* call("list", { session: READ, query: `?threadId=${ORCHESTRATOR}` });
      assert.strictEqual(got.status, 200);
      assert.deepStrictEqual(got.body, {
        state: "read",
        threadId: ORCHESTRATOR,
        questions: [early, late].map(({ id, threadId, role, questions, askedAt }) => ({
          id,
          threadId,
          role,
          questions,
          askedAt,
        })),
      });
    }),
  );

  it.effect("an answer goes to its thread once, after every check; dismiss sends nothing", () =>
    Effect.gen(function* () {
      const { real, sent, call } = yield* harness;
      const record = open(ORCHESTRATOR, "toolu_1");
      const dismissed = open(ORCHESTRATOR, "toolu_2");
      yield* real.insertNew(record);
      yield* real.insertNew(dismissed);
      const answer = (id: string, answers: unknown) =>
        call("answer", { session: OPERATE, body: { id, answers } }).pipe(
          Effect.map((got) => got.body),
        );

      // Refused before anything is sent.
      assert.deepStrictEqual(yield* answer(record.id, { branch: " " }), { state: "empty" });
      assert.deepStrictEqual(yield* answer(record.id, { nope: "x" }), {
        state: "unknown_question",
      });
      assert.deepStrictEqual(yield* answer(ownerQuestionId(ORCHESTRATOR, "toolu_none"), {}), {
        state: "unknown",
      });
      assert.deepStrictEqual(sent, []);

      assert.deepStrictEqual(yield* answer(record.id, { branch: ["next"], why: "release" }), {
        state: "answered",
      });
      assert.strictEqual(sent.length, 1);
      const message = sent[0]!;
      assert.strictEqual(message.threadId, ORCHESTRATOR);
      assert.strictEqual(message.createdBy, "user");
      assert.deepStrictEqual(message.dispatchMode, { type: "queue_after_active" });
      assert.include(message.text, record.id);
      assert.include(message.text, "- Which branch? next");
      assert.include(message.text, "- Why now? release");
      assert.strictEqual((yield* real.get(record.id))?.status, "answered");

      // The first answer stands: a second answer or a dismissal changes nothing and sends nothing.
      assert.deepStrictEqual(yield* answer(record.id, { branch: "main" }), {
        state: "already_answered",
      });
      const dismiss = (id: string) =>
        call("dismiss", { session: OPERATE, body: { id } }).pipe(Effect.map((got) => got.body));
      assert.deepStrictEqual(yield* dismiss(record.id), { state: "already_answered" });

      assert.deepStrictEqual(yield* dismiss(dismissed.id), { state: "dismissed" });
      assert.deepStrictEqual(yield* dismiss(dismissed.id), { state: "withdrawn" });
      assert.deepStrictEqual(yield* answer(dismissed.id, { branch: "main" }), {
        state: "withdrawn",
      });
      assert.deepStrictEqual(yield* dismiss(ownerQuestionId(OTHER, "toolu_none")), {
        state: "unknown",
      });
      assert.strictEqual(sent.length, 1);
      assert.strictEqual((yield* real.get(dismissed.id))?.status, "withdrawn");
    }),
  );

  it.effect("an answer the engine refused goes through on a later try, as one message", () =>
    Effect.gen(function* () {
      const { real, failing, sent, call } = yield* harness;
      const record = open(ORCHESTRATOR, "toolu_1");
      yield* real.insertNew(record);
      const answer = call("answer", {
        session: OPERATE,
        body: { id: record.id, answers: { branch: "main" } },
      }).pipe(Effect.map((got) => got.body));

      // Refused twice: the engine keeps both refusals, each under its own command id.
      failing.send = true;
      assert.deepStrictEqual(yield* answer, { state: "unsent" });
      assert.deepStrictEqual(yield* answer, { state: "unsent" });
      assert.strictEqual((yield* real.get(record.id))?.status, "open");
      assert.deepStrictEqual(sent, []);

      // The next try lands but its record cannot be written; the one after sends no second message.
      failing.send = false;
      failing.write = true;
      assert.deepStrictEqual(yield* answer, { state: "unreadable" });
      assert.strictEqual((yield* real.get(record.id))?.status, "open");
      failing.write = false;
      assert.deepStrictEqual(yield* answer, { state: "answered" });
      assert.strictEqual((yield* real.get(record.id))?.status, "answered");
      assert.strictEqual(sent.length, 1);
    }),
  );

  it.effect("after an unrecorded send, another answer or a dismissal keeps the one sent", () =>
    Effect.gen(function* () {
      const { real, failing, sent, call } = yield* harness;
      for (const second of ["answer", "dismiss"] as const) {
        const record = open(ORCHESTRATOR, `toolu_${second}`);
        yield* real.insertNew(record);
        failing.write = true;
        const first = yield* call("answer", {
          session: OPERATE,
          body: { id: record.id, answers: { branch: ["main", "next"] } },
        });
        assert.deepStrictEqual(first.body, { state: "unreadable" });
        failing.write = false;

        const got = yield* call(second, {
          session: OPERATE,
          body: { id: record.id, ...(second === "answer" ? { answers: { why: "later" } } : {}) },
        });
        assert.deepStrictEqual(got.body, { state: "already_answered" });
        // The record says what the thread was told.
        const kept = yield* real.get(record.id);
        assert.strictEqual(kept?.status, "answered");
        assert.strictEqual(kept && ownerQuestionReply(kept), sent.at(-1)?.text);
      }
      assert.strictEqual(sent.length, 2);
    }),
  );
});
