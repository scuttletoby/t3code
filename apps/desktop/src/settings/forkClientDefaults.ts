// Fork: existing desktop installs keep previous client setting defaults even when
// client-settings.json was missing or omitted those keys; fresh installs get the new defaults.
import { ClientSettingsSchema } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { fromLenientJson } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import * as DesktopEnvironment from "../app/DesktopEnvironment.ts";
import * as DesktopClientSettings from "./DesktopClientSettings.ts";

const PACE_FILE = "fork-desktop-update-pace.json";
const EARLIER_FORK_RUN_FILE = "fork-desktop-backend-port.json";

export const clientDefaultsMarker = (clientSettingsPath: string) =>
  `${clientSettingsPath}.defaults-3249`;

const parseLenientDocument = Schema.decodeUnknownEffect(
  fromLenientJson(Schema.Record(Schema.String, Schema.Unknown)),
);
const decodeClientSettings = Schema.decodeUnknownEffect(ClientSettingsSchema);

const BEFORE_FRIEND_CLIENT_DEFAULTS = {
  notificationMode: "off",
  inAppNotificationsEnabled: false,
  notificationsOnlyWhenNeeded: false,
  calmSidebarEnabled: false,
} as const;

/** The files an earlier run of the desktop app can have left. */
const earlierRunFiles = Effect.gen(function* () {
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const [hasClientFile, hasPaceFile, hasPortFile, hasDesktopFile] = yield* Effect.all([
    fs.exists(environment.clientSettingsPath),
    fs.exists(path.join(environment.stateDir, PACE_FILE)),
    fs.exists(path.join(environment.stateDir, EARLIER_FORK_RUN_FILE)),
    fs.exists(environment.desktopSettingsPath),
  ]);
  const existing = hasClientFile || hasPaceFile || hasPortFile || hasDesktopFile;
  return { hasClientFile, hasPaceFile, hasPortFile, existing };
});

/** Whether this is not the app's first start. Files that cannot be read count as an earlier run. */
export const hasEarlierDesktopRun = Effect.gen(function* () {
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  const fs = yield* FileSystem.FileSystem;
  if (yield* fs.exists(clientDefaultsMarker(environment.clientSettingsPath))) return true;
  return (yield* earlierRunFiles).existing;
}).pipe(Effect.orElseSucceed(() => true));

const make = Effect.gen(function* () {
  const inner = yield* DesktopClientSettings.DesktopClientSettings;
  const environment = yield* DesktopEnvironment.DesktopEnvironment;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const markerPath = clientDefaultsMarker(environment.clientSettingsPath);

  const writeMarker = (tag: "new\n" | "upgraded\n") =>
    writeFileStringAtomically({ filePath: markerPath, contents: tag }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.ignore,
    );

  // Prepare the settings before the updater or backend can create first-run evidence.
  const prepare = Effect.gen(function* () {
    if (yield* fs.exists(markerPath)) return;
    const { hasClientFile, hasPaceFile, hasPortFile, existing } = yield* earlierRunFiles;

    if (!existing) {
      yield* writeMarker("new\n");
      return;
    }

    let rawRecord: Record<string, unknown> = {};
    if (hasClientFile) {
      const rawText = yield* fs.readFileString(environment.clientSettingsPath).pipe(Effect.option);
      if (rawText._tag === "None") return;
      const parsed = yield* parseLenientDocument(rawText.value).pipe(Effect.option);
      if (parsed._tag === "None") return;
      const candidate = Object.hasOwn(parsed.value, "settings")
        ? parsed.value.settings
        : parsed.value;
      if (typeof candidate !== "object" || candidate === null || Array.isArray(candidate)) {
        return;
      }
      rawRecord = candidate as Record<string, unknown>;
    }

    // The old updater exempted only earlier fork runs with a port file and no offer history.
    const previous = {
      ...BEFORE_FRIEND_CLIENT_DEFAULTS,
      desktopUpdatesOncePerDay: hasPaceFile || !hasPortFile,
    };
    if (Object.keys(previous).some((key) => !Object.hasOwn(rawRecord, key))) {
      const decoded = yield* decodeClientSettings({ ...previous, ...rawRecord });
      yield* inner.set(decoded);
    }
    yield* writeMarker("upgraded\n");
  });
  // Unreadable or invalid documents keep the normal read error and are retried next start.
  yield* prepare.pipe(
    Effect.catch((error) =>
      Effect.logWarning("Could not preserve desktop defaults", { errorTag: error._tag }),
    ),
  );
  return inner;
});

/** Wraps upstream's DesktopClientSettings so existing installs keep previous defaults. */
export const layer = Layer.effect(DesktopClientSettings.DesktopClientSettings, make).pipe(
  Layer.provide(DesktopClientSettings.layer),
);
