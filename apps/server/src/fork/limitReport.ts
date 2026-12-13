/**
 * Fork: a delegated task that stops on a usage limit is reported to its parent once per account
 * and reset window; later stops there before that reset stay quiet. Any other outcome is
 * delivered as today. Pure: the caller keeps the records and wires the plan into delivery.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the record id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import * as DateTime from "effect/DateTime";

import type {
  NodeId,
  OrchestrationV2Subagent,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";

/** How long a stop with no usable reset time keeps later stops on its account quiet. */
export const UNKNOWN_RESET_QUIET_MS = 60 * 60 * 1000;

/**
 * Reset times one account gives for one window differ by a few seconds between runs; a stop whose
 * reset is at most this much later than the told one is the same window.
 */
export const SAME_RESET_SLACK_MS = 5 * 60 * 1000;

/** The parent's task that stopped, as the parent's thread records it. */
export type LimitStopTask = Pick<
  OrchestrationV2Subagent,
  "id" | "threadId" | "title" | "providerInstanceId"
>;

export interface LimitStop {
  readonly task: LimitStopTask;
  /**
   * The account the task ran on, one key per login: two instances signed in to one account share
   * its limits, so they give one key (the caller reads it as the usage pacer does).
   */
  readonly accountKey: string;
  /** The failure of the task's last run; null when it ended without one. */
  readonly failure: { readonly class: string; readonly resetAt: string | null } | null;
  /** When the run ended (ISO). */
  readonly stoppedAt: string;
}

/** What one parent was told about one account, until its window ends. */
export interface LimitReportRecord {
  /** One id per parent, account and told window: a replayed stop finds the same record. */
  readonly id: string;
  readonly parentThreadId: ThreadId;
  readonly accountKey: string;
  /** The instance of the reported task, for the line. */
  readonly instanceId: ProviderInstanceId;
  /** Until when later stops on the account stay quiet (ISO). */
  readonly quietUntil: string;
  /** True when `quietUntil` is the account's reset time, false when it is the fallback hold. */
  readonly resetKnown: boolean;
  readonly reportedAt: string;
  readonly reportedTaskId: NodeId;
  /** Tasks that stopped on the account after the report, in order; the parent was not woken. */
  readonly quietTaskIds: ReadonlyArray<NodeId>;
}

export type LimitReportPlan =
  /** Not a usage-limit stop: delivered as upstream delivers it. */
  | { readonly kind: "deliver" }
  /**
   * The first stop on this account in this window: the parent gets `text`, the record is kept.
   * `ended` are older no-reset holds cut to end at the reset now told; the caller writes them too,
   * so once that window ends the next stop reports.
   */
  | {
      readonly kind: "report";
      readonly record: LimitReportRecord;
      readonly text: string;
      readonly ended: ReadonlyArray<LimitReportRecord>;
    }
  /**
   * Told already in this window: no wake for the parent. `record` lists the task; it is the
   * unchanged record when the stop was seen before (a replay), so nothing new needs writing.
   */
  | {
      readonly kind: "quiet";
      readonly record: LimitReportRecord;
      readonly changed: boolean;
    };

const millis = (iso: string | null | undefined): number | null => {
  if (iso == null) return null;
  const value = Date.parse(iso);
  return Number.isFinite(value) ? value : null;
};

const recordId = (parentThreadId: ThreadId, accountKey: string, quietUntil: string) =>
  NodeCrypto.createHash("sha256")
    .update(JSON.stringify(["limit-report", parentThreadId, accountKey, quietUntil]))
    .digest("hex")
    .slice(0, 24);

/**
 * A usable reset: a time after the stop (after `nowMs` when the stop time does not parse). An
 * earlier one belongs to the window before.
 */
const usableReset = (stop: LimitStop, nowMs: number): number | null => {
  const reset = millis(stop.failure?.resetAt);
  const stopped = millis(stop.stoppedAt) ?? nowMs;
  return reset !== null && reset > stopped ? reset : null;
};

const seenIn = (record: LimitReportRecord, taskId: NodeId) =>
  record.reportedTaskId === taskId || record.quietTaskIds.includes(taskId);

