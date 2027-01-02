/**
 * Fork (issues 3364, 3377): the proof that a thread worked on without what it asked the owner for (a
 * refused command, a step), from its items alone. Result delivery (`Orchestrator.ts`) loads this, so
 * it must import no thread service.
 */
import type { OrchestrationV2Run, OrchestrationV2TurnItem } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";

type Item = Pick<OrchestrationV2TurnItem, "type" | "ordinal" | "startedAt">;

/** What was asked, when, and every other way the thread may name it (a step's title, link, code). */
export interface Asked {
  readonly id: string;
  readonly createdAt: number;
  readonly names?: ReadonlyArray<string>;
}

const MODEL_ITEMS = ["reasoning", "assistant_message"] as const;
const WORK_ITEMS = [
  "command_execution",
  "file_change",
  "file_search",
  "web_search",
  "dynamic_tool",
  "subagent",
] as const;
/** After one of these, or in a fresh session (a handoff), the thread may not know the request any more. */
const FORGETS_ITEMS = ["compaction", "handoff"] as const;
export const REQUESTER_ITEMS = [...MODEL_ITEMS, ...WORK_ITEMS, ...FORGETS_ITEMS];

/** T3 tools that only ask, look or wait: a thread that waits for the owner uses them too. */
const WAITING_TOOL =
  /(?:^|[^a-z])(?:needs_you_step|t3_pending_request|t3_background_wait|wait_for|wait_list|wait_cancel|request_secret|task_status|task_list)$/;

const isOneOf = (types: ReadonlyArray<string>, item: Item) => types.includes(item.type);
const isWork = (item: OrchestrationV2TurnItem) =>
  isOneOf(WORK_ITEMS, item) &&
  !(item.type === "dynamic_tool" && item.toolName !== null && WAITING_TOOL.test(item.toolName));

/**
 * The helper read the answer to its ask (it thought or wrote after it), then used a tool again. Calls
 * of the same batch start with no such item between, so they prove nothing. A last message that names
 * the request says the helper, or who reads its result, still wants the answer.
 */
export const wentOnWithout = (
  items: ReadonlyArray<OrchestrationV2TurnItem>,
  asked: Asked,
  runs: ReadonlyArray<Pick<OrchestrationV2Run, "freshContext" | "requestedAt">>,
): boolean => {
  const inOrder = items.toSorted((a, b) => a.ordinal - b.ordinal);
  const last = inOrder.findLast((item) => item.type === "assistant_message");
  const names = [asked.id, ...(asked.names ?? [])].map((name) => name.toLowerCase());
  if (last?.type === "assistant_message") {
    const text = last.text.replace(/\s+/gu, " ").toLowerCase();
    if (names.some((name) => text.includes(name))) return false;
  }
  const after = (item: Item) =>
    item.startedAt !== null && DateTime.toEpochMillis(item.startedAt) > asked.createdAt;
  const forgot =
    inOrder.some((item) => isOneOf(FORGETS_ITEMS, item) && after(item)) ||
    runs.some(
      (run) =>
        run.freshContext === true && DateTime.toEpochMillis(run.requestedAt) > asked.createdAt,
    );
  if (forgot) return false;
  const read = inOrder.findIndex((item) => isOneOf(MODEL_ITEMS, item) && after(item));
  return read !== -1 && inOrder.slice(read + 1).some((item) => isWork(item) && after(item));
};

const ACTIVE: ReadonlySet<string> = new Set([
  "preparing",
  "queued",
  "starting",
  "running",
  "waiting",
]);

/** No run of the thread is active, and nothing proves it went on: it stopped there. */
export const stoppedFor = (
  items: ReadonlyArray<OrchestrationV2TurnItem>,
  asked: Asked,
  runs: ReadonlyArray<Pick<OrchestrationV2Run, "freshContext" | "requestedAt" | "status">>,
): boolean => !isWorking(runs) && !wentOnWithout(items, asked, runs);

export const isWorking = (runs: ReadonlyArray<Pick<OrchestrationV2Run, "status">>) =>
  runs.some((run) => ACTIVE.has(run.status));
