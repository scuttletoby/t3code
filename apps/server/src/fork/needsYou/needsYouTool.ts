/**
 * Fork (issues 808, 3377): `needs_you_step` puts one card before the owner, a step only a person can
 * take or a command a guard refused, by the one rule in ownerAsk.ts. In no tool group: all keep it.
 */
import { OrchestratorMcpFailure, type OrchestrationV2ThreadShell } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Random from "effect/Random";
import * as Schema from "effect/Schema";

import { callingThread } from "../../mcp/toolkits/waits/callingThread.ts";
import type * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { askForRefused } from "../guardApprovals/guardApprovals.ts";
import { makeGuardApprovalsStore } from "../guardApprovals/guardApprovalsStore.ts";
import { makeNeedsYouStore } from "./needsYouStore.ts";
import { ownStep, recordStep, settleStep, type StepRecord } from "./needsYouSteps.ts";
import { ASK_BLOCKS, checkAsk, type OwnerAsk } from "./ownerAsk.ts";

/** Bound each input before validating the title, reason, link and code. */
const INPUT_MAX = 4_000;
const BoundedText = Schema.String.check(Schema.isMaxLength(INPUT_MAX));

export const NeedsYouStepToolInput = Schema.Struct({
  step: Schema.optionalKey(BoundedText),
  link: Schema.optionalKey(BoundedText),
  code: Schema.optionalKey(BoundedText),
  blocks: Schema.optionalKey(
    Schema.Literals(ASK_BLOCKS).annotate({
      description: "What stops without it. more: other work too (a sign-in, PIN).",
    }),
  ),
  why: Schema.optionalKey(BoundedText.annotate({ description: "The work that stops." })),
  until: Schema.optionalKey(BoundedText.annotate({ description: "What makes it unnecessary." })),
  request: Schema.optionalKey(BoundedText.annotate({ description: "A guard's refused request." })),
  tried: Schema.optionalKey(BoundedText.annotate({ description: "With request: other ways." })),
  id: Schema.optionalKey(BoundedText),
  withdraw: Schema.optionalKey(Schema.Boolean),
});
export type NeedsYouStepToolInput = typeof NeedsYouStepToolInput.Type;

export const NeedsYouStepToolResult = Schema.Struct({
  state: Schema.Literals(["recorded", "open", "done", "withdrawn", "unknown", "refused"]),
  id: Schema.NullOr(Schema.String),
  refused: Schema.NullOr(Schema.String),
  next: Schema.String,
});
export type NeedsYouStepToolResult = typeof NeedsYouStepToolResult.Type;

const STILL_WANTED =
  "If you finish still needing it, name its id in your last message; else T3 may close the card.";
const AFTER_RECORD = `It is on Waiting on you and in this chat. Do not wait for it: go on with other work, or end the turn, and check later with \`id\`. ${STILL_WANTED}`;
const AFTER_ASK = `The owner sees it with Allow and Decline. Do not retry, wait or poll: T3 wakes this thread on the answer, and then exactly the same call passes once. ${STILL_WANTED}`;

const refused = (reason: string, id: string | null = null): NeedsYouStepToolResult => ({
  state: "refused",
  id,
  refused: reason,
  next: `Nothing was recorded: ${reason}. Run what you can yourself. Use a short title, link and code for the remaining action.`,
});

const open = (state: "recorded" | "open", id: string, next: string): NeedsYouStepToolResult => ({
  state,
  id,
  refused: null,
  next,
});

/** An id read that could not read the steps: it changed nothing, and a later read may work. */
const unreadable = (reason: string, id: string): NeedsYouStepToolResult => ({
  state: "refused",
  id,
  refused: reason,
  next: `The step's state could not be read: ${reason}. Its record, if any, is unchanged; read it again later.`,
});

const unknown = (id: string): NeedsYouStepToolResult => ({
  state: "unknown",
  id,
  refused: null,
  next: "This thread recorded no step with that id (or it was settled over a week ago).",
});

const stateOf = (record: StepRecord): NeedsYouStepToolResult => ({
  state: record.state,
  id: record.id,
  refused: null,
  next:
    record.state === "open"
      ? "Still open: the owner has not marked it done. Do not ask again; check later."
      : record.state === "done"
        ? "The owner marked it done: try again what needed it."
        : "It was withdrawn: it no longer shows to the owner.",
});

/** A step's id: not a secret (a thread reads only its own steps; Done needs a person's session). */
const newId = Effect.gen(function* () {
  let hex = "";
  for (let part = 0; part < 4; part++) {
    hex += (yield* Random.nextIntBetween(0, 0xffff)).toString(16).padStart(4, "0");
  }
  return `step_${hex}`;
});

const hasParent = (caller: OrchestrationV2ThreadShell) =>
  caller.delegatedFrom != null ||
  (caller.lineage.relationshipToParent === "subagent" && caller.lineage.parentThreadId !== null);

/**
 * Whether the calling run is a task's that was cancelled meanwhile: nothing waits for its asks. A
 * run a person started in that thread later is not the task's. Unread: it may still wait.
 */
