/**
 * Fork (issue 885, §4.3 rule 9): a marked thread and all it starts get the read host tools at most;
 * a start that cannot carry the mark is refused (`*` counts there); a launch may ask for it
 * (`markAsked`). Not covered: asks to an existing thread (`t3_thread_send`, `merge_back`, a bound
 * task), and a later mark does not reach back. Docs: docs/fork/settings/server.hostToolsOutsideInput.md.
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import {
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  type HostToolsLineage,
  type HostToolsOutsideInput,
  MCP_PROFILE_MAX_LINEAGE,
  type ServerSettingsError,
} from "@t3tools/contracts/settings";
import { ForkSettingsWriteError } from "@t3tools/shared/forkSettingsPatch";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";
import * as Stream from "effect/Stream";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { type FindThread, type LineageThread, makeLineageFindThread } from "./claudeMcpProfile.ts";

type Settings = Pick<ServerSettingsService["Service"], "getSettings" | "updateSettings">;

const isDeleted = (thread: object): boolean =>
  "deletedAt" in thread && thread.deletedAt !== null && thread.deletedAt !== undefined;

/**
 * `thread`'s id, then its parent's, up to its top thread (`complete`). A deleted parent is read
 * through (its mark moves to its live children first). It stops, not complete, at a parent that
 * cannot be read (`null`, or no store), repeats, or is past the lineage limit; that id is last.
 */
export const outsideInputLineage = Effect.fn("OutsideInputMarks.lineage")(function* (
  thread: LineageThread,
  findThread: FindThread | undefined,
) {
  const threads: Array<string> = [thread.id];
  // A hand-made record without a lineage is read as a top thread, as the profile reads do.
  let parentId = (thread.lineage as LineageThread["lineage"] | undefined)?.parentThreadId ?? null;
  while (parentId !== null) {
    const repeated = threads.includes(parentId);
    threads.push(parentId);
    if (repeated || threads.length > MCP_PROFILE_MAX_LINEAGE + 1) {
      return { threads, complete: false } satisfies HostToolsLineage;
    }
    const parent = findThread === undefined ? null : yield* findThread(parentId);
    if (parent === null) {
      return { threads, complete: false } satisfies HostToolsLineage;
    }
    parentId = (parent.lineage as LineageThread["lineage"] | undefined)?.parentThreadId ?? null;
  }
  return { threads, complete: true } satisfies HostToolsLineage;
});

/**
 * Why a lineage counts as outside input: its first own mark, else the unreadable thread it stops at;
 * none with no mark at all. `*` is not carried (it covers new threads here, and would fill the 500
 * marks); `everyThread` counts it, for starts `*` does not reach (another machine, scheduled runs).
 */
export type OutsideInputCause =
  | { readonly marked: string }
  | { readonly unread: string }
  | undefined;

export const outsideInputCause = (
  marks: HostToolsOutsideInput,
  lineage: HostToolsLineage,
  options: { readonly everyThread?: boolean } = {},
): OutsideInputCause => {
  if (Object.keys(marks).length === 0) return undefined;
  if (options.everyThread === true && Object.hasOwn(marks, HOST_TOOLS_OUTSIDE_INPUT_ALL)) {
    return { marked: HOST_TOOLS_OUTSIDE_INPUT_ALL };
  }
  const marked = lineage.threads.find(
    (id) => id !== HOST_TOOLS_OUTSIDE_INPUT_ALL && Object.hasOwn(marks, id),
  );
  if (marked !== undefined) return { marked };
  return lineage.complete ? undefined : { unread: lineage.threads[lineage.threads.length - 1]! };
};

const describeCause = (launcherId: string, cause: NonNullable<OutsideInputCause>) =>
  "marked" in cause
    ? cause.marked === HOST_TOOLS_OUTSIDE_INPUT_ALL
      ? "Every thread is marked outside input in Settings"
      : cause.marked === launcherId
        ? "This thread is marked outside input"
        : `This thread was started under thread ${cause.marked}, which is marked outside input`
    : `Thread ${cause.unread}, above this thread, cannot be read, so this thread counts as marked outside input`;

/** Why a save was refused: the save check's fix (the 500 marks), else the settings error. */
const isForkSettingsWriteError = Schema.is(ForkSettingsWriteError);
const whyNotSaved = (error: ServerSettingsError) =>
  isForkSettingsWriteError(error.cause) ? error.cause.problem : error.message;

/** The settings' marks, or why they cannot be read. */
const readMarks = (settings: Settings) =>
  settings.getSettings.pipe(
    Effect.map((current) => current.hostToolsOutsideInput),
    Effect.mapError((error) => `the settings cannot be read (${error.message})`),
  );

