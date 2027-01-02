/**
 * Fork (seamless prompts, issue 808 row 7): the file that keeps this machine's steps that need a
 * person (`needs-you-steps.json` in the server's state folder). A missing file has no steps. An
 * unreadable one is never "no steps": the page says it cannot be read and a new step is refused
 * until it is fixed. One change at a time in this server; each change prunes old settled steps.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../../config.ts";
import type { StepRecord } from "./needsYouSteps.ts";

export const NEEDS_YOU_STEPS_FILE = "needs-you-steps.json";
const VERSION = 1;
const WHERE = `${NEEDS_YOU_STEPS_FILE} in the server's state folder`;

/** One change of the file at a time in this server, whichever route makes it. */
const writing = Semaphore.makeUnsafe(1);

export type StepsRead =
  | { readonly ok: true; readonly records: ReadonlyArray<StepRecord> }
  | { readonly ok: false; readonly issue: string };

const NO_STEPS: StepsRead = { ok: true, records: [] };

/**
 * Steps an earlier build guessed from a child's result text: never read, so they show nowhere and
 * the next change writes the file without them.
 */
const GUESSED_ASK = "step_child_";

const isRecord = (value: unknown): value is StepRecord => {
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.id === "string" &&
    record.id !== "" &&
    typeof record.threadId === "string" &&
    record.threadId !== "" &&
    typeof record.step === "string" &&
    typeof record.why === "string" &&
    (record.link === undefined || typeof record.link === "string") &&
    (record.code === undefined || typeof record.code === "string") &&
    (record.blocks === undefined || record.blocks === "this_task" || record.blocks === "more") &&
    (record.until === undefined || typeof record.until === "string") &&
    (record.note === undefined || record.note === true) &&
    typeof record.createdAt === "number" &&
    (record.state === "open" || record.state === "done" || record.state === "withdrawn") &&
    (record.settledAt === null || typeof record.settledAt === "number")
  );
};

/** The file's text as steps, or what is wrong with it. */
const decodeSteps = (text: string): StepsRead => {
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
  const steps = "steps" in parsed ? parsed.steps : undefined;
  if (!Array.isArray(steps) || !steps.every(isRecord)) {
    return { ok: false, issue: "its steps are not a list of steps" };
  }
  return { ok: true, records: steps.filter((record) => !record.id.startsWith(GUESSED_ASK)) };
};

const encode = (records: ReadonlyArray<StepRecord>) =>
  `${JSON.stringify({ version: VERSION, steps: records }, null, 2)}\n`;

/** The words for a file that cannot be read. */
const stepsUnreadable = (issue: string) =>
  `The list of steps that need a person (${WHERE}) cannot be read: ${issue}. Fix or remove that file.`;

/** What a change decides: the records to write, or `null` to write nothing; and its answer. */
export interface StepsChange<A> {
  readonly records: ReadonlyArray<StepRecord> | null;
  readonly answer: A;
}

export interface NeedsYouStore {
  /** The steps now; a missing file has none. */
  readonly read: Effect.Effect<StepsRead>;
  /**
   * Reads, applies `change` and writes what it returns, as one step. An unreadable file is not
   * changed: it fails with the reason, as does a write that failed.
   */
  readonly update: <A>(
    change: (records: ReadonlyArray<StepRecord>) => StepsChange<A>,
  ) => Effect.Effect<A, string>;
}

/**
 * The store of this server's state folder. Without the server's config (a test of a part alone)
 * there is no file: no step is listed, and a change fails, so nothing reads as recorded.
 */
export const makeNeedsYouStore: Effect.Effect<NeedsYouStore> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const paths = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) {
    const none: NeedsYouStore = {
      read: Effect.succeed(NO_STEPS),
      update: () => Effect.fail("This server keeps no steps that need a person."),
    };
    return none;
  }
  const fs = fileSystem.value;
  const path = paths.value;
  const filePath = path.join(config.value.stateDir, NEEDS_YOU_STEPS_FILE);
  const read: Effect.Effect<StepsRead> = fs.readFileString(filePath).pipe(
    Effect.map(decodeSteps),
    Effect.catch((error) =>
      error._tag === "PlatformError" && error.reason._tag === "NotFound"
        ? Effect.succeed(NO_STEPS)
        : Effect.succeed<StepsRead>({ ok: false, issue: `it cannot be read (${error.message})` }),
    ),
  );
  const update = <A>(change: (records: ReadonlyArray<StepRecord>) => StepsChange<A>) =>
    writing.withPermits(1)(
      Effect.gen(function* () {
        const loaded = yield* read;
        if (!loaded.ok) return yield* Effect.fail(stepsUnreadable(loaded.issue));
        const decided = change(loaded.records);
        if (decided.records !== null) {
          yield* writeFileStringAtomically({ filePath, contents: encode(decided.records) }).pipe(
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, path),
            Effect.mapError((error) => `${WHERE} could not be written: ${error.message}.`),
          );
        }
        return decided.answer;
      }),
    );
  const store: NeedsYouStore = { read, update };
  return store;
});
