/**
 * Fork: the gate in front of git. A repository's settings name programs (core.fsmonitor, hooks, ...)
 * that git runs as the person, who can read a protected project. So while one is recorded, git and
 * the tools that call it start only where a protected project's settings decide.
 */
import { type VcsProcessSpawnError, VcsRepositoryDetectionError } from "@t3tools/contracts";
import * as Cache from "effect/Cache";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Latch from "effect/Latch";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as Redacted from "effect/Redacted";
import * as Schema from "effect/Schema";
import type * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import type { ProtectedRecord, Protection } from "./protectedRecord.ts";

/** Its message is the sentence a person reads. */
class RepositoryRefusedError extends Schema.TaggedError<RepositoryRefusedError>()(
  "RepositoryRefusedError",
  { reason: Schema.String },
) {
  override get message(): string {
    return this.reason;
  }
}

/** Programs of git hosts. They ask git about the folder they run in, and only if it is a repository. */
const HOST_TOOLS = new Set(["az", "cafe", "fj", "gh", "glab", "gt", "src"]);
const REPOSITORY_PROGRAMS = new Set(["git", "jj", ...HOST_TOOLS]);
/** They start no program that a folder names. */
const HARMLESS = new Set(["--version", "version", "var"]);
/** git's options before the command that take the next word as their value. */
const TAKES_VALUE = new Set(["-c", "--namespace", "--config-env", "--attr-source", "--work-tree"]);

type Word = string | Redacted.Redacted<string>;
const plain = (word: Word) => (Redacted.isRedacted(word) ? Redacted.value(word) : word);
const programName = (word: string) =>
  word
    .replace(/^.*[\\/]/, "")
    .replace(/\.(exe|cmd|bat|com)$/i, "")
    .toLowerCase();

export interface RepositoryStart {
  readonly program: string;
  /** Each step git goes before it looks for the repository (`-C`), from the program's own folder. */
  readonly steps: ReadonlyArray<string>;
  /** The repository's own folder, when the start names it. */
  readonly gitDir: string | undefined;
  readonly harmless: boolean;
}