/**
 * The launch routes' checks of a launcher's outside input mark. Without the settings service (a
 * part tested alone, upstream's adapter tests) no thread is marked and nothing is recorded.
 * `findThread` replaces the store (tests).
 */
export const makeOutsideInputCarry = Effect.fnUntraced(function* (findThread?: FindThread) {
  const settings = yield* Effect.serviceOption(ServerSettingsService);
  const find = yield* makeLineageFindThread(findThread);
  /** The cause for `launcher`, or a refusal when the settings cannot be read (`done` ends it). */
  const causeOf = (launcher: LineageThread, done: string, everyThread = false) =>
    Option.isNone(settings)
      ? Effect.succeed<OutsideInputCause>(undefined)
      : Effect.gen(function* () {
          const marks = yield* readMarks(settings.value);
          const lineage = yield* outsideInputLineage(launcher, find);
          return outsideInputCause(marks, lineage, { everyThread });
        }).pipe(
          Effect.mapError(
            (reason) =>
              new OrchestratorMcpFailure({
                code: "orchestration_error",
                message: `Whether this thread is marked outside input (host tools may only read) cannot be checked, so ${done}: ${reason}.`,
              }),
          ),
        );
  /**
   * Marks `threadId` (`what`, a thread `launcher` starts) when the launcher's lineage counts as
   * outside input, before it is made. Refused when its id is not known yet or the save is refused:
   * it would start with the host tools that write.
   */
  const carry = Effect.fn("OutsideInputMarks.carry")(function* (
    launcher: LineageThread,
    threadId: ThreadId | undefined,
    what: string,
  ) {
    const cause = yield* causeOf(launcher, `${what} was not started`);
    if (cause === undefined || Option.isNone(settings)) return;
    const why = describeCause(launcher.id, cause);
    if (threadId === undefined) {
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: `${why}, and ${what} has no id to mark before it starts, so it was not started (it would get the host tools that write). Use delegate_task, or ask the owner to start it.`,
      });
    }
    yield* settings.value.updateSettings({ hostToolsOutsideInput: { [threadId]: true } }).pipe(
      Effect.mapError(
        (error) =>
          new OrchestratorMcpFailure({
            code: "orchestration_error",
            message: `${why}, and ${what} could not be marked outside input too, so it was not started (it would get the host tools that write). Use delegate_task (its sub-agent keeps the mark through this thread), or ask the owner to remove old marks in Settings. ${whyNotSaved(error)}`,
          }),
      ),
    );
  });
  /**
   * Refuses `what`, a start that cannot carry the mark, when `launcher`'s lineage counts as
   * outside input, `*` too (it does not reach a thread on another machine, and a task's runs would
   * lose it with `*`); `done` says what did not happen, `instead` how to go on.
   */
  const refuse = Effect.fn("OutsideInputMarks.refuse")(function* (
    launcher: LineageThread,
    what: string,
    instead: string,
    done = "it was not started",
  ) {
    const cause = yield* causeOf(launcher, done, true);
    if (cause === undefined) return;
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message: `${describeCause(launcher.id, cause)}, and ${what} would not carry the mark (it would get the host tools that write), so ${done}. ${instead}`,
    });
  });
  return { carry, refuse };
});

/**
 * Marks `threadId` (`what`, a new thread) because its launch asked (`outsideInput: true`), before
 * it is made, whatever its launcher's marks. Refused when the save is refused: it would start with
 * the host tools that write. A retry of an accepted launch does not ask again (both routes skip it). Without the
 * settings service (a part tested alone) nothing is saved, as `makeOutsideInputCarry` does.
 */
export const markAsked = Effect.fn("OutsideInputMarks.markAsked")(function* (
  threadId: ThreadId,
  what: string,
) {
  const settings = yield* Effect.serviceOption(ServerSettingsService);
  if (Option.isNone(settings)) return;
  yield* settings.value.updateSettings({ hostToolsOutsideInput: { [threadId]: true } }).pipe(
    Effect.mapError(
      (error) =>
        new OrchestratorMcpFailure({
          code: "orchestration_error",
          message: `outsideInput: true asks to mark ${what} outside input, and the mark could not be saved, so it was not started (it would get the host tools that write). Ask the owner to remove old marks in Settings. ${whyNotSaved(error)}`,
        }),
    ),
  );
});

/** A thread's shell as the clearer reads it: `null` when the store has none. */
type ReadShell<E> = (
  threadId: ThreadId,
) => Effect.Effect<{ readonly deletedAt: unknown } | null, E>;

/** The threads whose parent is `threadId` (children and forks), deleted ones too. */
type ReadChildren<E> = (
  threadId: ThreadId,
) => Effect.Effect<ReadonlyArray<{ readonly id: string; readonly deleted: boolean }>, E>;

