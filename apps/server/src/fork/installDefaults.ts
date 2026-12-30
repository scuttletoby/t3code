import { ServerSettingsError } from "@t3tools/contracts/settings";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { fromJsonStringPretty, fromLenientJson } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";

import type { ManagedSettings } from "../policy/managedSettings.ts";

const beforeSupervised = {
  defaultRuntimeMode: "full-access",
  activityProbe: true,
  reviewRules: { preset: "recommended" },
  handoff: { mode: "off", roles: "handoff", source: "agent" },
} as const;

const beforeHandsOn = {
  proactiveDelegation: true,
  continueThreadsAfterServerUpdate: true,
} as const;

export const supervisedMarker = (settingsPath: string) => settingsPath + ".defaults-2955";
export const defaultsMarker = (settingsPath: string) => settingsPath + ".defaults-3231";

/** Web CLI bootstraps the requested folder. New homes leave thread creation to the person. */
export const skipWelcomeThread = Effect.fn("ForkSettings.skipWelcomeThread")(
  function* (settingsPath: string) {
    const fs = yield* FileSystem.FileSystem;
    const marker = defaultsMarker(settingsPath);
    return (yield* fs.exists(marker)) && (yield* fs.readFileString(marker)) === "new\n";
  },
  Effect.orElseSucceed(() => true),
);

const parse = Schema.decodeUnknownEffect(fromLenientJson(Schema.Unknown));
const encode = Schema.encodeEffect(fromJsonStringPretty(Schema.Unknown));

/** Keep whole saved blocks. In particular a saved handoff without a source never paid for notes. */
export function withPreviousDefaults(
  saved: unknown,
  managed: ManagedSettings,
  supervised: boolean,
) {
  if (!saved || typeof saved !== "object" || Array.isArray(saved)) return saved;
  const inherited = managed.withDefaults(saved) as Record<string, unknown>;
  const previous = supervised ? beforeHandsOn : { ...beforeSupervised, ...beforeHandsOn };
  const missing = Object.entries(previous).filter(([key]) => !Object.hasOwn(inherited, key));
  const pinned: Record<string, unknown> = Object.fromEntries(missing);
  // Sparse saves omitted enabled even when other fields were set. Keep those fields and
  // explicit false values. Never copy a policy's other fields into the person's file.
  for (const key of ["assistant", "waitFor"]) {
    const block = inherited[key];
    if (
      block === undefined ||
      (block !== null &&
        typeof block === "object" &&
        !Array.isArray(block) &&
        !Object.hasOwn(block, "enabled"))
    ) {
      pinned[key] = { ...(saved as Record<string, object>)[key], enabled: true };
    }
  }
  return Object.keys(pinned).length === 0 ? saved : { ...saved, ...pinned };
}

export const prepareDefaults = Effect.fn("ForkSettings.prepareDefaults")(function* (
  settingsPath: string,
  managed: ManagedSettings,
) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const sql = yield* SqlClient.SqlClient;
  const marker = defaultsMarker(settingsPath);
  const write = (filePath: string, contents: string) =>
    writeFileStringAtomically({ filePath, contents }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.mapError(
        (cause) => new ServerSettingsError({ settingsPath, operation: "write-file", cause }),
      ),
    );
  return Effect.fn("ForkSettings.preserveDefaults")(
    function* (valid: (raw: string) => boolean) {
      if (yield* fs.exists(marker)) return;
      const supervised = yield* fs.exists(supervisedMarker(settingsPath));
      const present = yield* fs.exists(settingsPath);
      // Opening SQLite creates files and tables even on a failed first start. Only saved work counts.
      const existing =
        supervised ||
        present ||
        (yield* sql<{ used: number }>`
      SELECT EXISTS (SELECT 1 FROM orchestration_v2_projection_threads)
          OR EXISTS (SELECT 1 FROM projection_threads)
          OR EXISTS (SELECT 1 FROM projection_projects) AS used
    `)[0]?.used === 1;
      if (existing) {
        const raw = present ? yield* fs.readFileString(settingsPath) : "{}";
        if (!valid(raw)) return;
        const saved = yield* parse(raw);
        const pinned = withPreviousDefaults(saved, managed, supervised);
        if (pinned !== saved) yield* write(settingsPath, (yield* encode(pinned)) + "\n");
      }
      // A crash before this rename repeats only missing-key fills. No normal save can run until it lands.
      yield* write(marker, existing ? "upgraded\n" : "new\n");
    },
    Effect.mapError((cause) =>
      cause._tag === "ServerSettingsError"
        ? cause
        : new ServerSettingsError({ settingsPath, operation: "read-file", cause }),
    ),
  );
});
