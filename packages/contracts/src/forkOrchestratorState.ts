/**
 * Fork (issue 851): `orchestratorState`, commands whose output T3 adds to a thread's state
 * (`state_now` and part 1 of the handoff message), each under its name. None by default, as
 * upstream: no command runs.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { TrimmedNonEmptyString } from "./baseSchemas.ts";

/** At most this many sources: each read of the state runs every one. */
export const ORCHESTRATOR_STATE_SOURCES_MAX = 8;

export const OrchestratorStateSource = Schema.Struct({
  /** The heading its output goes under; one line. */
  name: TrimmedNonEmptyString.check(Schema.isMaxLength(60), Schema.isPattern(/^[^\r\n]*$/u)),
  /**
   * Program and fixed arguments, run without a shell in the thread's project folder, as the
   * handoff's `command` is. It must only read: every read of the state runs it again.
   */
  command: Schema.Array(TrimmedNonEmptyString).check(Schema.isMinLength(1)),
});
export type OrchestratorStateSource = typeof OrchestratorStateSource.Type;

export const OrchestratorStateSettings = Schema.Struct({
  sources: Schema.Array(OrchestratorStateSource)
    .check(
      Schema.isMaxLength(ORCHESTRATOR_STATE_SOURCES_MAX),
      Schema.makeFilter(
        (sources: ReadonlyArray<{ readonly name: string }>) =>
          new Set(sources.map((source) => source.name)).size === sources.length,
        { expected: "each source name once" },
      ),
    )
    .pipe(Schema.withDecodingDefault(Effect.succeed([]))),
});
export type OrchestratorStateSettings = typeof OrchestratorStateSettings.Type;

export const DEFAULT_ORCHESTRATOR_STATE_SETTINGS: OrchestratorStateSettings = { sources: [] };

const decodeOption = Schema.decodeUnknownOption(OrchestratorStateSettings);
/** Also refuses an unknown field, nested ones too: a typo would else be dropped quietly. */
const isStrict = (raw: unknown) => decodeOption(raw, { onExcessProperty: "error" })._tag === "Some";

/** A save's value: refused when bad, also for a field this build does not know. */
export const OrchestratorStateSettingsPatch = Schema.Unknown.check(
  Schema.makeFilter(isStrict, {
    expected: "orchestratorState settings with only the fields this build knows",
  }),
).pipe(
  Schema.decodeTo(
    OrchestratorStateSettings,
    SchemaTransformation.transformEffect({
      decode: (raw: unknown) => Effect.succeed(raw as typeof OrchestratorStateSettings.Encoded),
      encode: (settings) => Effect.succeed(settings as unknown),
    }),
  ),
);

/**
 * The settings file's value. A bad one (also an unknown field, as from a newer build) reads as no
 * sources with a warning; the rest of the file still loads, and the next save replaces it.
 */
export const OrchestratorStateSettingsFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    OrchestratorStateSettings,
    SchemaTransformation.transformEffect({
      decode: Effect.fn("OrchestratorStateSettingsFromSettingsFile.decode")(function* (
        raw: unknown,
      ) {
        if (isStrict(raw)) return raw as typeof OrchestratorStateSettings.Encoded;
        yield* Effect.logWarning(
          "settings: invalid orchestratorState settings read as no sources; the next settings save replaces them",
        );
        return {};
      }),
      encode: (settings) => Effect.succeed(settings as unknown),
    }),
  ),
);
