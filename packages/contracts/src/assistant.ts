/**
 * Fork (assistant): the `assistant` settings block. `enabled` (off by default) keeps the thread
 * `threadRoles.assistant` names; `home` names the environment it lives on (fork issue 1598; left
 * out: none named, each server keeps its own). Docs: docs/fork/assistant.md.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { ThreadId, TrimmedNonEmptyString } from "./baseSchemas.ts";

export const AssistantSettings = Schema.Struct({
  enabled: Schema.Boolean.pipe(Schema.withDecodingDefault(Effect.succeed(false))),
  /** The assistant's home environment id; `null` or left out: none named. */
  home: Schema.optionalKey(Schema.NullOr(Schema.String)),
});
export type AssistantSettings = typeof AssistantSettings.Type;

const DEFAULT_ASSISTANT_SETTINGS: AssistantSettings = { enabled: false };

/** The settings file's `assistant`, read leniently: empty `{}` uses the default (`false`); bad values read as off. */
export const AssistantSettingsFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    AssistantSettings,
    SchemaTransformation.transform({
      decode: (raw: unknown): typeof AssistantSettings.Encoded => {
        if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
          return { enabled: false };
        }
        const { enabled, home } = raw as { enabled?: unknown; home?: unknown };
        const named = typeof home === "string" && home.trim() !== "" ? { home: home.trim() } : {};
        return { enabled: enabled === true, ...named };
      },
      encode: (settings: typeof AssistantSettings.Encoded): unknown => settings,
    }),
  ),
  Schema.withDecodingDefault(Effect.succeed(DEFAULT_ASSISTANT_SETTINGS)),
);

/** A save's change: strict, so a bad value is refused; a field left out keeps its value. */
export const AssistantSettingsPatch = Schema.Struct({
  enabled: Schema.optionalKey(Schema.Boolean),
  /** `null` names no home again. */
  home: Schema.optionalKey(Schema.NullOr(TrimmedNonEmptyString)),
});

/** How many fixed ids the keeper tries before it gives up (each deleted one uses up an id). */
const ASSISTANT_THREAD_IDS = 50;

/**
 * The ids the keeper (assistantKeep.ts) gives the threads it makes, in the order it tries them:
 * `t3-assistant`, then `t3-assistant-2`, and so on. Clients read them too: the thread reaches them
 * a moment before the save that names it the assistant.
 */
export const ASSISTANT_KEEPER_THREAD_IDS: ReadonlyArray<ThreadId> = Array.from(
  { length: ASSISTANT_THREAD_IDS },
  (_, index) => ThreadId.make(index === 0 ? "t3-assistant" : `t3-assistant-${index + 1}`),
);

/**
 * Whether this server's assistant lives on another environment: `home` names one and it is not
 * `self`. Such a server makes no assistant and retires the one it kept (assistantKeep.ts).
 */
export const assistantHomeIsElsewhere = (
  settings: { readonly home?: string | null | undefined },
  self: string,
): boolean => settings.home != null && settings.home !== self;
