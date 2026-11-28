/**
 * Fork: the threads the assistant started, marked on each thread so the owner rule follows a
 * launched top-level thread and a child whose parent is gone. A missing file has no marks; marking
 * again is a no-op; an unreadable file is never "no marks": profiles are refused until it is fixed.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";

export const ASSISTANT_THREAD_MARKS_FILE = "assistant-threads.json";
const VERSION = 1;
const WHERE = `${ASSISTANT_THREAD_MARKS_FILE} in the server's state folder`;

/** One change of the file at a time in this server, whichever check makes it. */
const writing = Semaphore.makeUnsafe(1);

export type AssistantThreadMarksRead =
  | { readonly ok: true; readonly threads: ReadonlySet<string> }
  | { readonly ok: false; readonly issue: string };

const NO_MARKS: AssistantThreadMarksRead = { ok: true, threads: new Set() };

/** The file's text as marks, or what is wrong with it. */
export const decodeAssistantThreadMarks = (text: string): AssistantThreadMarksRead => {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, issue: "it is not JSON" };
  }
  if (typeof parsed !== "object" || parsed === null || !("version" in parsed)) {
    return { ok: false, issue: "it has no version" };
  }
  if (parsed.version !== VERSION) {
    return { ok: false, issue: `its version is not ${VERSION}, the one this T3 Code reads` };
  }
  const threads = "threads" in parsed ? parsed.threads : undefined;
  if (!Array.isArray(threads) || !threads.every((id) => typeof id === "string" && id !== "")) {
    return { ok: false, issue: "its threads are not a list of thread ids" };
  }
  return { ok: true, threads: new Set(threads) };
};

const encode = (threads: ReadonlySet<string>) =>
  `${JSON.stringify({ version: VERSION, threads: Array.from(threads).toSorted() }, null, 2)}\n`;

/** The refusal's words for a file that cannot be read. */
export const assistantThreadMarksUnreadable = (issue: string) =>
  `The list of threads the assistant started (${WHERE}) cannot be read: ${issue}. Fix that file; removing it lets threads start again, and the threads it listed then lose the owner's rule unless their parent is the assistant.`;

export interface AssistantThreadMarks {
  /** The marked threads now; a missing file has none. */
  readonly read: Effect.Effect<AssistantThreadMarksRead>;
  /** Marks `threadId` as started by the assistant; again is a no-op. Fails with the reason. */
  readonly mark: (threadId: string) => Effect.Effect<void, string>;
}

/**
 * The marks of this server's state folder. Without the server's config (a test of a part alone,
 * upstream's adapter tests) there is no file: no thread is marked, and a mark records nothing.
 */
export const makeAssistantThreadMarks: Effect.Effect<AssistantThreadMarks> = Effect.gen(
  function* () {
    const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
    const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
    const paths = yield* Effect.serviceOption(Path.Path);
    if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) {
      const none: AssistantThreadMarks = {
        read: Effect.succeed(NO_MARKS),
        mark: () => Effect.void,
      };
      return none;
    }
    const fs = fileSystem.value;
    const path = paths.value;
    const filePath = path.join(config.value.stateDir, ASSISTANT_THREAD_MARKS_FILE);
    const read: Effect.Effect<AssistantThreadMarksRead> = fs.readFileString(filePath).pipe(
      Effect.map(decodeAssistantThreadMarks),
      Effect.catch((error) =>
        error._tag === "PlatformError" && error.reason._tag === "NotFound"
          ? Effect.succeed(NO_MARKS)
          : Effect.succeed<AssistantThreadMarksRead>({
              ok: false,
              issue: `it cannot be read (${error.message})`,
            }),
      ),
    );
    const mark = (threadId: string) =>
      writing.withPermits(1)(
        Effect.gen(function* () {
          const loaded = yield* read;
          if (!loaded.ok) return yield* Effect.fail(assistantThreadMarksUnreadable(loaded.issue));
          if (loaded.threads.has(threadId)) return;
          const threads = new Set(loaded.threads);
          threads.add(threadId);
          yield* writeFileStringAtomically({ filePath, contents: encode(threads) }).pipe(
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, path),
            Effect.mapError(
              (error) => `The new thread could not be added to ${WHERE}: ${error.message}.`,
            ),
          );
        }),
      );
    const marks: AssistantThreadMarks = { read, mark };
    return marks;
  },
);
