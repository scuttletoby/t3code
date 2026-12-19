/**
 * Fork: built-in default instances removed by `removedBuiltInProviderInstances`. Upstream adds each
 * driver's default back on every start; a listed id is not added back, its stored entry is dropped
 * and it reads as off everywhere. Taking it off the list brings the default back.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaTransformation from "effect/SchemaTransformation";

import { ProviderInstanceId } from "./providerInstance.ts";

/** A save is strict: an id that is not an instance id, or one listed twice, is refused. */
export const RemovedBuiltInProviderInstances = Schema.Array(ProviderInstanceId).check(
  Schema.makeFilter((ids) => new Set(ids).size === ids.length, {
    expected: "each instance listed once",
  }),
);
export type RemovedBuiltInProviderInstances = typeof RemovedBuiltInProviderInstances.Type;

const isProviderInstanceId = Schema.is(ProviderInstanceId);

/** The ids a settings file's raw value lists: instance ids only, each once; anything else none. */
export const readRemovedBuiltInProviderInstances = (
  raw: unknown,
): RemovedBuiltInProviderInstances =>
  Array.isArray(raw) ? [...new Set(raw.filter(isProviderInstanceId))] : [];

/**
 * The file's value read leniently with a warning: an entry that is not an instance id, or a repeat,
 * is dropped, and a value that is not a list reads as empty (nothing removed), so the rest of the
 * file still loads.
 */
export const RemovedBuiltInProviderInstancesFromSettingsFile = Schema.Unknown.pipe(
  Schema.decodeTo(
    Schema.toType(RemovedBuiltInProviderInstances),
    SchemaTransformation.transformEffect({
      decode: Effect.fn("RemovedBuiltInProviderInstances.decode")(function* (raw: unknown) {
        const ids = readRemovedBuiltInProviderInstances(raw);
        if (!Array.isArray(raw) || raw.length !== ids.length) {
          yield* Effect.logWarning(
            "settings: removedBuiltInProviderInstances entries that are not provider instance ids, or repeats, are ignored (that instance is not removed); the next settings save writes the cleaned list back to the file",
            { value: raw },
          );
        }
        return ids;
      }),
      encode: (ids) => Effect.succeed(ids as unknown),
    }),
  ),
);

/** Whether `instanceId` is one the settings remove; takes any settings shape (a `Pick` too). */
export const isRemovedBuiltInProviderInstance = (settings: object, instanceId: string): boolean => {
  const removed = (settings as { readonly removedBuiltInProviderInstances?: unknown })
    .removedBuiltInProviderInstances;
  return Array.isArray(removed) && removed.includes(instanceId);
};

/** `providerInstances` without the removed ids' entries; the same object when none is stored. */
export const withoutRemovedProviderInstances = <
  S extends { readonly providerInstances: Readonly<Record<string, unknown>> },
>(
  settings: S,
): S => {
  const removed = Object.keys(settings.providerInstances).filter((id) =>
    isRemovedBuiltInProviderInstance(settings, id),
  );
  if (removed.length === 0) return settings;
  const providerInstances = { ...settings.providerInstances };
  for (const id of removed) delete providerInstances[id];
  return { ...settings, providerInstances };
};

/** Why a save that stores an entry for a removed id is refused, or `undefined`. */
export const removedProviderInstanceSaveProblem = (settings: {
  readonly providerInstances: Readonly<Record<string, unknown>>;
}): string | undefined => {
  const stored = Object.keys(settings.providerInstances).find((id) =>
    isRemovedBuiltInProviderInstance(settings, id),
  );
  return stored === undefined
    ? undefined
    : `Provider instance "${stored}" is in removedBuiltInProviderInstances; take it off that list before adding it back.`;
};