/** The records that still keep stops quiet at `nowMs`; the rest can be dropped. */
export function openLimitReports(
  records: ReadonlyArray<LimitReportRecord>,
  nowMs: number,
): ReadonlyArray<LimitReportRecord> {
  return records.filter((record) => (millis(record.quietUntil) ?? -Infinity) > nowMs);
}

const taskLabel = (task: LimitStopTask) =>
  task.title !== null && task.title.trim() !== "" ? `"${task.title.trim()}" (${task.id})` : task.id;

/** The one line the parent reads for a new record. */
export function limitReportText(record: LimitReportRecord, task: LimitStopTask): string {
  const until = record.resetKnown ? `until ${record.quietUntil}` : "with no reset time given";
  const later = record.resetKnown
    ? "before then"
    : `in the next ${Math.round(UNKNOWN_RESET_QUIET_MS / 60_000)} minutes`;
  return (
    `Account ${record.instanceId} is out of usage ${until}: task ${taskLabel(task)} stopped there. ` +
    `Other tasks of this thread that stop on this account ${later} are not reported again; ` +
    `task_status lists them.`
  );
}

/**
 * The plan for one stopped task of `stop.task.threadId`, given that parent's records (any parent's
 * may be passed; others are ignored) at `nowMs`.
 */
export function planLimitReport(input: {
  readonly stop: LimitStop;
  readonly records: ReadonlyArray<LimitReportRecord>;
  readonly nowMs: number;
}): LimitReportPlan {
  const { stop } = input;
  if (stop.failure?.class !== "usage_limit") return { kind: "deliver" };
  const parentThreadId = stop.task.threadId;
  const reset = usableReset(stop, input.nowMs);
  const open = openLimitReports(input.records, input.nowMs).filter(
    (record) => record.parentThreadId === parentThreadId && record.accountKey === stop.accountKey,
  );
  // The window the parent reads now: a told reset time over the no-reset hold (once the parent
  // knows the reset, the hold is no longer what later stops are compared to), then the latest.
  const told = open.toSorted(
    (left, right) =>
      Number(right.resetKnown) - Number(left.resetKnown) ||
      (millis(right.quietUntil) ?? 0) - (millis(left.quietUntil) ?? 0),
  )[0];
  if (told !== undefined) {
    // A replay of a stop already in another open record (say the no-reset hold) is quiet too.
    const seenElsewhere = open.find((record) => seenIn(record, stop.task.id));
    const seen = seenIn(told, stop.task.id);
    // A known reset later than the told window is news (a longer window ran out, say weekly).
    const later =
      reset !== null &&
      (!told.resetKnown || reset > (millis(told.quietUntil) ?? 0) + SAME_RESET_SLACK_MS);
    if (seen && !later) return { kind: "quiet", record: told, changed: false };
    if (seenElsewhere !== undefined && !later) {
      return { kind: "quiet", record: seenElsewhere, changed: false };
    }
    if (!later) {
      return {
        kind: "quiet",
        record: { ...told, quietTaskIds: [...told.quietTaskIds, stop.task.id] },
        changed: true,
      };
    }
  }
  const stoppedMs = millis(stop.stoppedAt) ?? input.nowMs;
  const quietUntil = DateTime.formatIso(
    DateTime.makeUnsafe(reset ?? stoppedMs + UNKNOWN_RESET_QUIET_MS),
  );
  const record: LimitReportRecord = {
    id: recordId(parentThreadId, stop.accountKey, quietUntil),
    parentThreadId,
    accountKey: stop.accountKey,
    instanceId: stop.task.providerInstanceId,
    quietUntil,
    resetKnown: reset !== null,
    reportedAt: stop.stoppedAt,
    reportedTaskId: stop.task.id,
    quietTaskIds: [],
  };
  // A known reset told now is the window the parent reads: an older hold past it ends there.
  const ended =
    reset === null
      ? []
      : open
          .filter((hold) => !hold.resetKnown && (millis(hold.quietUntil) ?? 0) > reset)
          .map((hold) => ({ ...hold, quietUntil }));
  return { kind: "report", record, text: limitReportText(record, stop.task), ended };
}
