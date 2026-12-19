/**
 * Fork (issue 2269 S5): a delegated child that asks the person in plain text ("waiting on you",
 * "needs you") instead of recording a needs-you step is caught when its task ends. The ask becomes
 * a needs-you step on the parent thread, so it shows where the owner looks, not only in the
 * child's thread. Docs: docs/fork/changes/app/2269-child-asks-become-needs-you-steps.md.
 */
import type { OrchestrationV2DomainEvent, OrchestrationV2Subagent } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../../serverActivation.ts";
import { isDelegatedTask, isEndedTask } from "../delegatedResults/delegatedResults.ts";
import { makeNeedsYouStore, type StepsChange } from "./needsYouStore.ts";
import { recordStep, type StepRecord } from "./needsYouSteps.ts";

/** Words that ask the person for something. */
const ASK =
  /\b(?:waiting (?:on|for) (?:you|the (?:owner|user))|needs? (?:you|your|the owner|the user|owner|user)\b|(?:the )?(?:owner|user) (?:must|needs to|has to)|over to you)/i;
/** A "no"/"not" before the ask in the same sentence: "nothing needs you". */
const NEGATED = /\b(?:no|not|nothing|none|never|without)\b|n't\b/i;

/**
 * The first line of `text` that asks the person, or `null`. A `NEED:` line goes to the parent,
 * which decides; code blocks and quotes are not the child's own words.
 */
export const ownerAskLine = (text: string): string | null => {
  let inCode = false;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (line.startsWith("```")) {
      inCode = !inCode;
      continue;
    }
    if (inCode || line.startsWith(">") || /^[-*\s]*\**NEED\b/.test(line)) continue;
    const match = ASK.exec(line);
    if (match === null) continue;
    const before = line.slice(0, match.index);
    const sentence = before.slice(Math.max(before.lastIndexOf(". "), before.lastIndexOf("; ")) + 1);
    if (NEGATED.test(sentence)) continue;
    return line;
  }
  return null;
};

/** The step id of a task's ask: one per task, so a repeat of the event adds nothing. */
const childAskStepId = (task: Pick<OrchestrationV2Subagent, "id">) => `step_child_${task.id}`;

type ChildAskOutcome = "none" | "already" | "recorded" | { readonly refused: string };

/** The change that records `task`'s ask on its parent thread, if it has one. */
export const childAskChange = (
  records: ReadonlyArray<StepRecord>,
  task: Pick<OrchestrationV2Subagent, "id" | "threadId" | "title" | "prompt" | "result">,
  now: number,
): StepsChange<ChildAskOutcome> => {
  const line = task.result === null ? null : ownerAskLine(task.result);
  if (line === null) return { records: null, answer: "none" };
  const id = childAskStepId(task);
  // Done or withdrawn counts too: the owner already saw it.
  if (records.some((record) => record.id === id)) return { records: null, answer: "already" };
  const name = (task.title ?? task.prompt).replace(/\s+/g, " ").trim().slice(0, 60);
  const result = recordStep(records, {
    threadId: task.threadId,
    step: `A delegated task asks you: ${line}`,
    why: `Task "${name}" ended with this in its result instead of a needs-you step; its thread has the details.`,
    now,
    newId: id,
  });
  switch (result.type) {
    case "refused":
      return { records: null, answer: { refused: result.reason } };
    case "already":
      return { records: null, answer: "already" };
    case "recorded":
      return { records: result.records, answer: "recorded" };
  }
};

/** The ended delegated task an event carries, if any. */
const endedTask = (event: OrchestrationV2DomainEvent): OrchestrationV2Subagent | null => {
  if (event.type !== "subagent.updated") return null;
  const task = event.payload as OrchestrationV2Subagent;
  return isDelegatedTask(task) && isEndedTask(task) && task.result !== null ? task : null;
};

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const store = yield* makeNeedsYouStore;
    const onEvent = Effect.fnUntraced(function* (event: OrchestrationV2DomainEvent) {
      const task = endedTask(event);
      if (task === null) return;
      const now = yield* Clock.currentTimeMillis;
      const outcome = yield* store
        .update((records) => childAskChange(records, task, now))
        .pipe(Effect.catch((reason) => Effect.succeed<ChildAskOutcome>({ refused: reason })));
      if (typeof outcome === "object") {
        yield* Effect.logWarning("child ask: not recorded", { taskId: task.id, ...outcome });
      }
    });
    yield* forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        onEvent(event).pipe(
          Effect.catchCause((cause) => Effect.logWarning("child ask: check failed", { cause })),
        ),
      ),
    );
  }),
);
