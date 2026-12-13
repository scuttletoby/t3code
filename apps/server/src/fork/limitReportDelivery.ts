/**
 * Fork (issue 881), `limitReportOnce`: a delegated task that stops on a usage limit of an account its
 * parent was told of in that reset window is marked delivered with no wake (limitReport.ts decides),
 * while another task of the parent still runs, whose end wakes it. Asked by upstream's
 * planDelegatedCompletionDelivery; a missing service or a fault delivers as upstream.
 */
import type {
  NodeId,
  OrchestrationV2Subagent,
  OrchestrationV2ThreadProjection,
  ProviderInstanceId,
  ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import {
  latestExecutedRun,
  latestRootProviderFailure,
} from "@t3tools/shared/orchestrationV2ThreadError";
import { providerAccountIdentity } from "@t3tools/shared/usageLimits";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";
import { ProjectionStoreV2 } from "../orchestration-v2/ProjectionStore.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { type LimitReportRecord, openLimitReports, planLimitReport } from "./limitReport.ts";

/** The records' file name, in the server's state folder. */
export const LIMIT_REPORTS_FILE = "limit-reports.json";

const VERSION = 1;

/**
 * A reported task's delivery states once upstream stored its plan: the parent hears it (a wake,
 * or its blocking wait). Any other state means the report never landed, so its record is ignored.
 */
const REPORT_LANDED: ReadonlySet<string> = new Set([
  "claimed",
  "pending",
  "delivered",
  "acknowledged",
]);

/** A running task's delivery states whose end still plans a wake: none yet, or held `pending`. */
const WAKE_STILL_DUE: ReadonlySet<string> = new Set(["none", "pending"]);

/** What upstream's `planDelegatedCompletionDelivery` gets; only these fields are read. */
export interface LimitQuietInput {
  readonly parentProjection: Pick<OrchestrationV2ThreadProjection, "thread">;
  readonly task: OrchestrationV2Subagent;
  readonly updatedTask: OrchestrationV2Subagent;
  readonly now: DateTime.Utc;
}

/** The plan upstream's early returns give: the task settled, no parent run, no message, no offer. */
export interface LimitQuietPlan {
  readonly task: OrchestrationV2Subagent;
  readonly parentRun: undefined;
  readonly message: undefined;
  readonly offer: false;
}

export interface LimitReportDelivery {
  /**
   * The plan for a task the parent was already told of (its account, in that window): marked
   * delivered, no wake. `undefined` for every other stop, which upstream then delivers.
   */
  readonly quietPlan: (input: LimitQuietInput) => Effect.Effect<LimitQuietPlan | undefined>;
}

const off: LimitReportDelivery = { quietPlan: () => Effect.undefined };

const isObject = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isRecord = (value: unknown): value is LimitReportRecord =>
  isObject(value) &&
  typeof value.id === "string" &&
  typeof value.parentThreadId === "string" &&
  typeof value.accountKey === "string" &&
  typeof value.instanceId === "string" &&
  typeof value.quietUntil === "string" &&
  typeof value.resetKnown === "boolean" &&
  typeof value.reportedAt === "string" &&
  typeof value.reportedTaskId === "string" &&
  Array.isArray(value.quietTaskIds) &&
  value.quietTaskIds.every((id) => typeof id === "string");

/** Why the file's records are not used; `keep`: leave the file as it is (never overwrite it). */
interface Unread {
  readonly issue: string;
  readonly keep: boolean;
}

const isUnread = (read: ReadonlyArray<LimitReportRecord> | Unread): read is Unread =>
  !Array.isArray(read);

/** The file's records. A broken file is replaced; a newer version's file is kept for its server. */
const decodeRecords = (text: string): ReadonlyArray<LimitReportRecord> | Unread => {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { issue: "it is not JSON", keep: false };
  }
  if (isObject(value) && typeof value.version === "number" && value.version > VERSION) {
    return { issue: `it is a version ${value.version} file`, keep: true };
  }
  if (!isObject(value) || value.version !== VERSION || !Array.isArray(value.records)) {
    return { issue: `it is not a version ${VERSION} record`, keep: false };
  }
  // A bad entry drops alone: the next stop on its account reports again.
  return value.records.filter(isRecord);
};

const encodeRecords = (records: ReadonlyArray<LimitReportRecord>): string =>
  `${JSON.stringify({ version: VERSION, records }, null, 2)}\n`;

