import {
  OFF_HANDOFF_SETTINGS,
  OFF_PLACEMENT_SETTINGS,
  ServerSettingsError,
} from "@t3tools/contracts";
import { WaitForSettings } from "@t3tools/contracts/waitFor";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { fromJsonStringPretty, fromLenientJson } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";

import type { ManagedSettings } from "../policy/managedSettings.ts";
import { settingsFileLost } from "./piLimitRecord.ts";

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

/** Never start automation or route work elsewhere on an unreadable file. */
export const inactiveAutomation = {
  proactiveDelegation: false,
  waitFor: Schema.decodeSync(WaitForSettings)({ enabled: false }),
  handoff: OFF_HANDOFF_SETTINGS,
  stopFinishedChildren: { enabled: false, graceSeconds: 60 },
  placement: OFF_PLACEMENT_SETTINGS,
  autoResumeLimitedThreads: false,
  autoUpdateProviders: false,
  accountFailover: false,
  childPullRequestWatch: false,
  limitReportOnce: false,
} as const;

const beforeFriendDefaults = {
  autoResumeLimitedThreads: false,
  childPullRequestWatch: false,
  limitReportOnce: false,
  autoUpdateProviders: false,
  accountFailover: false,
  modelPolicy: { mode: "off", allow: [] },
  placement: { mode: "off" },
} as const;

export const supervisedMarker = (settingsPath: string) => settingsPath + ".defaults-2955";
export const handsOnMarker = (settingsPath: string) => settingsPath + ".defaults-3231";
export const friendDefaultsMarker = (settingsPath: string) => settingsPath + ".defaults-3249";
export const defaultsMarker = (settingsPath: string) => settingsPath + ".defaults-thread-start";

/** Web CLI bootstraps the requested folder. New homes leave thread creation to the person. */
export const skipWelcomeThread = Effect.fn("ForkSettings.skipWelcomeThread")(
  function* (settingsPath: string) {
    const fs = yield* FileSystem.FileSystem;
    for (const marker of [
      handsOnMarker(settingsPath),
      friendDefaultsMarker(settingsPath),
      defaultsMarker(settingsPath),
    ]) {
      if (yield* fs.exists(marker)) {
        return (yield* fs.readFileString(marker)) === "new\n";
      }
    }
    return false;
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
  handsOn: boolean,
  recorded: string | undefined,
  threadDefaultsRecorded: boolean,
) {
  if (!saved || typeof saved !== "object" || Array.isArray(saved)) return saved;
  // Older versions omit false defaults and drop the unknown accountFailover key on save.
  // On upgraded homes only re-pin after such a sparse rewrite. The read-only report agrees.
  const previousRecorded =
    recorded === "new\n" || (recorded !== undefined && Object.hasOwn(saved, "accountFailover"));
  if (previousRecorded && threadDefaultsRecorded) return saved;
  const inherited = managed.withDefaults(saved) as Record<string, unknown>;
  // A sparse save on a hands-on install could omit any of these off choices.
  // Never replace a saved block, even when it contains only a single override.
  const threadChoices = {
    ...(supervised || recorded !== undefined
      ? { handoff: { mode: "off", roles: "handoff", source: "none" } }
      : {}),
    ...(handsOn || recorded !== undefined
      ? { proactiveDelegation: false, waitFor: { enabled: false } }
      : {}),
  };
  const previous =
    handsOn || recorded !== undefined
      ? beforeFriendDefaults
      : supervised
        ? { ...beforeHandsOn, ...beforeFriendDefaults }
        : { ...beforeSupervised, ...beforeHandsOn, ...beforeFriendDefaults };
  const missing = Object.entries(
    previousRecorded ? threadChoices : { ...previous, ...threadChoices },
  ).filter(([key]) => !Object.hasOwn(inherited, key));
  const pinned: Record<string, unknown> = Object.fromEntries(missing);
  if (previousRecorded) return missing.length === 0 ? saved : { ...saved, ...pinned };
  // Keep retired `autoUpdateServer` boolean choice so an existing install's explicit `true` survives.
  if (
    !Object.hasOwn(inherited, "automaticUpdates") &&
    typeof inherited.autoUpdateServer !== "boolean"
  ) {
    pinned.automaticUpdates = false;
  }
  // Sparse saves omitted enabled even when other fields were set. Keep those fields and
  // explicit values. Never copy a policy's other fields into the person's file.
  if (!handsOn && recorded === undefined) {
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
  }
  const stopBlock = inherited.stopFinishedChildren;
  if (
    stopBlock === undefined ||
    (stopBlock !== null &&
      typeof stopBlock === "object" &&
      !Array.isArray(stopBlock) &&
      !Object.hasOwn(stopBlock, "enabled"))
  ) {
    pinned.stopFinishedChildren = {
      ...(saved as Record<string, object>).stopFinishedChildren,
      enabled: false,
    };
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
      if (yield* settingsFileLost(fs, settingsPath)) return;
      const previousMarker = friendDefaultsMarker(settingsPath);
      const threadDefaultsRecorded = yield* fs.exists(marker);
      const recorded = threadDefaultsRecorded
        ? yield* fs.readFileString(marker)
        : (yield* fs.exists(previousMarker))
          ? yield* fs.readFileString(previousMarker)
          : undefined;
      // Repair a first start interrupted after the current marker but before the compatibility markers.
      const finish = Effect.fnUntraced(function* (tag: string) {
        for (const older of [
          previousMarker,
          handsOnMarker(settingsPath),
          supervisedMarker(settingsPath),
        ]) {
          if (!(yield* fs.exists(older))) yield* write(older, tag);
        }
      });
      if (threadDefaultsRecorded && recorded === "new\n") return yield* finish(recorded);
      const handsOn = yield* fs.exists(handsOnMarker(settingsPath));
      const supervised = handsOn || (yield* fs.exists(supervisedMarker(settingsPath)));
      const present = yield* fs.exists(settingsPath);
      // Opening SQLite creates files and tables even on a failed first start. Only saved work counts.
      const existing =
        recorded !== undefined ||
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
        const pinned = withPreviousDefaults(
          saved,
          managed,
          supervised,
          handsOn,
          recorded,
          threadDefaultsRecorded,
        );
        if (pinned !== saved) yield* write(settingsPath, (yield* encode(pinned)) + "\n");
        if (threadDefaultsRecorded && recorded !== undefined) return yield* finish(recorded);
      }
      // A crash before this rename repeats only missing-key fills. No normal save can run until it lands.
      const tag = recorded ?? (existing ? "upgraded\n" : "new\n");
      yield* write(marker, tag);
      yield* finish(tag);
    },
    Effect.mapError((cause) =>
      cause._tag === "ServerSettingsError"
        ? cause
        : new ServerSettingsError({ settingsPath, operation: "read-file", cause }),
    ),
  );
});
