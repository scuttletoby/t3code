/**
 * Fork (notice digest, shadow): feeds the server's own events to the digest (noticeDigest.ts) and
 * keeps its state in `notice-digest-shadow.json` in the server's state folder, so counts, pending
 * notices and their age survive a restart and a role pass. It delivers and holds nothing.
 */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Cause from "effect/Cause";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ServerConfig from "../../config.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../../serverActivation.ts";
import * as ServerSettings from "../../serverSettings.ts";
import { isDelegatedTask, isEndedTask } from "../delegatedResults/delegatedResults.ts";
import {
  compare,
  type DigestInput,
  DigestState,
  emptyState,
  step,
  type ThreadPlace,
  withOpenChildren,
} from "./noticeDigest.ts";

/** The file's name, in the server's state folder. */
export const NOTICE_DIGEST_SHADOW_FILE = "notice-digest-shadow.json";

/** How often open digests are closed when no event comes, and changes written at most. */
const TICK = "1 minute";
const WRITE_EVERY_MS = 5_000;

const decodeState = Schema.decodeUnknownOption(Schema.fromJsonString(DigestState));

/** The stored state; a missing file starts empty, one that does not decode starts again. */
const loadState = Effect.fn("fork.noticeDigest.load")(function* (filePath: string) {
  const fs = yield* FileSystem.FileSystem;
  const now = yield* Clock.currentTimeMillis;
  const text = yield* fs.readFileString(filePath).pipe(
    Effect.map((contents) => ({ contents })),
    Effect.catch((error) =>
      Effect.succeed(
        error._tag === "PlatformError" && error.reason._tag === "NotFound"
          ? { missing: true as const }
          : { unreadable: error.message },
      ),
    ),
  );
  if ("missing" in text) return emptyState(now);
  const decoded = "contents" in text ? decodeState(text.contents) : undefined;
  if (decoded !== undefined && decoded._tag === "Some") return decoded.value;
  yield* Effect.logWarning(
    "notice digest: the stored state cannot be read; counting starts again",
    {
      filePath,
      issue: "unreadable" in text ? text.unreadable : "it does not decode",
    },
  );
  return emptyState(now);
});

const encodeFile = (state: DigestState) =>
  `${JSON.stringify({ ...state, compare: compare(state) })}\n`;

/** How the shadow reads a thread: its project, and whether it is that project's orchestrator. */
export type ResolvePlace = (threadId: ThreadId) => Effect.Effect<ThreadPlace | null>;

/** A parent's delegated children that have not ended now; null when it cannot be read. */
export type ReadOpenChildren = (
  parentThreadId: ThreadId,
) => Effect.Effect<ReadonlyArray<string> | null>;

/**
 * The stored open children are only a guess after a restart: a child that ended or started while
 * the server was down sent no event the shadow saw. Each stored parent is read again from its live
 * tasks; one that cannot be read is dropped (it then counts no siblings, the immediate side).
 */
const reconcileChildren = Effect.fn("fork.noticeDigest.reconcileChildren")(function* (
  state: DigestState,
  readOpenChildren: ReadOpenChildren,
) {
  const parents = Object.keys(state.openChildren);
  const live = yield* Effect.forEach(parents, (parent) => readOpenChildren(ThreadId.make(parent)), {
    concurrency: 4,
  });
  let next = state;
  parents.forEach((parent, index) => {
    const now = live[index] ?? null;
    const stored = state.openChildren[parent] ?? [];
    const same =
      now !== null && now.length === stored.length && now.every((id) => stored.includes(id));
    if (!same) next = withOpenChildren(next, parent, now ?? []);
  });
  return next;
});

/** What one event tells the digest, given where its thread stands; null when nothing. */
const inputsOf = Effect.fn("fork.noticeDigest.inputsOf")(function* (
  event: OrchestrationV2DomainEvent,
  state: DigestState,
  resolve: ResolvePlace,
) {
  const at = DateTime.toEpochMillis(event.occurredAt);
  switch (event.type) {
    case "message.updated": {
      const message = event.payload;
      if (message.notification === undefined && message.delegatedCompletion === undefined) {
        return null;
      }
      const place = yield* resolve(message.threadId);
      return place === null ? null : ({ type: "notice", at, place, message } as DigestInput);
    }
    case "run.created":
    case "run.updated": {
      const run = event.payload;
      const started = run.startedAt !== null;
      const known = state.runs[run.id];
      // Most run updates change nothing here: skip the thread read for them.
      if (known !== undefined && (known.started || !started)) return null;
      const place = yield* resolve(run.threadId);
      if (place === null) return null;
      return {
        type: "run",
        at,
        place,
        runId: run.id,
        userMessageId: run.userMessageId,
        started,
        continuation:
          run.restartContinuationOfRunId !== undefined ||
          run.manualContinuationOfRunId !== undefined,
      } as DigestInput;
    }
    case "subagent.updated": {
      const task = event.payload;
      if (!isDelegatedTask(task)) return null;
      return {
        type: "child",
        at,
        parentThreadId: task.threadId,
        taskId: task.id,
        ended: isEndedTask(task),
      } as DigestInput;
    }
    default:
      return null;
  }
});

