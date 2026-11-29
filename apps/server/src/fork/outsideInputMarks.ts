/**
 * Fork (issue 885, host tools §4.3 rule 9): a marked thread and all it starts get the read host
 * tools at most: a child or fork through its parent, a launch or fork marked before it is made (or
 * refused), a scheduled run or another machine's start refused. Not covered: what it asks a running
 * thread to do (`t3_thread_send`, a task bound to another thread). Docs: docs/fork/README.md.
 */
import {
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  type HostToolsLineage,
  type HostToolsOutsideInput,
  MCP_PROFILE_MAX_LINEAGE,
  type OrchestrationV2DomainEvent,
  OrchestratorMcpFailure,
  type ServerSettingsError,
  type ThreadId,
} from "@t3tools/contracts";
import { ForkSettingsWriteError } from "@t3tools/shared/forkSettingsPatch";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { type FindThread, type LineageThread, makeLineageFindThread } from "./claudeMcpProfile.ts";

type Settings = Pick<ServerSettingsService["Service"], "getSettings" | "updateSettings">;

const isDeleted = (thread: object): boolean =>
  "deletedAt" in thread && thread.deletedAt !== null && thread.deletedAt !== undefined;

/**
 * `thread`'s id, then its parent's, and so on up to its top thread (`complete`). It stops at a
 * parent that is deleted, cannot be read (`findThread` gives `null`, or there is none) or repeats,
 * or one past the lineage limit; that id is the last one and `complete` is false.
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
    if (parent === null || isDeleted(parent)) {
      return { threads, complete: false } satisfies HostToolsLineage;
    }
    parentId = (parent.lineage as LineageThread["lineage"] | undefined)?.parentThreadId ?? null;
  }
  return { threads, complete: true } satisfies HostToolsLineage;
});

/**
 * Why a lineage counts as outside input for what it starts: the first thread of it with a mark of
 * its own, or the deleted or unreadable thread it stops at. `*` alone is not carried: it marks every
 * thread, the new one too, and carrying it would fill the 500 marks with every launch.
 */
export type OutsideInputCause =
  | { readonly marked: string }
  | { readonly unread: string }
  | undefined;

export const outsideInputCause = (
  marks: HostToolsOutsideInput,
  lineage: HostToolsLineage,
): OutsideInputCause => {
  const marked = lineage.threads.find(
    (id) => id !== HOST_TOOLS_OUTSIDE_INPUT_ALL && Object.hasOwn(marks, id),
  );
  if (marked !== undefined) return { marked };
  return lineage.complete ? undefined : { unread: lineage.threads[lineage.threads.length - 1]! };
};

const describeCause = (launcherId: string, cause: NonNullable<OutsideInputCause>) =>
  "marked" in cause
    ? cause.marked === launcherId
      ? "This thread is marked outside input"
      : `This thread was started under thread ${cause.marked}, which is marked outside input`
    : `Thread ${cause.unread}, above this thread, is deleted or cannot be read, so this thread counts as marked outside input`;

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
  const causeOf = (launcher: LineageThread, done: string) =>
    Option.isNone(settings)
      ? Effect.succeed<OutsideInputCause>(undefined)
      : Effect.gen(function* () {
          const marks = yield* readMarks(settings.value);
          return outsideInputCause(marks, yield* outsideInputLineage(launcher, find));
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
   * outside input; `done` says what did not happen, `instead` how to go on.
   */
  const refuse = Effect.fn("OutsideInputMarks.refuse")(function* (
    launcher: LineageThread,
    what: string,
    instead: string,
    done = "it was not started",
  ) {
    const cause = yield* causeOf(launcher, done);
    if (cause === undefined) return;
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message: `${describeCause(launcher.id, cause)}, and ${what} would not carry the mark (it would get the host tools that write), so ${done}. ${instead}`,
    });
  });
  return { carry, refuse };
});

/** A thread's shell as the clearer reads it: `null` when the store has none. */
type ReadShell<E> = (
  threadId: ThreadId,
) => Effect.Effect<{ readonly deletedAt: unknown } | null, E>;

/**
 * Removes the marks of deleted threads: `onEvent` on a `thread.deleted` event, `sweep` for every
 * marked thread the store has as deleted. A thread the store does not have is left marked: it may
 * be one a launch marked before making it. A failed save is logged; the next deletion or start
 * tries again.
 */
export const makeOutsideInputClearer = <E>(deps: {
  readonly settings: Settings;
  readonly readShell: ReadShell<E>;
}) => {
  const clear = (threadIds: ReadonlyArray<string>) =>
    threadIds.length === 0
      ? Effect.void
      : deps.settings
          .updateSettings({
            hostToolsOutsideInput: Object.fromEntries(threadIds.map((id) => [id, null])),
          })
          .pipe(
            Effect.asVoid,
            Effect.catch((error) =>
              Effect.logWarning(
                "host tools: the outside input marks of deleted threads could not be removed",
                { threadIds, cause: whyNotSaved(error) },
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
    yield* clear([event.threadId]);
  });
  const sweep = Effect.gen(function* () {
    const marks = yield* marksNow;
    const deleted: Array<string> = [];
    for (const id of Object.keys(marks)) {
      if (id === HOST_TOOLS_OUTSIDE_INPUT_ALL) continue;
      const shell = yield* deps.readShell(id as ThreadId).pipe(Effect.orElseSucceed(() => null));
      if (shell !== null && isDeleted(shell)) deleted.push(id);
    }
    yield* clear(deleted);
  }).pipe(Effect.withSpan("OutsideInputMarks.sweep"));
  return { onEvent, sweep };
};

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const settings = yield* ServerSettingsService;
    const clearer = makeOutsideInputClearer({ settings, readShell: threads.getThreadShell });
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
