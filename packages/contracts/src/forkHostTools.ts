/**
 * Fork (issue 885, host-tools.md §4.3 rule 9): the agent machine's `hostTools` switches, never the
 * policy. `computers`: per environment id `on`, `off` or `{ offUntil }`; no entry is on. `projects`:
 * those that may use host tools; none by default. A bad value reads as all off, kept as written.
 * `hostToolsOutsideInput`: threads that, with the threads they start, get the read tools at most.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaIssue from "effect/SchemaIssue";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { EnvironmentId, ProjectId } from "./baseSchemas.ts";

/** An ISO 8601 time with a date, a time and a zone (`Z` or an offset), that `Date.parse` reads. */
const ISO_TIME_WITH_ZONE =
  /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/u;

/** Is `day` a day that month has? `Date.parse` rolls `2027-02-31` over to 3 March instead. */
function isCalendarDay(year: number, month: number, day: number): boolean {
  const leap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1];
  return days !== undefined && day >= 1 && day <= days;
}

export const HostToolsOffUntilTime = Schema.String.check(
  Schema.makeFilter(
    (value: string) => {
      const match = ISO_TIME_WITH_ZONE.exec(value);
      return (
        match !== null &&
        isCalendarDay(Number(match[1]), Number(match[2]), Number(match[3])) &&
        Number.isFinite(Date.parse(value))
      );
    },
    { expected: "an ISO time with a zone on a real day, such as 2026-12-01T08:00:00Z" },
  ),
);

/**
 * Why the raw `computers` keys cannot be used; none when they can. An id is trimmed when read, so a
 * key with edge spaces (`"env "`) would become another key's id and one entry would silently win
 * over the other (an "off" read as "on"). Every key must already be trimmed, which also means no two
 * keys can name one id.
 */
function computerKeysProblem(raw: unknown): string | undefined {
  if (typeof raw !== "object" || raw === null || !Object.hasOwn(raw, "computers")) return undefined;
  const computers: unknown = (raw as { readonly computers: unknown }).computers;
  if (typeof computers !== "object" || computers === null || Array.isArray(computers)) {
    return undefined; // the schema reports the wrong type
  }
  const key = Object.keys(computers).find((id) => id.trim() !== id);
  return key === undefined
    ? undefined
    : `computer id ${JSON.stringify(key)} is not trimmed (write ids without spaces at the ends, each once)`;
}

/** One computer's switch. */
export const HostToolsComputerAvailability = Schema.Union([
  Schema.Literals(["on", "off"]),
  Schema.Struct({ offUntil: HostToolsOffUntilTime }),
]);
export type HostToolsComputerAvailability = typeof HostToolsComputerAvailability.Type;

/** Each project at most once. */
const HostToolsProjects = Schema.Array(ProjectId).check(
  Schema.makeFilter((ids: ReadonlyArray<string>) => new Set(ids).size === ids.length, {
    expected: "each project once",
  }),
);

const HostToolsStored = Schema.Struct({
  computers: Schema.Record(EnvironmentId, HostToolsComputerAvailability).pipe(
    Schema.withDecodingDefault(Effect.succeed({})),
  ),
  projects: HostToolsProjects.pipe(Schema.withDecodingDefault(Effect.succeed([]))),
});

/**
 * The setting as the server holds it. `unreadable` and `problem` are set only when the file's value
 * is bad: the person's text, kept so a save of another setting writes it back unchanged, and why it
 * could not be read. Every computer is then off and no project allowed.
 */
export const HostToolsSettings = Schema.Struct({
  ...HostToolsStored.fields,
  unreadable: Schema.optionalKey(Schema.Unknown),
  problem: Schema.optionalKey(Schema.String),
});
export type HostToolsSettings = typeof HostToolsSettings.Type;

/** No computer switched off, no project allowed. */
export const DEFAULT_HOST_TOOLS_SETTINGS: HostToolsSettings = { computers: {}, projects: [] };

const decodeStoredSync = Schema.decodeUnknownSync(HostToolsStored);