/**
 * Runs the shadow over `events` until they end or it is stopped: loads the file, steps the digest
 * once per event and once a minute, and writes a change at most every `WRITE_EVERY_MS` and at the
 * end. A failed write logs and is tried again. The stored open children are read again first.
 */
export const runShadow = Effect.fn("fork.noticeDigest.runShadow")(function* <E>(
  events: Stream.Stream<OrchestrationV2DomainEvent, E>,
  options: {
    readonly filePath: string;
    readonly resolve: ResolvePlace;
    readonly readOpenChildren: ReadOpenChildren;
  },
) {
  const loaded = yield* loadState(options.filePath);
  let written = loaded;
  let state = yield* reconcileChildren(loaded, options.readOpenChildren);
  let writtenAt = Number.NEGATIVE_INFINITY;
  // `written` moves only after a write that worked, so a failed one is tried again (at the next
  // change past `WRITE_EVERY_MS`, the next tick, or the end).
  const write = Effect.gen(function* () {
    if (written === state) return;
    const target = state;
    writtenAt = yield* Clock.currentTimeMillis;
    yield* writeFileStringAtomically({
      filePath: options.filePath,
      contents: encodeFile(target),
    }).pipe(
      Effect.tap(() =>
        Effect.sync(() => {
          written = target;
        }),
      ),
      Effect.catchCause((cause) =>
        Effect.logWarning("notice digest: write failed", { filePath: options.filePath, cause }),
      ),
    );
  });
  const ticks = Stream.tick(TICK).pipe(Stream.map(() => null));
  yield* Stream.runForEach(events.pipe(Stream.merge(ticks, { haltStrategy: "left" })), (event) =>
    Effect.gen(function* () {
      const now = yield* Clock.currentTimeMillis;
      const input =
        event === null
          ? ({ type: "tick", at: now } as DigestInput)
          : yield* inputsOf(event, state, options.resolve);
      if (input !== null) state = step(state, input);
      if (event === null || now - writtenAt >= WRITE_EVERY_MS) yield* write;
    }),
  ).pipe(
    // The shadow stops counting when its events fail: say so, it is not visible otherwise.
    Effect.tapCause((cause) =>
      Cause.hasInterruptsOnly(cause)
        ? Effect.void
        : Effect.logWarning("notice digest: the shadow stopped", { cause }),
    ),
    Effect.ensuring(write),
  );
});

/** A thread's project from its shell, and whether `threadRoles` names it its orchestrator now. */
const resolveWith =
  (
    threads: ThreadManagement.ThreadManagementService["Service"],
    settings: ServerSettings.ServerSettingsService["Service"],
  ): ResolvePlace =>
  (threadId) =>
    Effect.gen(function* () {
      const shell = yield* threads.getThreadShell(threadId);
      if (shell === null) return null;
      const roles: Readonly<Record<string, string>> = yield* settings.getSettings.pipe(
        Effect.map((current) => current.threadRoles.orchestrators),
        Effect.orElseSucceed(() => ({})),
      );
      return {
        threadId,
        projectId: shell.projectId,
        holdsRole: Object.hasOwn(roles, shell.projectId) && roles[shell.projectId] === threadId,
      };
    }).pipe(Effect.orElseSucceed(() => null));

/** A parent's live delegated children that have not ended (settled ones are left out). */
const readOpenChildrenWith =
  (threads: ThreadManagement.ThreadManagementService["Service"]): ReadOpenChildren =>
  (parentThreadId) =>
    threads.getThreadRecords(parentThreadId, ["subagents"], { omitSettledSubagents: true }).pipe(
      Effect.map(({ subagents }) =>
        subagents
          .filter((task) => isDelegatedTask(task) && !isEndedTask(task))
          .map((task) => task.id),
      ),
      Effect.orElseSucceed(() => null),
    );

/** In the fork's runtime services (fork/forkLayers.ts). */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const settings = yield* ServerSettings.ServerSettingsService;
    const config = yield* ServerConfig.ServerConfig;
    const path = yield* Path.Path;
    const filePath = path.join(config.stateDir, NOTICE_DIGEST_SHADOW_FILE);
    yield* forkParked(
      runShadow(threads.streamDomainEvents, {
        filePath,
        resolve: resolveWith(threads, settings),
        readOpenChildren: readOpenChildrenWith(threads),
      }),
    );
  }),
);
