/**
 * Fork (seamless prompts, issue 808 row 7): the `needs_you_step` tool's schemas and handler (waits
 * toolkit; in no group, as `request_secret`, so every profile keeps it). The calling thread records
 * a step only a person at this machine can take, reads its state, or withdraws it. The rules are in
 * needsYouSteps.ts; a person marks a step done on the "Waiting on you" page (needsYouRoutes.ts).
 */
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Random from "effect/Random";
import * as Schema from "effect/Schema";

import { callingThread } from "../../mcp/toolkits/waits/callingThread.ts";
import { makeNeedsYouStore } from "./needsYouStore.ts";
import { ownStep, recordStep, settleStep, type StepRecord } from "./needsYouSteps.ts";

/** Bounds a huge payload before it is read; what is stored is folded to one shorter line. */
const INPUT_MAX = 4_000;
const BoundedText = Schema.String.check(Schema.isMaxLength(INPUT_MAX));

export const NeedsYouStepToolInput = Schema.Struct({
  step: Schema.optionalKey(BoundedText.annotate({ description: "The exact step to take." })),
  why: Schema.optionalKey(BoundedText.annotate({ description: "Why it is needed." })),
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

const AFTER_RECORD =
  "The owner sees it on Waiting on you, and as a card in the orchestrator thread your chain leads to, as needing them at this machine. Do not wait for it: go on with other work, or end the turn, and check later with `id`.";

const refused = (reason: string, id: string | null = null): NeedsYouStepToolResult => ({
  state: "refused",
  id,
  refused: reason,
  next: `Nothing was recorded: ${reason}. Do not retry the same call; tell the person in your reply instead.`,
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

/** `needs_you_step` for the calling thread. */
export const needsYouStepCall = Effect.fn("needsYouStep.call")(function* (
  input: NeedsYouStepToolInput,
) {
  const { caller } = yield* callingThread(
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

  const step = input.step ?? "";
  const id = yield* newId;
  return yield* store
    .update((records) => {
      const result = recordStep(records, {
        threadId,
        step,
        why: input.why ?? "",
        now,
        newId: id,
      });
      switch (result.type) {
        case "refused":
          return { records: null, answer: refused(result.reason) };
        case "already":
          return {
            records: null,
            answer: {
              state: "open",
              id: result.record.id,
              refused: null,
              next: `This thread already recorded this step and it is still open. ${AFTER_RECORD}`,
            } satisfies NeedsYouStepToolResult,
          };
        case "recorded":
          return {
            records: result.records,
            answer: {
              state: "recorded",
              id: result.record.id,
              refused: null,
              next: AFTER_RECORD,
            } satisfies NeedsYouStepToolResult,
          };
      }
    })
    .pipe(Effect.catch((reason) => Effect.succeed(refused(reason))));
});