/**
 * Moves a deleted thread's mark (`onEvent`, and `sweep` at start) to its nearest live children and
 * forks, in the save that removes it. A thread the store lacks stays marked (a launch marks first).
 * A failed read or save keeps the marks (children still reach them) and is logged; the sweep at the
 * next server start tries again.
 */
export const makeOutsideInputClearer = <E, EC>(deps: {
  readonly settings: Settings;
  readonly readShell: ReadShell<E>;
  readonly readChildren: ReadChildren<EC>;
}) => {
  /** The live threads that reach `threadIds` only through deleted ones, not `threadIds` themselves. */
  const liveBelow = Effect.fnUntraced(function* (threadIds: ReadonlyArray<string>) {
    const seen = new Set<string>(threadIds);
    const live: Array<string> = [];
    let level: ReadonlyArray<string> = threadIds;
    // Past the lineage limit a thread counts as unread (marked) anyway.
    for (let depth = 0; level.length > 0 && depth <= MCP_PROFILE_MAX_LINEAGE; depth++) {
      const next: Array<string> = [];
      for (const id of level) {
        for (const child of yield* deps.readChildren(id as ThreadId)) {
          if (seen.has(child.id)) continue;
          seen.add(child.id);
          if (child.deleted) next.push(child.id);
          else live.push(child.id);
        }
      }
      level = next;
    }
    return live;
  });
  const move = (threadIds: ReadonlyArray<string>) =>
    threadIds.length === 0
      ? Effect.void
      : liveBelow(threadIds).pipe(
          Effect.mapError((error) => `the thread store cannot be read (${String(error)})`),
          Effect.flatMap((live) =>
            deps.settings
              .updateSettings({
                hostToolsOutsideInput: {
                  ...Object.fromEntries(live.map((id) => [id, true as const])),
                  ...Object.fromEntries(threadIds.map((id) => [id, null])),
                },
              })
              .pipe(Effect.mapError(whyNotSaved)),
          ),
          Effect.asVoid,
          Effect.catch((cause) =>
            Effect.logWarning(
              "host tools: the outside input marks of deleted threads could not be moved to their live children; kept until the next server start",
              { threadIds, cause },
            ),
          ),
        );
  const marksNow = deps.settings.getSettings.pipe(
    Effect.map((current) => current.hostToolsOutsideInput),
    Effect.orElseSucceed((): HostToolsOutsideInput => ({})),
  );
  const onEvent = Effect.fn("OutsideInputMarks.onEvent")(function* (
    event: Pick<OrchestrationV2DomainEvent, "type" | "threadId">,
  ) {
    if (event.type !== "thread.deleted") return;
    const marks = yield* marksNow;
    if (event.threadId === HOST_TOOLS_OUTSIDE_INPUT_ALL || !Object.hasOwn(marks, event.threadId)) {
      return;
    }
    yield* move([event.threadId]);
  });
  const sweep = Effect.gen(function* () {
    const marks = yield* marksNow;
    const deleted: Array<string> = [];
    for (const id of Object.keys(marks)) {
      if (id === HOST_TOOLS_OUTSIDE_INPUT_ALL) continue;
      const shell = yield* deps.readShell(id as ThreadId).pipe(Effect.orElseSucceed(() => null));
      if (shell !== null && isDeleted(shell)) deleted.push(id);
    }
    yield* move(deleted);
  }).pipe(Effect.withSpan("OutsideInputMarks.sweep"));
  return { onEvent, sweep };
};

/** The store's children of a thread, by the parent its lineage names. */
const readChildrenFromStore = (sql: SqlClient.SqlClient): ReadChildren<unknown> =>
  Effect.fnUntraced(function* (threadId: ThreadId) {
    const rows = yield* sql<{ readonly thread_id: string; readonly deleted_at: string | null }>`
      SELECT thread_id, deleted_at FROM orchestration_v2_projection_threads
      WHERE json_extract(payload_json, '$.lineage.parentThreadId') = ${threadId}
    `;
    return rows.map((row) => ({ id: row.thread_id, deleted: row.deleted_at !== null }));
  }, NodeSqliteClient.readOnly);

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const settings = yield* ServerSettingsService;
    const sql = yield* SqlClient.SqlClient;
    const clearer = makeOutsideInputClearer({
      settings,
      readShell: threads.getThreadShell,
      readChildren: readChildrenFromStore(sql),
    });
    yield* forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        clearer
          .onEvent(event)
          .pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning("host tools: an outside input mark check failed", { cause }),
            ),
          ),
      ),
    );
    yield* forkParked(clearer.sweep);
  }),
);
