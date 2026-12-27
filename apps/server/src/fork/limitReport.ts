/**
 * Fork: a delegated task that stops on a usage limit is reported to its parent once per account
 * and reset window; later stops there before that reset refer to that report in one line. Every
 * stop still wakes the parent as today: only the text changes. Pure: the caller keeps the records
 * and puts the text into the task's result.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the record id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import * as DateTime from "effect/DateTime";

import type { NodeId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2Subagent } from "@t3tools/contracts/orchestrationV2";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";

/** How long a stop with no usable reset time keeps later stops on its account referring to it. */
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
  /** Until when later stops on the account refer to this report (ISO). The name is the file's. */
  readonly quietUntil: string;
  /** True when `quietUntil` is the account's reset time, false when it is the fallback hold. */
  readonly resetKnown: boolean;
  readonly reportedAt: string;
  readonly reportedTaskId: NodeId;
  /**
   * Tasks an older version kept from waking the parent; read so its files stay valid, never
   * written now (a later stop only refers to the report, so it needs no entry here).
   */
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
   * Told already in this window: the stop wakes the parent with `text`, a line that refers to
   * `record`'s report instead of repeating it. Nothing needs writing.
   */
  | {
      readonly kind: "told";
      readonly record: LimitReportRecord;
      readonly text: string;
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

/** The records whose window is still open at `nowMs`; the rest can be dropped. */
export function openLimitReports(
  records: ReadonlyArray<LimitReportRecord>,
  nowMs: number,
): ReadonlyArray<LimitReportRecord> {
  return records.filter((record) => (millis(record.quietUntil) ?? -Infinity) > nowMs);
}

/** Every line this adds to a result starts so; a result that has one is not changed again. */
export const LIMIT_NOTE_PREFIX = "Limit report: ";

const window = (record: LimitReportRecord) =>
  record.resetKnown ? `until ${record.quietUntil}` : "with no reset time given";

/** The line the first stop on an account in a window adds to its result. */
export function limitReportText(record: LimitReportRecord): string {
  const later = record.resetKnown
    ? "before then"
    : `in the next ${Math.round(UNKNOWN_RESET_QUIET_MS / 60_000)} minutes`;
  return (
    `${LIMIT_NOTE_PREFIX}account ${record.instanceId} is out of usage ${window(record)}. ` +
    `Other tasks of this thread that stop on this account ${later} say so in one line.`
  );
}

/** The line a later stop on that account in that window gives instead of the account's message. */
export function limitReferenceText(record: LimitReportRecord): string {
  return (
    `${LIMIT_NOTE_PREFIX}stopped on account ${record.instanceId}, out of usage ${window(record)} ` +
    `(reported with task ${record.reportedTaskId}).`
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
  // The reported stop planned again (the server stopped before its result was stored, say) gets
  // its report again; its record is unchanged.
  const own = open.find((record) => record.reportedTaskId === stop.task.id);
  if (own !== undefined) {
    return { kind: "report", record: own, text: limitReportText(own), ended: [] };
  }
  // A known reset later than the told window is news (a longer window ran out, say weekly).
  const later =
    told !== undefined &&
    reset !== null &&
    (!told.resetKnown || reset > (millis(told.quietUntil) ?? 0) + SAME_RESET_SLACK_MS);
  if (told !== undefined && !later) {
    return { kind: "told", record: told, text: limitReferenceText(told) };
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
  return { kind: "report", record, text: limitReportText(record), ended };
}