/**
 * The account the run used, one key per login as the usage pacer counts it (two instances signed
 * in to one account share its limits). An instance whose login is not known is its own account.
 */
export const limitAccountKey = (
  providers: ReadonlyArray<ServerProvider>,
  instanceId: ProviderInstanceId,
): string => {
  const provider = providers.find((candidate) => candidate.instanceId === instanceId);
  const identity = provider === undefined ? null : providerAccountIdentity(provider);
  if (identity === null) return `instance:${instanceId}`;
  return identity.workspaceId === undefined
    ? `login:${identity.base}`
    : `login:${identity.base}:${identity.workspaceId}`;
};

const locks = new Map<string, Semaphore.Semaphore>();
const lockFor = (filePath: string) => {
  const found = locks.get(filePath);
  if (found !== undefined) return found;
  const made = Semaphore.makeUnsafe(1);
  locks.set(filePath, made);
  return made;
};

/** Upstream's delivery asks this; off (every stop delivered as upstream) without its services. */
export const make: Effect.Effect<LimitReportDelivery> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const paths = yield* Effect.serviceOption(Path.Path);
  const settings = yield* Effect.serviceOption(ServerSettingsService);
  const projections = yield* Effect.serviceOption(ProjectionStoreV2);
  const registry = yield* Effect.serviceOption(ProviderRegistry);
  if (
    Option.isNone(config) ||
    Option.isNone(fileSystem) ||
    Option.isNone(paths) ||
    Option.isNone(settings) ||
    Option.isNone(projections)
  ) {
    return off;
  }
  const fs = fileSystem.value;
  const path = paths.value;
  const store = projections.value;
  const filePath = path.join(config.value.stateDir, LIMIT_REPORTS_FILE);
  const lock = lockFor(filePath);

  const enabled = settings.value.getSettings.pipe(
    Effect.map((current) => current.limitReportOnce === true),
    Effect.orElseSucceed(() => false),
  );

  /** The child's last run and its failure; null when it did not end on a usage limit. */
  const limitStopOf = Effect.fn("LimitReportDelivery.limitStopOf")(function* (
    childThreadId: ThreadId,
  ) {
    const { runs } = yield* store.getThreadRecords(childThreadId, ["runs"], {
      runStatuses: ["preparing", "starting", "running", "waiting"],
      includeLatestExecutedRun: true,
    });
    const run = latestExecutedRun(runs);
    if (run?.status !== "failed") return null;
    const { turnItems } = yield* store.getThreadRecords(childThreadId, ["turnItems"], {
      turnItemTypes: ["error"],
      turnItemRunIds: [run.id],
    });
    const failure = latestRootProviderFailure(run, turnItems);
    return failure?.class === "usage_limit" ? { run, failure } : null;
  });

  /** The records; undefined when the file must not be touched, so the stop goes as upstream. */
  const readRecords: Effect.Effect<ReadonlyArray<LimitReportRecord> | undefined> = fs
    .readFileString(filePath)
    .pipe(
      Effect.map(decodeRecords),
      Effect.catch((error) =>
        Effect.succeed<ReadonlyArray<LimitReportRecord> | Unread>(
          error._tag === "PlatformError" && error.reason._tag === "NotFound"
            ? []
            : { issue: `it cannot be read (${error.message})`, keep: true },
        ),
      ),
      Effect.tap((records) =>
        isUnread(records)
          ? Effect.logWarning("limit-report.file-unreadable", { issue: records.issue })
          : Effect.void,
      ),
      Effect.map((records) => (!isUnread(records) ? records : records.keep ? undefined : [])),
    );

  const writeRecords = (records: ReadonlyArray<LimitReportRecord>) =>
    writeFileStringAtomically({ filePath, contents: encodeRecords(records) }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
    );

  /** The parent's reported tasks whose delivery upstream stored. */
  const landedReports = Effect.fn("LimitReportDelivery.landedReports")(function* (
    parentThreadId: ThreadId,
    taskIds: ReadonlyArray<NodeId>,
  ) {
    if (taskIds.length === 0) return new Set<NodeId>();
    const { subagents } = yield* store.getThreadRecords(parentThreadId, ["subagents"], {
      subagentIds: taskIds,
    });
    return new Set(
      subagents
        // A follow-up task is stored `pending` while it still runs: that is no report yet.
        .filter(
          (task) =>
            task.status === "failed" && REPORT_LANDED.has(task.completionDelivery?.state ?? ""),
        )
        .map((task) => task.id),
    );
  });

  /**
   * Whether another task of the parent runs whose end surely wakes it; else a quiet stop could
   * leave a waiting parent asleep. Not counted: `pending` (may queue behind this very limit), a
   * `settled_only` task, or one whose delivery is settled. `ended`: tasks the records list.
   */
  const anotherTaskRuns = Effect.fn("LimitReportDelivery.anotherTaskRuns")(function* (
    parentThreadId: ThreadId,
    ended: ReadonlySet<NodeId>,
  ) {
    const { subagents } = yield* store.getThreadRecords(parentThreadId, ["subagents"], {
      omitSettledSubagents: true,
    });
    return subagents.some(
      (task) =>
        task.origin === "app_owned" &&
        task.threadId === parentThreadId &&
        !ended.has(task.id) &&
        task.status === "running" &&
        task.completionWake === "always" &&
        WAKE_STILL_DUE.has(task.completionDelivery?.state ?? "none"),
    );
  });

  const plan = Effect.fn("LimitReportDelivery.quietPlan")(function* (input: LimitQuietInput) {
    const task = input.updatedTask;
    // Only a task that ended failed: a completed task is news whatever its child's runs say.
    if (task.origin !== "app_owned" || task.childThreadId === null || task.status !== "failed") {
      return undefined;
    }
    if (!(yield* enabled)) return undefined;
    const limited = yield* limitStopOf(task.childThreadId);
    if (limited === null) return undefined;
    const providers = Option.isSome(registry) ? yield* registry.value.getProviders : [];
    const parentThreadId = input.task.threadId;
    const nowMs = DateTime.toEpochMillis(input.now);
    const stop = {
      task: input.task,
      accountKey: limitAccountKey(providers, limited.run.providerInstanceId),
      failure: { class: limited.failure.class, resetAt: limited.failure.resetAt ?? null },
      stoppedAt: DateTime.formatIso(limited.run.completedAt ?? input.now),
    };
    return yield* lock.withPermits(1)(
      Effect.gen(function* () {
        const read = yield* readRecords;
        if (read === undefined) return undefined;
        const kept = openLimitReports(read, nowMs);
        const mine = kept.filter(
          (record) =>
            record.parentThreadId === parentThreadId && record.accountKey === stop.accountKey,
        );
        // A record whose report never landed (its delivery failed, or the server stopped before
        // storing it) keeps nothing quiet: the next stop reports again.
        const landed = yield* landedReports(
          parentThreadId,
          mine.map((record) => record.reportedTaskId),
        );
        const counted = mine.filter((record) => landed.has(record.reportedTaskId));
        // The reported task itself is delivered as upstream delivers it, however often it is
        // planned: its own delivery is the report.
        if (counted.some((record) => record.reportedTaskId === stop.task.id)) return undefined;
        const decision = planLimitReport({ stop, records: counted, nowMs });
        const others = kept.filter((record) => !mine.includes(record));
        if (decision.kind === "deliver") return undefined;
        if (decision.kind === "report") {
          const replaced = new Set([decision.record.id, ...decision.ended.map((r) => r.id)]);
          yield* writeRecords([
            ...others,
            ...counted.filter((record) => !replaced.has(record.id)),
            ...decision.ended,
            decision.record,
          ]);
          return undefined;
        }
        const ended = new Set<NodeId>([
          stop.task.id,
          ...kept.flatMap((record) =>
            record.parentThreadId === parentThreadId
              ? [record.reportedTaskId, ...record.quietTaskIds]
              : [],
          ),
        ]);
        if (!(yield* anotherTaskRuns(parentThreadId, ended))) return undefined;
        if (decision.changed) {
          yield* writeRecords([
            ...others,
            ...counted.map((record) =>
              record.id === decision.record.id ? decision.record : record,
            ),
          ]);
        }
        return {
          task: {
            ...input.updatedTask,
            completionDelivery: { state: "delivered" as const, observedByRunId: null },
          },
          parentRun: undefined,
          message: undefined,
          offer: false as const,
        } satisfies LimitQuietPlan;
      }),
    );
  });

  return {
    quietPlan: (input) =>
      plan(input).pipe(
        Effect.catch((error) =>
          Effect.logWarning("limit-report.delivered-as-upstream", { error }).pipe(
            Effect.as(undefined),
          ),
        ),
      ),
  };
});
