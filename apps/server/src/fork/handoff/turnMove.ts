/**
 * Fork: a long turn that fills its context moves to a fresh session, queued behind the turn before
 * it ends: a parent then never takes the notes for the result (docs/fork/handoff.md). Pure.
 */
import type { OrchestrationV2Run, OrchestrationV2TurnItem, ThreadId } from "@t3tools/contracts";

import {
  HANDOFF_AGENT_MARKER,
  HANDOFF_NOTES_ASKED_KB,
  HANDOFF_T3_ADDS,
  type HandoffAgentResult,
  handoffAgentReply,
  handoffWriteStopped,
  handoffWriteTakenBack,
} from "./handoffAgent.ts";
import {
  type HandoffRecords,
  type HandoffWriteChain,
  parseHandoffMessageId,
  recordsAtRunEnd,
  restartChain,
} from "./handoffFacts.ts";

/**
 * Calls that still run past the full line: they hand the turn's result over, so refusing them would
 * pay for a fresh session to say what is ready now.
 */
const ENDS_THE_WORK = new Set(["mcp__t3-code__t3_submit_output"]);
export const endsTheWork = (toolName: string) => ENDS_THE_WORK.has(toolName);

/**
 * The refusal of a moved turn's tool calls. It says who refuses and gives the numbers: an agent that
 * only reads "almost full" counts far fewer tokens than its model's window, doubts it and tries
 * again. `instructions`: the setting's own, for the notes.
 */
export function turnMoveRefusal(
  instructions: string,
  size: { readonly usedTokens: number; readonly compactAt: number },
): string {
  const thousands = (tokens: number) => `${Math.round(tokens / 1000)}K`;
  return [
    `T3 Code, the app that runs this session, did not run this call and runs no other call in it: a retry gets the same answer. The session holds ${thousands(size.usedTokens)} tokens and is set to compact at ${thousands(size.compactAt)}, which can be far under the model's own window. In place of that compaction T3 has queued a fresh session in this same thread. It has the request word for word and finishes it, so nothing is lost by stopping here.`,
    "End the turn now, with your notes as the reply. They go to that fresh session, not to a person, so leave the answer itself to it. Write what it cannot know: what you did and found so far, also what belongs in the final answer; what you were in the middle of (files changed, commands that ran and how they ended, this call that did not run); decisions and their reasons; promises not kept yet; the next step. Facts, not a story.",
    ...(instructions.trim() === "" ? [] : [instructions.trim()]),
    HANDOFF_T3_ADDS,
    // The kit's `bg-guard` knows a moved turn by this line in a refused call (fork-kit/agent-guards).
    `Start the reply with this line, alone: ${HANDOFF_AGENT_MARKER}`,
    `Keep it under ${HANDOFF_NOTES_ASKED_KB} KB.`,
  ].join("\n\n");
}

/**
 * The records as the handoff finds them when it moves the running turn: at its end, without the
 * calls it has open now, which end with it. Background work stays: a command is on the session's own
 * list, an agent only among the turn's items, and a fresh session would cut it off.
 */
export const recordsAtTurnMove = <Records extends Pick<HandoffRecords, "runs" | "turnItems">>(
  records: Records,
  runId: string,
): Records => ({
  ...recordsAtRunEnd(records, runId),
  turnItems: records.turnItems.filter((item) => item.runId !== runId || item.type === "subagent"),
});

/**
 * Nobody wants the notes of this chain any more. A message that joined a moved turn was part of its
 * request, which the fresh session carries on, so only a stop takes that one back.
 */
export const handoffChainTakenBack = (
  { write, chain }: HandoffWriteChain,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
) => (write.turn ? handoffWriteStopped(items) : handoffWriteTakenBack(chain[0]!, items));

/**
 * The notes in a moved turn that ended. One that did not complete sends nothing: its failure is the
 * turn's own. `told`: a call of it was refused, so a reply without the marker is no finished answer
 * and the fresh session still goes, with the conversation; else the reply stands as it is.
 */
export function movedTurnReply(
  run: Pick<OrchestrationV2Run, "status" | "userMessageId">,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
  told: boolean,
): HandoffAgentResult {
  if (run.status !== "completed") {
    return { ok: false, reason: `the turn ended ${run.status}`, noHandoff: true };
  }
  const reply = handoffAgentReply(
    run,
    items.filter((item) => item.type !== "user_message"),
  );
  return reply.ok || "noHandoff" in reply || told
    ? reply
    : { ...reply, reason: `${reply.reason}, and no call of it was refused`, noHandoff: true };
}

/**
 * The runs that hold the request a moved run works on, oldest first: itself, what it continues after
 * a restart or a usage limit, and, where it was itself moved here, the runs before it.
 */
export function movedRequestRuns(
  threadId: ThreadId,
  run: OrchestrationV2Run,
  runs: ReadonlyArray<OrchestrationV2Run>,
): ReadonlyArray<OrchestrationV2Run> {
  const found: Array<OrchestrationV2Run> = [];
  for (let current: OrchestrationV2Run | undefined = run; current !== undefined;) {
    const chain: ReadonlyArray<OrchestrationV2Run> = restartChain(current, runs) ?? [current];
    if (chain.some((member) => found.includes(member))) break;
    found.unshift(...chain);
    const first = chain[0]!;
    const handoff = parseHandoffMessageId(threadId, first.userMessageId);
    const before: string | undefined =
      handoff?.turn === true
        ? handoff.runId
        : (first.usageLimitContinuationOfRunId ?? first.manualContinuationOfRunId);
    current = runs.find((candidate) => candidate.id === before);
  }
  return found;
}

/** One message of the request: cut past this, the rest is in the thread. */
const REQUEST_MESSAGE_CHARS = 12_000;
/** The first message asks; of later ones the newest count most. */
const REQUEST_LATER_MESSAGES = 4;

/** The request's own messages, in order: what T3 wrote to continue or move it is left out. */
export function movedRequestMessages(
  threadId: ThreadId,
  from: ReadonlyArray<OrchestrationV2Run>,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
): ReadonlyArray<string> {
  const position = new Map(from.map((run, index) => [run.id as string, index]));
  const byT3 = new Set<string>(
    from.flatMap((run) =>
      run.restartContinuationOfRunId !== undefined ||
      run.usageLimitContinuationOfRunId !== undefined ||
      run.manualContinuationOfRunId !== undefined ||
      parseHandoffMessageId(threadId, run.userMessageId)?.turn === true
        ? [run.userMessageId]
        : [],
    ),
  );
  const texts = items
    .flatMap((item) => {
      const at = item.runId === null ? undefined : position.get(item.runId);
      return at !== undefined && item.type === "user_message" && !byT3.has(item.messageId)
        ? [{ at, item }]
        : [];
    })
    .toSorted((left, right) => left.at - right.at || left.item.ordinal - right.item.ordinal)
    .map(({ item }) => {
      const cut = item.text.length > REQUEST_MESSAGE_CHARS;
      const more = [
        ...(cut ? ["cut here: the rest is in this thread"] : []),
        ...(item.attachments.length > 0 ? [`${item.attachments.length} attached, not shown`] : []),
      ];
      const text = cut ? item.text.slice(0, REQUEST_MESSAGE_CHARS) : item.text;
      return more.length === 0 ? text : `${text}\n[${more.join("; ")}: t3_thread_read]`;
    });
  return texts.length <= REQUEST_LATER_MESSAGES + 1
    ? texts
    : [texts[0]!, ...texts.slice(-REQUEST_LATER_MESSAGES)];
}
