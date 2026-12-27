import { ServerSettingsError } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { fromJsonStringPretty, fromLenientJson } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";

import type { ManagedSettings } from "../policy/managedSettings.ts";

const previous = {
  defaultRuntimeMode: "full-access",
  activityProbe: true,
  reviewRules: { preset: "recommended" },
  handoff: { mode: "off", roles: "handoff", source: "agent" },
} as const;

export const defaultsMarker = (settingsPath: string) => settingsPath + ".defaults-2955";

const parse = Schema.decodeUnknownEffect(fromLenientJson(Schema.Unknown));
const encode = Schema.encodeEffect(fromJsonStringPretty(Schema.Unknown));

/** Keep whole saved blocks. In particular a saved handoff without a source never paid for notes. */
export function withPreviousDefaults(saved: unknown, managed: ManagedSettings) {
  if (!saved || typeof saved !== "object" || Array.isArray(saved)) return saved;
  const inherited = managed.withDefaults(saved) as Record<string, unknown>;
  const missing = Object.entries(previous).filter(([key]) => !Object.hasOwn(inherited, key));
  return missing.length === 0 ? saved : { ...Object.fromEntries(missing), ...saved };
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
      const present = yield* fs.exists(settingsPath);
      // Opening SQLite creates files and tables even on a failed first start. Only saved work counts.
      const existing =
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
        const pinned = withPreviousDefaults(saved, managed);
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
