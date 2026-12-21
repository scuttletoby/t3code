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
  /\b(?:waiting (?:on|for) (?:you|your|the (?:owner|user))\b|needs? (?:you|your|the owner|the user|owner|user)\b|(?:the )?(?:owner|user) (?:must|needs to|has to)\b|over to you\b)/gi;
/** A "no"/"not" before the ask in the same sentence: "nothing needs you". */
const NEGATED = /\b(?:no|not|nothing|none|never|without)\b|n't\b/i;
/** A conditional or descriptive clause before the ask: "when a task is waiting on you". */
const SUBORDINATE = /\b(?:when|if|whether|where|whenever)\b/i;
/** Markdown table separator row: `--- | ---` or `| :---: | --- |`. */
const TABLE_SEPARATOR = /^\|?[\s:-]+\|[\s|:-]*$/;
/** Unquoted references to the "Waiting on you" UI surface rather than an ask. */
const WAITING_ON_YOU = /^waiting on you$/i;
const FEATURE_BEFORE =
  /(?:^|[\s([\u2014\u2013-])(?:the|on|in|from|to|under|of|called|named|titled)\s+[*_]*$/i;
const FEATURE_AFTER =
  /^[*_]*\s+(?:page|list|view|panel|tab|card|banner|badge|index|section|screen|steps?|drawer|menu|bar|header|route|queue)\b/i;

const SENTENCE_BREAK = /(?:\. |; )/g;
const CLAUSE_BREAK = /(?:\. |; |, |: | - |[\u2014\u2013])/g;

const afterLast = (text: string, pattern: RegExp): string => {
  let start = 0;
  for (const match of text.matchAll(pattern)) {
    start = match.index + match[0].length;
  }
  return text.slice(start);
};

/**
 * Removes inline spans that name or quote other things rather than asking the owner:
 * inline code, quoted strings, markdown links, and parenthesised text.
 */
const stripNonAskSpans = (line: string): string => {
  let cleaned = line
    .replace(/(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)/g, " ")
    .replace(/"(?:\\.|[^"\\\n])*"|“[^”\n]*”|(?<!\w)'[^'\n]*'(?!\w)|(?<!\w)‘[^’\n]*’(?!\w)/g, " ")
    .replace(/\[[^\]\n]*\]\([^)\n]*\)/g, " ");
  let previous: string;
  do {
    previous = cleaned;
    cleaned = cleaned.replace(/\([^()\n]*\)/g, " ");
  } while (cleaned !== previous);
  return cleaned;
};

const isFeatureReference = (cleaned: string, match: RegExpExecArray): boolean =>
  WAITING_ON_YOU.test(match[0]) &&
  (FEATURE_BEFORE.test(cleaned.slice(0, match.index)) ||
    FEATURE_AFTER.test(cleaned.slice(match.index + match[0].length)));

const isClosingFence = (line: string, fence: string): boolean =>
  line.startsWith(fence) &&
  Array.from(line.slice(fence.length)).every((ch) => ch === fence[0] || ch === " " || ch === "\t");

/**
 * The first line of `text` that asks the person, or `null`. A `NEED:` line goes to the parent,
 * which decides; code blocks, quotes, inline code, quoted/parenthesised spans, table rows, and
 * descriptive/feature references are not the child's own ask.
 */
export const ownerAskLine = (text: string): string | null => {
  const lines = text.split("\n");
  let fence: string | null = null;
  let inTable = false;
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index]!.trim();
    if (fence !== null) {
      if (isClosingFence(line, fence)) fence = null;
      continue;
    }
    const openFence = /^(`{3,})(?!.*`)|^(~{3,})/.exec(line);
    if (openFence !== null) {
      fence = openFence[1] ?? openFence[2]!;
      continue;
    }
    if (line.startsWith("|")) continue;
    if (inTable) {
      if (line.includes("|")) continue;
      inTable = false;
    } else if (
      line.includes("|") &&
      index + 1 < lines.length &&
      TABLE_SEPARATOR.test(lines[index + 1]!.trim())
    ) {
      inTable = true;
      continue;
    }
    if (line.startsWith(">") || /^[-*\s]*\**NEED\b/.test(line)) continue;
    const cleaned = stripNonAskSpans(line);
    for (const match of cleaned.matchAll(ASK)) {
      if (isFeatureReference(cleaned, match)) continue;
      const before = cleaned.slice(0, match.index);
      if (NEGATED.test(afterLast(before, SENTENCE_BREAK))) continue;
      if (SUBORDINATE.test(afterLast(before, CLAUSE_BREAK))) continue;
      return line;
    }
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
