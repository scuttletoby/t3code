/**
 * Fork (issue 881), `limitReportOnce`: a usage limit stop wakes its parent as upstream; only its
 * result changes. The first stop on an account in a reset window gets the report line, later ones a
 * one-line reference in place of the account's message. A missing service or a fault: upstream's.
 */
import type {
  OrchestrationV2Run,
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
import {
  LIMIT_NOTE_PREFIX,
  type LimitReportRecord,
  openLimitReports,
  planLimitReport,
} from "./limitReport.ts";
import * as OpenCardsNote from "./openCardsNote.ts";

/** The records' file name, in the server's state folder. */
export const LIMIT_REPORTS_FILE = "limit-reports.json";

const VERSION = 1;

/** What upstream's `planDelegatedCompletionDelivery` gets; only these fields are read. */
export interface LimitNoteInput {
  readonly parentProjection: Pick<OrchestrationV2ThreadProjection, "thread">;
  readonly parentRun: Pick<OrchestrationV2Run, "delegatedCompletion"> | undefined;
  readonly task: OrchestrationV2Subagent;
  readonly updatedTask: OrchestrationV2Subagent;
  readonly now: DateTime.Utc;
}

export interface LimitReportDelivery {
  /**
   * `input` with the limit line in its updated task's result, or `input` itself: off, not a usage
   * limit stop, a result that has the line already, or a fault.
   */
  readonly withLimitNote: <I extends LimitNoteInput>(input: I) => Effect.Effect<I>;
}

const off: LimitReportDelivery = { withLimitNote: (input) => Effect.succeed(input) };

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

/** Whether upstream's plan stores a new result for this task: not handled yet, and a parent to tell. */
const storesResult = (input: LimitNoteInput): boolean => {
  const state = input.updatedTask.completionDelivery?.state;
  const disposition = input.parentRun?.delegatedCompletion?.disposition;
  const { thread } = input.parentProjection;
  return (
    state !== "acknowledged" &&
    state !== "delivered" &&
    state !== "disposed" &&
    input.parentRun !== undefined &&
    thread.archivedAt === null &&
    thread.deletedAt === null &&
    (disposition === undefined || disposition === "open")
  );
};

/** Upstream's delivery asks this: the limit report, then the cards the helper left open. */
export const make: Effect.Effect<LimitReportDelivery> = Effect.gen(function* () {
  const limit = yield* makeLimitNote;
  const cardsNote = yield* OpenCardsNote.make;
  return {
    withLimitNote: Effect.fn("LimitReportDelivery.withNotes")(function* <I extends LimitNoteInput>(
      input: I,
    ) {
      const noted = yield* limit.withLimitNote(input);
      if (!storesResult(noted)) return noted;
      const updatedTask = yield* cardsNote(noted.updatedTask).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("open-cards-note.result-as-it-was", { cause }).pipe(
            Effect.as(noted.updatedTask),
          ),
        ),
      );
      return updatedTask === noted.updatedTask ? noted : { ...noted, updatedTask };
    }),
  };
});

/** Off (every result as upstream's) without its services. */
const makeLimitNote: Effect.Effect<LimitReportDelivery> = Effect.gen(function* () {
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

  /** The records; undefined when the file must not be touched, so the result stays upstream's. */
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

  /** The result with `line` in place of the account's own message, or after it. */
  const noted = (result: string, message: string, line: string, replace: boolean) => {
    if (!result.startsWith(message)) return replace ? result : `${result}\n\n${line}`;
    const rest = result.slice(message.length);
    return replace ? `${line}${rest}` : `${message}\n\n${line}${rest}`;
  };

  /** The updated task, with the line in its result when it gets one. */
  const note = Effect.fn("LimitReportDelivery.withLimitNote")(function* (input: LimitNoteInput) {
    const task = input.updatedTask;
    if (
      !storesResult(input) ||
      // Only a task that ended failed: a completed task is news whatever its child's runs say.
      task.origin !== "app_owned" ||
      task.childThreadId === null ||
      task.status !== "failed" ||
      task.result === null ||
      // Planned again (a held wake, a recovery): the line is in already.
      task.result.includes(LIMIT_NOTE_PREFIX)
    ) {
      return task;
    }
    if (!(yield* enabled)) return task;
    const limited = yield* limitStopOf(task.childThreadId);
    if (limited === null) return task;
    const providers = Option.isSome(registry) ? yield* registry.value.getProviders : [];
    const stop = {
      task: input.task,
      accountKey: limitAccountKey(providers, limited.run.providerInstanceId),
      failure: { class: limited.failure.class, resetAt: limited.failure.resetAt ?? null },
      stoppedAt: DateTime.formatIso(limited.run.completedAt ?? input.now),
    };
    const nowMs = DateTime.toEpochMillis(input.now);
    const decision = yield* lock.withPermits(1)(
      Effect.gen(function* () {
        const read = yield* readRecords;
        if (read === undefined) return undefined;
        const kept = openLimitReports(read, nowMs);
        const plan = planLimitReport({ stop, records: kept, nowMs });
        // A report planned again keeps its record as it is: nothing to write.
        if (plan.kind === "report" && !kept.includes(plan.record)) {
          // Written before the result is stored: stopped half-way, the task planned again gets
          // the same report, and a later stop's reference names the account and its reset.
          const replaced = new Set([plan.record.id, ...plan.ended.map((record) => record.id)]);
          yield* writeRecords([
            ...kept.filter((record) => !replaced.has(record.id)),
            ...plan.ended,
            plan.record,
          ]);
        }
        return plan;
      }),
    );
    if (decision === undefined || decision.kind === "deliver") return task;
    const result = noted(
      task.result,
      limited.failure.message,
      decision.text,
      decision.kind === "told",
    );
    return result === task.result ? task : { ...task, result };
  });

  return {
    withLimitNote: (input) =>
      note(input).pipe(
        Effect.map((updatedTask) =>
          updatedTask === input.updatedTask ? input : { ...input, updatedTask },
        ),
        Effect.catch((error) =>
          Effect.logWarning("limit-report.result-as-upstream", { error }).pipe(Effect.as(input)),
        ),
      ),
  };
});