const taskCancelled = (
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
  caller: OrchestrationV2ThreadShell,
) => {
  const parentId = caller.lineage.parentThreadId;
  if (caller.lineage.relationshipToParent !== "subagent" || parentId === null)
    return Effect.succeed(false);
  return Effect.gen(function* () {
    const { subagents } = yield* threads.getThreadRecords(parentId, ["subagents"], {
      subagentChildThreadIds: [caller.id],
    });
    const cancelled = subagents.filter(
      (task) => task.childThreadId === caller.id && task.status === "cancelled",
    );
    if (cancelled.length === 0) return false;
    const { runs } = yield* threads.getThreadRecords(caller.id, ["runs"], {
      runStatuses: ["running"],
    });
    const now = runs.findLast((run) => run.status === "running");
    return cancelled.some((task) => task.id === now?.delegatedTaskId);
  }).pipe(Effect.catchCause(() => Effect.succeed(false)));
};

/** `needs_you_step` for the calling thread. */
export const needsYouStepCall = Effect.fn("needsYouStep.call")(function* (
  input: NeedsYouStepToolInput,
) {
  const { caller, threads } = yield* callingThread(
    "needs_you_step records a step for the calling thread. This MCP client is not running inside a T3 thread.",
  );
  const hasStep = input.step !== undefined;
  const hasId = input.id !== undefined;
  if (hasStep === hasId) {
    return yield* new OrchestratorMcpFailure({
      code: "invalid_request",
      message: "Give either `step` (to record one) or `id` (to read or withdraw one), not both.",
    });
  }
  if (input.withdraw === true && !hasId) {
    return yield* new OrchestratorMcpFailure({
      code: "invalid_request",
      message: "`withdraw` needs the `id` of a step this thread recorded.",
    });
  }
  const store = yield* makeNeedsYouStore;
  const now = yield* Clock.currentTimeMillis;
  const threadId = caller.id;

  if (input.id !== undefined) {
    const id = input.id;
    if (input.withdraw !== true) {
      const loaded = yield* store.read;
      if (!loaded.ok) return unreadable(loaded.issue, id);
      const record = ownStep(loaded.records, { id, threadId, now });
      return record === null ? unknown(id) : stateOf(record);
    }
    return yield* store
      .update((records) => {
        const settled = settleStep(records, { id, by: { kind: "thread", threadId }, now });
        return settled.type === "settled"
          ? { records: settled.records, answer: stateOf(settled.record) }
          : {
              records: null,
              answer: settled.type === "unknown" ? unknown(id) : stateOf(settled.record),
            };
      })
      .pipe(Effect.catch((reason) => Effect.succeed(refused(reason, id))));
  }

  const checked = checkAsk({ ...input, needsTried: input.request !== undefined });
  if (checked.type === "refused") return refused(checked.reason);
  const over = checked.type === "ask" && (yield* taskCancelled(threads, caller));
  const ask: OwnerAsk | null = checked.type === "ask" && !over ? checked.ask : null;

  if (input.request !== undefined && ask !== null) {
    const id = input.request;
    return yield* askForRefused(yield* makeGuardApprovalsStore, { id, threadId, ask, now }).pipe(
      Effect.map((answer) => {
        switch (answer) {
          case "asked":
            return open("recorded", id, AFTER_ASK);
          case "already":
            return open("open", id, `The owner already sees this request. ${AFTER_ASK}`);
          case "decided":
            return refused("the owner already answered this request", id);
          case "full":
            return refused("this thread already has 5 such requests open; take one back first", id);
          case "unknown":
            return refused("no guard refused this thread a command under that request", id);
        }
      }),
      Effect.catch((reason) => Effect.succeed(refused(reason, id))),
    );
  }

  const noCard = over
    ? "the task it is for was cancelled, so nothing waits for it"
    : "it blocks nothing, so the owner does not get a card for it";
  if (ask === null && !hasParent(caller))
    return {
      ...refused(noCard),
      next: `Not shown to the owner: ${noCard}. If it is worth saying, put it in your own reply.`,
    };
  const step = input.step ?? "";
  const id = yield* newId;
  return yield* store
    .update((records) => {
      const result = recordStep(records, {
        threadId,
        step,
        ...(input.link === undefined ? {} : { link: input.link }),
        ...(input.code === undefined ? {} : { code: input.code }),
        why: input.why ?? "",
        ask,
        now,
        newId: id,
      });
      if (result.type === "refused") return { records: null, answer: refused(result.reason) };
      const written = result.type === "recorded" ? result.records : null;
      if (ask === null)
        return {
          records: written,
          answer: {
            ...refused(noCard),
            next: `Not shown to the owner: ${noCard}. T3 gives its text to the thread that started you. Go on without it.`,
          },
        };
      return {
        records: written,
        answer:
          written === null
            ? open(
                "open",
                result.record.id,
                `This thread already recorded this step and it is still open. ${AFTER_RECORD}`,
              )
            : open("recorded", result.record.id, AFTER_RECORD),
      };
    })
    .pipe(Effect.catch((reason) => Effect.succeed(refused(reason))));
});
