/**
 * Fork (issue 885, host-tools.md §4.3 rule 9): the agent machine's `hostTools` switches, never the
 * policy. `computers`: per environment id `on`, `off` or `{ offUntil }`; no entry is on. `projects`:
 * those that may use host tools; none by default. A bad value reads as all off, kept as written.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { EnvironmentId, ProjectId } from "./baseSchemas.ts";

/** An ISO 8601 time with a date, a time and a zone (`Z` or an offset), that `Date.parse` reads. */
const ISO_TIME_WITH_ZONE =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/u;

export const HostToolsOffUntilTime = Schema.String.check(
  Schema.makeFilter(
    (value: string) => ISO_TIME_WITH_ZONE.test(value) && Number.isFinite(Date.parse(value)),
    { expected: "an ISO time with a zone, such as 2026-12-01T08:00:00Z" },
  ),
);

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
 * never filled in, so it cannot quietly drop the allowed projects), and never `unreadable`.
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
      decode: (raw: unknown) =>
        decodePatchFields(raw, { onExcessProperty: "error" }).pipe(
          Effect.mapError((error) => error.issue),
          Effect.as(raw as typeof HostToolsPatchFields.Encoded),
        ),
      encode: (value) => Effect.succeed(value as unknown),
    }),
  ),
);
export type HostToolsSettingsPatch = typeof HostToolsSettingsPatch.Type;

/** Why host tools may not be used for one call, as `hostToolsAccess` answers. */
export type HostToolsAccess =
  | { readonly ok: true }
  | {
      readonly ok: false;
      /** `setting`: the value is bad; `computer`: switched off there; `project`: not allowed. */
      readonly kind: "setting" | "computer" | "project";
      readonly reason: string;
      /** `computer` only: the time the computer's `offUntil` ends. */
      readonly until?: string;
    };

/**
 * May a call from `projectId` use host tools on computer `environmentId` at `now` (epoch ms)? A bad
 * setting refuses all; then the computer (off, or off until a time ahead); then the project must be
 * listed (no project: refused). The computer's own pause and kill switch still win there.
 */
export function hostToolsAccess(
  settings: HostToolsSettings,
  input: {
    readonly environmentId: string;
    readonly projectId: string | undefined;
    readonly now: number;
  },
): HostToolsAccess {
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
  return { ok: true };
}