/** What a start asks of a repository, or undefined for any other program. */
export const repositoryStart = (
  command: ChildProcess.StandardCommand,
): RepositoryStart | undefined => {
  let words = [command.command, ...command.args.map(plain)];
  // Through Windows' shell the words come quoted.
  if (command.options.shell) words = words.map((word) => word.replace(/[\^"]/g, ""));
  // `sh -c "<one line>; exec \"$@\"" git git status`: what runs are the words behind the line.
  if (words[1] === "-c" && /^(ba|da|z)?sh$/.test(programName(words[0]!))) words = words.slice(4);
  const program = programName(words[0] ?? "");
  if (!REPOSITORY_PROGRAMS.has(program)) return undefined;
  const steps: Array<string> = [];
  const { env, extendEnv } = command.options;
  const given =
    env !== undefined && (extendEnv !== true || Object.hasOwn(env, "GIT_DIR"))
      ? env.GIT_DIR
      : process.env.GIT_DIR;
  let gitDir = given === undefined ? undefined : plain(given);
  let at = 1;
  for (; program === "git" && at < words.length; at++) {
    const word = words[at]!;
    if (word === "-C") steps.push(words[++at] ?? "");
    else if (word === "--git-dir") gitDir = words[++at] ?? "";
    else if (word.startsWith("--git-dir=")) gitDir = word.slice("--git-dir=".length);
    else if (TAKES_VALUE.has(word)) at++;
    else if (!word.startsWith("-") || HARMLESS.has(word)) break;
  }
  return { program, steps, gitDir, harmless: HARMLESS.has(words[at] ?? "") };
};

/** The record as the loaded policy has it. A start of git waits until the policy was read. */
export interface KnownRecord {
  readonly read: Latch.Latch;
  refusal:
    | ((command: ChildProcess.StandardCommand) => Effect.Effect<string | undefined>)
    | undefined;
}
export const RepositoryGate = Context.Reference<KnownRecord>(
  "t3/fork/protectedRepositories/RepositoryGate",
  { defaultValue: () => ({ read: Latch.makeUnsafe(false), refusal: undefined }) },
);

/**
 * The folder a repository's settings are in: its own, or for a worktree the one of the repository it
 * belongs to. Undefined: git would find none from here.
 */
const settingsFolder = Effect.fnUntraced(function* (folder: string, gitDir: string | undefined) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const read = (file: string) =>
    fs.readFileString(file).pipe(
      Effect.map((text) => text.trim()),
      Effect.orElseSucceed(() => undefined),
    );
  const isThere = (file: string) => fs.exists(file).pipe(Effect.orElseSucceed(() => true));
  const common = Effect.fnUntraced(function* (own: string) {
    const other = yield* read(path.join(own, "commondir"));
    const found = other ? path.resolve(own, other) : own;
    return yield* fs.realPath(found).pipe(Effect.orElseSucceed(() => found));
  });
  if (gitDir !== undefined) return yield* common(path.resolve(folder, gitDir));
  let at = yield* fs.realPath(folder).pipe(Effect.orElseSucceed(() => path.resolve(folder)));
  for (;;) {
    const entry = path.join(at, ".git");
    const link = /^gitdir: (.+)$/s.exec((yield* read(entry)) ?? "")?.[1];
    if (link !== undefined) return yield* common(path.resolve(at, link));
    if (yield* isThere(path.join(entry, "HEAD"))) return yield* common(entry);
    // A bare repository is the folder itself.
    if ((yield* isThere(path.join(at, "HEAD"))) && (yield* isThere(path.join(at, "objects"))))
      return yield* common(at);
    const above = path.dirname(at);
    if (above === at) return undefined;
    at = above;
  }
});

const judge = Effect.fnUntraced(function* (record: ProtectedRecord) {
  if (record.kind === "none") return undefined;
  const files = yield* Effect.context<FileSystem.FileSystem | Path.Path>();
  const path = yield* Path.Path;
  if (record.kind === "free-time") {
    // The system keeps this account out of the protected projects, so any repository may name its
    // programs; they are still agents' programs, and wait for Work's pass. Asked anew at each start.
    return Effect.fn("ProtectedRepositories.freeTimeRefusal")(function* (
      command: ChildProcess.StandardCommand,
    ) {
      const start = repositoryStart(command);
      if (start === undefined || start.harmless) return undefined;
      const waits = yield* record.desk.refusal;
      if (waits === undefined || !HOST_TOOLS.has(start.program)) return waits;
      const folder = path.resolve(command.options.cwd ?? process.cwd(), ...start.steps);
      return (yield* settingsFolder(folder, start.gitDir)) === undefined ? undefined : waits;
    }, Effect.provide(files));
  }
  // T3 reads a repository with many short starts, and each look asks the system about the folder.
  const looked = yield* Cache.makeWith<string, Protection>(
    (folder) =>
      record.kind === "recorded"
        ? record.protectionAt(folder)
        : Effect.succeed({ kind: "refused", reason: record.reason, noProject: true }),
    {
      capacity: 256,
      timeToLive: Exit.match({
        onSuccess: ({ kind }) => (kind === "protected" ? "30 seconds" : "2 seconds"),
        onFailure: () => 0,
      }),
    },
  );
  return Effect.fn("ProtectedRepositories.refusal")(function* (
    command: ChildProcess.StandardCommand,
  ) {
    const start = repositoryStart(command);
    if (start === undefined || start.harmless) return undefined;
    const folder = path.resolve(command.options.cwd ?? process.cwd(), ...start.steps);
    const own = yield* Cache.get(looked, folder);
    if (own.kind === "refused" && own.noProject !== true) return own.reason;
    // A worktree T3 just made belongs to no project yet, but its settings are the repository's.
    const settings = yield* settingsFolder(folder, start.gitDir);
    if (settings === undefined)
      return own.kind === "protected" || HOST_TOOLS.has(start.program) ? undefined : own.reason;
    const decides = yield* Cache.get(looked, settings);
    return decides.kind === "refused" ? decides.reason : undefined;
  }, Effect.provide(files));
});

/** Tells the gate what the loaded policy says. Until then a start of git waits. */
export const knowRecord = Effect.fn("ProtectedRepositories.knowRecord")(function* (
  record: ProtectedRecord,
) {
  const gate = yield* RepositoryGate;
  gate.refusal = yield* judge(record);
  yield* gate.read.open;
});

const isRefusal = Schema.is(RepositoryRefusedError);

/** Whether a program did not start because of this gate, and the sentence that says so. */
export const refusedStart = (error: unknown): string | undefined => {
  for (let at = error; at instanceof Error; at = at.cause) if (isRefusal(at)) return at.reason;
  return undefined;
};

export const isRefusedStart = (error: unknown) => refusedStart(error) !== undefined;

/**
 * For upstream's look for a repository: one that is refused reads as none wherever T3 only shows or
 * refreshes something, without a word in the log, and a person's own action gets the sentence.
 */
export const refusedRepository = (error: VcsProcessSpawnError) => {
  const reason = refusedStart(error);
  return reason === undefined
    ? Effect.fail(error)
    : Effect.fail(
        new VcsRepositoryDetectionError({
          operation: error.operation,
          cwd: error.cwd,
          detail: reason,
          cause: error,
        }),
      );
};

const refuse = (command: ChildProcess.StandardCommand, reason: string) =>
  PlatformError.systemError({
    _tag: "PermissionDenied",
    module: "ChildProcess",
    method: "spawn",
    description: reason,
    pathOrDescriptor: command.command,
    cause: new RepositoryRefusedError({ reason }),
  });

/** The same way to start programs, with the gate in front of git. */
export const gatedSpawner = (
  native: ChildProcessSpawner.ChildProcessSpawner["Service"],
  gate: KnownRecord,
) => {
  const check = (
    command: ChildProcess.Command,
  ): Effect.Effect<void, PlatformError.PlatformError> => {
    if (command._tag === "PipedCommand")
      return Effect.andThen(check(command.left), check(command.right));
    if (repositoryStart(command) === undefined) return Effect.void;
    return gate.read.await.pipe(
      Effect.andThen(Effect.suspend(() => gate.refusal?.(command) ?? Effect.undefined)),
      Effect.flatMap((reason) =>
        reason === undefined ? Effect.void : Effect.fail(refuse(command, reason)),
      ),
    );
  };
  return ChildProcessSpawner.make((command) =>
    Effect.flatMap(check(command), () => native.spawn(command)),
  );
};