/** Why the file's value cannot be read, on one line; none when it reads. */
function hostToolsProblem(raw: unknown): string | undefined {
  const keys = computerKeysProblem(raw);
  if (keys !== undefined) return keys;
  try {
    // A key nobody defined (a typo such as `computer`) is an error, never dropped.
    decodeStoredSync(raw, { onExcessProperty: "error" });
    return undefined;
  } catch (error) {
    const text = error instanceof Error ? error.message : String(error);
    return text.replaceAll(/\s+/gu, " ").trim().slice(0, 500) || "invalid value";
  }
}

/**
 * The settings file's `hostTools`. A bad value (a hand edit, an unknown key, a bad entry or `null`)
 * reads as every computer off and no project allowed, with a warning; the text is kept in
 * `unreadable` and written back as it was until the key is saved. Reading the written value again
 * gives the same value.
 */
export const HostToolsSettingsFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    HostToolsSettings,
    SchemaTransformation.transformEffect({
      decode: Effect.fn("HostToolsSettingsFromSettingsFile.decode")(function* (raw: unknown) {
        const problem = hostToolsProblem(raw);
        if (problem === undefined) return raw as typeof HostToolsSettings.Encoded;
        yield* Effect.logWarning(
          "settings: invalid hostTools read as every computer off and no project allowed; kept as written until you fix it in settings",
          { problem },
        );
        return { unreadable: raw, problem } as typeof HostToolsSettings.Encoded;
      }),
      encode: (settings) =>
        Effect.succeed("unreadable" in settings ? settings.unreadable : settings),
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed(DEFAULT_HOST_TOOLS_SETTINGS)),
);

/**
 * A save's value, replaced whole: both fields are required (a save that leaves one out is refused,
 * never filled in, so it cannot quietly drop the allowed projects), and never `unreadable`. A
 * computer key that is not trimmed is refused, never merged into another.
 */
const HostToolsPatchFields = Schema.Struct({
  computers: Schema.Record(EnvironmentId, HostToolsComputerAvailability),
  projects: HostToolsProjects,
});
const decodePatchFields = Schema.decodeUnknownEffect(HostToolsPatchFields);

export const HostToolsSettingsPatch = Schema.Unknown.pipe(
  Schema.decodeTo(
    HostToolsPatchFields,
    SchemaTransformation.transformEffect({
      decode: (raw: unknown) => {
        const keys = computerKeysProblem(raw);
        if (keys !== undefined) {
          return Effect.fail(new SchemaIssue.InvalidValue({ message: keys }, raw));
        }
        return decodePatchFields(raw, { onExcessProperty: "error" }).pipe(
          Effect.mapError((error) => error.issue),
          Effect.as(raw as typeof HostToolsPatchFields.Encoded),
        );
      },
      encode: (value) => Effect.succeed(value as unknown),
    }),
  ),
);
export type HostToolsSettingsPatch = typeof HostToolsSettingsPatch.Type;

/**
 * The key that marks every thread outside input. A person may write it; a value that names no
 * thread the check can trust (`null`, a number, a list with a non-text item) reads as it too.
 */
export const HOST_TOOLS_OUTSIDE_INPUT_ALL = "*";

/**
 * The most marks the setting holds. A save that would go over is refused (remove old marks first);
 * no mark is ever dropped to make room, since its thread would get the write tools back.
 */
export const HOST_TOOLS_OUTSIDE_INPUT_MAX = 500;

/** Threads marked outside input (design §4.3 rule 9), by thread id; each gets the read tools at most. */
export const HostToolsOutsideInput = Schema.Record(Schema.String, Schema.Literal(true));
export type HostToolsOutsideInput = typeof HostToolsOutsideInput.Type;

