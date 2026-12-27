/**
 * Fork: the server's save check and sparse-write helper for fork settings. A refused save fails
 * with `ServerSettingsError` (`normalize`), its cause a `ForkSettingsWriteError`. `keepSparse`
 * preserves reload semantics for `handoff`, `agentSlots` and top-level intervals without
 * overwriting managed defaults.
 */
import { ServerSettings, ServerSettingsError } from "@t3tools/contracts/settings";
import {
  ForkSettingsWriteError,
  forkSettingsWriteProblem,
  placementFactsCommandSaveProblem,
  playtestProgramProblem,
} from "@t3tools/shared/forkSettingsPatch";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import type { ManagedSettings } from "../policy/managedSettings.ts";
import { assistantPointerSaveProblem } from "./assistantKeep.ts";
import { handoffCommandSaveProblem } from "./handoff/handoffCommandSaveCheck.ts";
import { threadRolePassSaveProblem } from "./threadRolePass.ts";
import { threadRolesSaveProblem } from "./threadRoleTargets.ts";

export { prepareDefaults } from "./installDefaults.ts";

const SPARSE_DEFAULT_KEYS = ["handoff", "agentSlots", "reviewRules"] as const;
type SparseDefaultKey = (typeof SPARSE_DEFAULT_KEYS)[number];

const decodeSparseReviewRules = Schema.decodeUnknownSync(
  Schema.Struct({ reviewRules: ServerSettings.fields.reviewRules }),
);
const decodeSparseHandoff = Schema.decodeUnknownSync(
  Schema.Struct({ handoff: ServerSettings.fields.handoff }),
);
const decodeSparseAgentSlots = Schema.decodeUnknownSync(
  Schema.Struct({ agentSlots: ServerSettings.fields.agentSlots }),
);

const SPARSE_FIELD_DECODERS: {
  readonly [K in SparseDefaultKey]: (input: unknown) => ServerSettings[K];
} = {
  reviewRules: (input) => decodeSparseReviewRules(input).reviewRules,
  handoff: (input) => decodeSparseHandoff(input).handoff,
  agentSlots: (input) => decodeSparseAgentSlots(input).agentSlots,
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

const jsonEqual = (left: unknown, right: unknown): boolean => {
  if (Object.is(left, right)) return true;
  if (Array.isArray(left) && Array.isArray(right)) {
    return (
      left.length === right.length && left.every((item, index) => jsonEqual(item, right[index]))
    );
  }
  if (!isRecord(left) || !isRecord(right)) return false;
  const leftKeys = Object.keys(left).filter((key) => left[key] !== undefined);
  const rightKeys = Object.keys(right).filter((key) => right[key] !== undefined);
  return (
    leftKeys.length === rightKeys.length &&
    leftKeys.every((key) => jsonEqual(left[key], right[key]))
  );
};

/**
 * Re-attaches only fields stripped by `stripDefaultServerSettings` whose omission would decode to
 * a different value on reload under `managed.withDefaults` (for fork blocks whose fresh absent-key
 * defaults differ from their legacy sparse-object field defaults: `handoff`, `reviewRules` and `agentSlots`).
 * Inherited managed policy defaults stay omitted, and schema encoders stay pure identity functions.
 */
export const keepSparse = Effect.fn("ForkSettingsWrite.keepSparse")(function* (
  stripped: unknown,
  settings: ServerSettings,
  managed: ManagedSettings,
  readStored: Effect.Effect<unknown, ServerSettingsError>,
) {
  if (!isRecord(stripped)) return;
  // Upstream's strip diffs a Duration it does not list as atomic field by field, which no longer
  // encodes: every top-level interval that differs from its default is written whole.
  for (const [key, value] of Object.entries(settings))
    if (Duration.isDuration(value) && key in stripped) stripped[key] = value;
  const effective =
    managed.keepStored === undefined
      ? stripped
      : managed.keepStored(stripped, settings, yield* readStored, () => false);
  if (!isRecord(effective)) return;

  for (const key of SPARSE_DEFAULT_KEYS) {
    if (key === "reviewRules" && "unreadable" in settings.reviewRules) continue;
    const target = settings[key] as unknown as Record<string, unknown>;
    const candidate = effective[key];
    const probe = candidate === undefined ? {} : { [key]: candidate };
    const decoded = SPARSE_FIELD_DECODERS[key](managed.withDefaults(probe));
    if (jsonEqual(decoded, target)) continue;

    // Presence switches decoding from the fresh absent-key default to the legacy struct defaults.
    const baseEffective = isRecord(candidate) ? { ...candidate } : {};
    const decodedPresent = SPARSE_FIELD_DECODERS[key](
      managed.withDefaults({ [key]: baseEffective }),
    ) as unknown as Record<string, unknown>;
    const baseStripped = isRecord(stripped[key]) ? { ...stripped[key] } : {};
    for (const field of Object.keys(target)) {
      if (target[field] !== undefined && !jsonEqual(decodedPresent[field], target[field])) {
        baseStripped[field] = target[field];
      }
    }
    stripped[key] = baseStripped;
  }
});

/** Fails when saving `next` over `current` would bring in a fork setting or interval that cannot apply. */
export const check = Effect.fn("ForkSettingsWrite.check")(function* (
  current: ServerSettings,
  next: ServerSettings,
  settingsPath: string,
) {
  const platform = yield* HostProcess.Platform;
  const problem =
    forkSettingsWriteProblem(current, next) ??
    playtestProgramProblem(current, next, platform) ??
    placementFactsCommandSaveProblem(current, next, platform) ??
    // Reads the files a new handoff command names (fork/handoff/handoffCommandSaveCheck.ts).
    (yield* handoffCommandSaveProblem(current, next, platform).pipe(
      Effect.provide(NodeServices.layer),
    )) ??
    // A role pass (role_pass) only over settings that still name its thread (fork/threadRolePass.ts).
    (yield* threadRolePassSaveProblem(current, next)) ??
    // While the assistant is on, only its keeper moves its pointer (fork/assistantKeep.ts).
    (yield* assistantPointerSaveProblem(current, next)) ??
    // Reads the threads a new role pointer names, so it runs last (fork/threadRoleTargets.ts).
    (yield* threadRolesSaveProblem(current, next));
  if (problem === undefined) return;
  return yield* new ServerSettingsError({
    settingsPath,
    operation: "normalize",
    cause: new ForkSettingsWriteError({ problem }),
  });
});

/**
 * The top-level Duration values of test settings overrides, kept whole. Upstream's test settings
 * deep-merge overrides into the defaults, and that merge spreads a Duration into a plain object
 * that no longer decodes; upstream lifts its own Duration settings out first, and the fork's come
 * back whole through this. A save's atomic keys take the defaults' Durations through it too.
 */
export const wholeDurations = (overrides: object): Record<string, Duration.Duration> =>
  Object.fromEntries(Object.entries(overrides).filter(([, value]) => Duration.isDuration(value)));
