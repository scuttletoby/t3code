/**
 * Fork: the server's save check and sparse-write helper for fork settings. A refused save fails
 * with `ServerSettingsError` (`normalize`), its cause a `ForkSettingsWriteError`. `keepSparse`
 * preserves reload semantics for `handoff`, `agentSlots` and top-level intervals without
 * overwriting managed defaults.
 */
import { ServerSettings, ServerSettingsError } from "@t3tools/contracts";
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

export { inactiveAutomation, prepareDefaults } from "./installDefaults.ts";

const SPARSE_DEFAULT_KEYS = [
  "handoff",
  "waitFor",
  "agentSlots",
  "reviewRules",
  "modelPolicy",
  "placement",
  "stopFinishedChildren",
] as const;
type SparseDefaultKey = (typeof SPARSE_DEFAULT_KEYS)[number];

const decodeSparseReviewRules = Schema.decodeUnknownSync(
  Schema.Struct({ reviewRules: ServerSettings.fields.reviewRules }),
);
const decodeSparseHandoff = Schema.decodeUnknownSync(
  Schema.Struct({ handoff: ServerSettings.fields.handoff }),
);
const decodeSparseWaitFor = Schema.decodeUnknownSync(
  Schema.Struct({ waitFor: ServerSettings.fields.waitFor }),
);
const decodeSparseAgentSlots = Schema.decodeUnknownSync(
  Schema.Struct({ agentSlots: ServerSettings.fields.agentSlots }),
);
const decodeSparseModelPolicy = Schema.decodeUnknownSync(
  Schema.Struct({ modelPolicy: ServerSettings.fields.modelPolicy }),
);
const decodeSparsePlacement = Schema.decodeUnknownSync(
  Schema.Struct({ placement: ServerSettings.fields.placement }),
);
const decodeSparseStopFinishedChildren = Schema.decodeUnknownSync(
  Schema.Struct({ stopFinishedChildren: ServerSettings.fields.stopFinishedChildren }),
);

const SPARSE_FIELD_DECODERS: {
  readonly [K in SparseDefaultKey]: (input: unknown) => ServerSettings[K];
} = {
  reviewRules: (input) => decodeSparseReviewRules(input).reviewRules,
  handoff: (input) => decodeSparseHandoff(input).handoff,
  waitFor: (input) => decodeSparseWaitFor(input).waitFor,
  agentSlots: (input) => decodeSparseAgentSlots(input).agentSlots,
  modelPolicy: (input) => decodeSparseModelPolicy(input).modelPolicy,
  placement: (input) => decodeSparsePlacement(input).placement,
  stopFinishedChildren: (input) => decodeSparseStopFinishedChildren(input).stopFinishedChildren,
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
  // An older writer drops this key. Keep it even for an explicit switch back to automatic
  // so a later upgrade can distinguish a sparse downgrade save from the current writer.
  const stored = yield* readStored;
  if (isRecord(stored) && Object.hasOwn(stored, "accountFailover")) {
    stripped.accountFailover = settings.accountFailover;
  }
  const effective =
    managed.keepStored === undefined
      ? stripped
      : managed.keepStored(stripped, settings, stored, () => false);
  if (!isRecord(effective)) return;

  for (const key of SPARSE_DEFAULT_KEYS) {
    if (
      (key === "reviewRules" && "unreadable" in settings.reviewRules) ||
      (key === "modelPolicy" && "unreadable" in settings.modelPolicy) ||
      (key === "placement" && "unreadable" in settings.placement)
    ) {
      continue;
    }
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
 * Test settings deep-merge overrides into the defaults. Keep Durations intact and replace a
 * policy as a whole, like a real save, so custom rows never inherit built-in cost advice.
 */
export const wholeTestOverrides = (overrides: object): Record<string, unknown> =>
  Object.fromEntries(
    Object.entries(overrides).filter(
      ([key, value]) =>
        Duration.isDuration(value) || (key === "modelPolicy" && value !== undefined),
    ),
  );