const EVERY_THREAD: HostToolsOutsideInput = { [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true };

/**
 * The file's marks; a mistake marks more, never less. A map: each trimmed non-blank key whose value
 * is not `null` (any other value, `false` too, is marked). A list: its ids. Anything else, or a list
 * with a non-text item: every thread.
 */
function readOutsideInput(raw: unknown): {
  readonly marks: HostToolsOutsideInput;
  readonly problem?: string;
} {
  if (Array.isArray(raw)) {
    if (!raw.every((id) => typeof id === "string")) {
      return { marks: EVERY_THREAD, problem: "a list item is not a thread id" };
    }
    const ids = raw.map((id) => id.trim()).filter((id) => id.length > 0);
    return { marks: Object.fromEntries(ids.map((id) => [id, true as const])), problem: "a list" };
  }
  if (typeof raw !== "object" || raw === null) {
    return { marks: EVERY_THREAD, problem: `${raw === null ? "null" : typeof raw}, not a map` };
  }
  const ids: Array<string> = [];
  const odd: Array<string> = [];
  for (const [key, value] of Object.entries(raw)) {
    if (value === null || value === undefined) continue;
    const id = key.trim();
    if (id.length === 0) continue;
    if (value !== true || id !== key) odd.push(JSON.stringify(key));
    ids.push(id);
  }
  // `Object.fromEntries` defines own keys, so a thread id `__proto__` stays a mark (`marks[id] =`
  // on a plain object would set its prototype instead and drop the mark).
  const marks = Object.fromEntries(ids.map((id) => [id, true as const]));
  return odd.length === 0
    ? { marks }
    : { marks, problem: `read as marked: ${odd.slice(0, 5).join(", ")}` };
}

/**
 * The settings file's `hostToolsOutsideInput`. No key: no thread marked. A value written another way
 * than `{ "<thread id>": true }` is read as {@link readOutsideInput} says, with a warning, and the
 * next save writes the marks it was read as (never fewer).
 */
export const HostToolsOutsideInputFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    HostToolsOutsideInput,
    SchemaTransformation.transformEffect({
      decode: Effect.fn("HostToolsOutsideInputFromSettingsFile.decode")(function* (raw: unknown) {
        const { marks, problem } = readOutsideInput(raw);
        if (problem !== undefined) {
          yield* Effect.logWarning(
            "settings: hostToolsOutsideInput is not a map of thread ids to true; read so that no thread loses its mark",
            { problem, marked: Object.keys(marks).length },
          );
        }
        return marks;
      }),
      encode: (marks) => Effect.succeed(marks as unknown),
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed({})),
);

/** A save's marks, per thread: `true` marks it, `null` removes the mark; ids non-blank and trimmed. */
export const HostToolsOutsideInputPatch = Schema.Record(
  Schema.String,
  Schema.NullOr(Schema.Literal(true)),
).check(
  Schema.makeFilter(
    (marks: { readonly [threadId: string]: unknown }) =>
      Object.keys(marks).every((threadId) => threadId.length > 0 && threadId.trim() === threadId),
    { expected: "thread ids (non-blank, no outer spaces) as keys" },
  ),
);
export type HostToolsOutsideInputPatch = typeof HostToolsOutsideInputPatch.Type;

/**
 * The marked thread `threads` (a lineage's ids) meets first, `*` when every thread is marked, none
 * when no thread of it is marked.
 */
export function hostToolsOutsideInputMark(
  marks: HostToolsOutsideInput,
  threads: ReadonlyArray<string>,
): string | undefined {
  if (Object.hasOwn(marks, HOST_TOOLS_OUTSIDE_INPUT_ALL)) return HOST_TOOLS_OUTSIDE_INPUT_ALL;
  return threads.find((threadId) => Object.hasOwn(marks, threadId));
}

/**
 * A call's thread and the threads above it, as the server reads them from its store. A thread with
 * no parent (`t3_thread_launch`, `create_threads`) carries its starter's mark on itself, set before
 * it is made; a child (`delegate_task`) and a fork reach their starter's through this list.
 */
export interface HostToolsLineage {
  /** The calling thread, then its parent, and so on up; empty when the call names no thread. */
  readonly threads: ReadonlyArray<string>;
  /**
   * False when the list stops at a thread that cannot be read (its id is the last one), repeats or
   * is past the lineage limit: the marks above it cannot be checked, so a write is refused. A
   * deleted thread the store still has is read through (its mark moved to its live children).
   */
  readonly complete: boolean;
}

/** Why host tools may not be used for one call, as `hostToolsAccess` answers. */
export type HostToolsAccess =
  | { readonly ok: true }
  | {
      readonly ok: false;
      /**
       * `time`: `now` is not a finite time, so no switch can be checked; `setting`: the value is
       * bad; `computer`: switched off there; `project`: not allowed; `outsideInput`: a write tool
       * from a thread marked outside input (or one started under such a thread), from no thread,
       * or from a thread with an unreadable thread above it.
       */
      readonly kind: "time" | "setting" | "computer" | "project" | "outsideInput";
      readonly reason: string;
      /** `computer` only: the time the computer's `offUntil` ends. */
      readonly until?: string;
      /**
       * `outsideInput` only: the marked thread (`*`: every thread), or the unreadable one
       * above the caller; absent when no thread was named.
       */
      readonly thread?: string;
    };

// The routes that carry a mark to what a thread starts, and the ones not covered
// (`t3_thread_send`, `merge_back`), are in the server's `fork/outsideInputMarks.ts`.
/**
 * May a call from `projectId` use host tools on `environmentId` at `now` (epoch ms)? In order: a
 * finite `now`, a readable setting, the computer, the project, then for a non-`read` tool a named
 * thread with no mark up its `lineage` (an unreadable one above counts while any thread is marked).
 * The computer's own pause and kill switch still win there.
 */
export function hostToolsAccess(
  settings: HostToolsSettings,
  input: {
    readonly environmentId: string;
    readonly projectId: string | undefined;
    readonly now: number;
    /** The tool's kind (design §9): `read` tools only read; every other tool counts as a write. */
    readonly tool: "read" | "write";
    /** The calling thread and the threads above it. */
    readonly lineage: HostToolsLineage;
    /** The `hostToolsOutsideInput` setting. */
    readonly outsideInput: HostToolsOutsideInput;
  },
): HostToolsAccess {
  if (!Number.isFinite(input.now)) {
    return {
      ok: false,
      kind: "time",
      reason: `host tools need the current time to check the switches; got ${String(input.now)}`,
    };
  }
  if (Object.hasOwn(settings, "unreadable")) {
    return {
      ok: false,
      kind: "setting",
      reason: `the hostTools setting is not valid (${settings.problem ?? "invalid value"}); fix it in Settings`,
    };
  }
  const computer = Object.hasOwn(settings.computers, input.environmentId)
    ? settings.computers[input.environmentId as EnvironmentId]
    : undefined;
  if (computer === "off") {
    return {
      ok: false,
      kind: "computer",
      reason: `host tools are off for computer ${input.environmentId} in Settings`,
    };
  }
  if (typeof computer === "object" && Date.parse(computer.offUntil) > input.now) {
    return {
      ok: false,
      kind: "computer",
      reason: `host tools are off for computer ${input.environmentId} until ${computer.offUntil}`,
      until: computer.offUntil,
    };
  }
  if (input.projectId === undefined || !settings.projects.includes(input.projectId as ProjectId)) {
    return {
      ok: false,
      kind: "project",
      reason:
        input.projectId === undefined
          ? "host tools need a project that may use them; this call has none"
          : `project ${input.projectId} may not use host tools; turn them on for it in Settings`,
    };
  }
  if (input.tool !== "read") {
    const { threads, complete } = input.lineage;
    if (threads.length === 0) {
      return {
        ok: false,
        kind: "outsideInput",
        reason:
          "a host tool that writes needs the calling thread, to check its outside input mark; this call names none",
      };
    }
    const thread = hostToolsOutsideInputMark(input.outsideInput, threads);
    if (thread !== undefined) {
      return {
        ok: false,
        kind: "outsideInput",
        reason:
          thread === HOST_TOOLS_OUTSIDE_INPUT_ALL
            ? "every thread is marked outside input in Settings, so host tools may only read"
            : thread === threads[0]
              ? `thread ${thread} is marked outside input, so its host tools may only read`
              : `thread ${thread} is marked outside input and this call comes from a thread it started (${threads[0]}), so host tools may only read`,
        thread,
      };
    }
    if (!complete && Object.keys(input.outsideInput).length > 0) {
      const cut = threads[threads.length - 1]!;
      return {
        ok: false,
        kind: "outsideInput",
        reason: `thread ${cut}, above the calling thread, cannot be read, so its outside input mark cannot be checked; host tools may only read`,
        thread: cut,
      };
    }
  }
  return { ok: true };
}
