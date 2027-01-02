/**
 * Fork (issue 3377): cards of a helper on a linked machine: its result here names them, and a card
 * taken back while that machine was away is taken back once it answers.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import {
  EnvironmentId,
  NodeId,
  OrchestratorMcpFailure,
  ProviderInstanceId,
  RuntimeRequestId,
  ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { TestClock } from "effect/testing";
import { HttpClient, HttpClientResponse } from "effect/http";

import * as ServerConfig from "../config.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { type CardWithdrawal, makeCardWithdrawals } from "./cardWithdrawals.ts";
import { flush } from "./cardWithdrawalsSend.ts";
import * as LinkedCardsNote from "./linkedCardsNote.ts";
import type { PromptsRead } from "./remoteTaskPrompts.ts";

const here = EnvironmentId.make("env-here");
const box = EnvironmentId.make("env-box");
const parent = ThreadId.make("thread:parent");
const child = ThreadId.make("thread:child");
const taskId = NodeId.make("task:linked");

const PROMPTS = { found: true, questions: [], approval: null, secrets: [], pairings: [] };
const CARDS = [
  { id: "step_1", kind: "step", text: "Sign in", until: "signed in", over: false },
  { id: "step_2", kind: "step", text: "Allow it", until: "", over: true },
  { id: "step_3", kind: "note", text: "Restart", until: "a tip", over: false },
];

/** The result as it is recorded here, given what the box answers. */
const resultFor = (answer: () => Response, status = "completed", result = "Done.") =>
  Effect.gen(function* () {
    const note = yield* LinkedCardsNote.make({
      getThreadRecords: () =>
        Effect.succeed({
          subagents: [
            {
              id: taskId,
              result: null,
              remoteChild: { environmentId: box, threadId: child, label: "box" },
            },
          ],
        } as never),
    });
    return yield* note(parent, taskId, status, result);
  }).pipe(
    Effect.provide(
      Layer.mergeAll(
        Layer.succeed(PeerLinks.PeerLinks, {
          resolve: () => Effect.succeed({ url: "http://box.test", token: "link" }),
        } as never),
        Layer.succeed(
          HttpClient.HttpClient,
          HttpClient.make((request) =>
            Effect.sync(() => HttpClientResponse.fromWeb(request, answer())),
          ),
        ),
      ),
    ),
  );

it.effect("the result of a helper on a linked machine names the cards it left there", () =>
  Effect.gen(function* () {
    const cards = () => Response.json({ ...PROMPTS, cards: CARDS });
    const noted = yield* resultFor(cards);
    expect(noted).toContain('- step step_1 "Sign in": shown to the owner until "signed in".');
    expect(noted).toContain('- step step_2 "Allow it": the task went on without it');
    expect(noted).toContain('- optional, not shown to the owner: "Restart", "a tip"');
    expect(noted).toContain(`environmentId ${box} and threadId ${child}`);
    // Recorded again after a stop half-way: the note is not doubled.
    expect(yield* resultFor(cards, "completed", noted)).toBe(noted);
    expect(yield* resultFor(cards, "cancelled")).toBe("Done.");
    // An older machine names none, and its result stands.
    expect(yield* resultFor(() => Response.json(PROMPTS))).toBe("Done.");
    expect(yield* resultFor(() => new Response("<!doctype html>"))).toBe("Done.");
    // One that is away may still show a card.
    expect(yield* resultFor(() => new Response("", { status: 503 }))).toContain(
      "box did not say whether this task left a card",
    );
  }),
);

it.effect("a take-back kept while the machine was away is sent once it is back, and once", () =>
  Effect.gen(function* () {
    yield* TestClock.setTime(1_800_000_000_000);
    const store = yield* makeCardWithdrawals;
    const withdrawal = (id: string): CardWithdrawal => ({
      environmentId: box,
      threadId: child,
      requestId: RuntimeRequestId.make(id),
      reason: "the task is done",
      parentThreadId: parent,
      providerInstanceId: ProviderInstanceId.make("codex"),
      at: 1_800_000_000_000,
    });
    yield* store.update(() => [withdrawal("step_1"), withdrawal("step_2"), withdrawal("step_3")]);
    const sent: Array<unknown> = [];
    let answer: PromptsRead = { type: "unknown", reason: "unreachable" };
    const failWith: Record<string, OrchestratorMcpFailure["code"]> = {
      step_2: "invalid_request",
      step_3: "orchestration_error",
    };
    const send = flush({
      here,
      read: () => Effect.sync(() => answer),
      forwarding: {
        call: (scope, tool, environmentId, params) =>
          Effect.suspend(() => {
            const { requestId } = params as { readonly requestId: string };
            sent.push([scope.thread?.threadId, tool.name, environmentId, params]);
            const code = failWith[requestId];
            return code === undefined
              ? Effect.succeed({ requestId, card: "withdrawn" } as never)
              : Effect.fail(new OrchestratorMcpFailure({ code, message: "no" }));
          }),
      },
    });
    const kept = Effect.map(store.read, (all) => all.map((each) => each.requestId));
    yield* send;
    expect(sent).toEqual([]);
    expect(yield* kept).toHaveLength(3);

    answer = { type: "known", prompts: { ...PROMPTS, cards: [] } as never };
    yield* send;
    expect(sent[0]).toEqual([
      parent,
      "t3_pending_request",
      box,
      { action: "respond", threadId: child, requestId: "step_1", withdraw: "the task is done" },
    ]);
    // Taken, and refused for good (no longer there): both end. Only a passing failure is tried again.
    expect(yield* kept).toEqual(["step_3"]);
    yield* TestClock.adjust("8 days");
    yield* send;
    expect(sent).toHaveLength(3);
    expect(yield* kept).toEqual([]);
  }).pipe(
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-linked-cards-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  ),
);
