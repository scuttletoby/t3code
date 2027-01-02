/** Fork: a protected project's record for tests. Nothing but tests writes one yet. */
import {
  type ManagedPolicyDocument,
  PROTECTED_RECORD_ORGANIZATION,
  ProjectId,
  ProviderInstanceId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettings from "../serverSettings.ts";
import { withOutsideClosed } from "./protectedOutside.ts";
import type { ProtectedAccount, ProtectedRecord, Protection } from "./protectedRecord.ts";

/**
 * Each project id and the account picked for it. A project that is not named is refused, and so is
 * every folder but those in `folders` (the folder and its project's id).
 */
export const recordOfPicks = (
  picks: Readonly<Record<string, string | ProtectedAccount>>,
  folders: Readonly<Record<string, string>> = {},
): ProtectedRecord => {
  const accounts = new Map(
    Object.entries(picks).map(([projectId, pick]) => [
      ProjectId.make(projectId),
      typeof pick === "string" ? { instanceId: ProviderInstanceId.make(pick) } : pick,
    ]),
  );
  const protectionOf = (projectId: string) => {
    const account = accounts.get(ProjectId.make(projectId));
    return Effect.succeed<Protection>(
      account === undefined
        ? { kind: "refused", reason: "This project is not protected, so nothing starts here." }
        : { kind: "protected", account },
    );
  };
  return {
    kind: "recorded",
    accounts: [...new Map([...accounts.values()].map((one) => [one.instanceId, one])).values()],
    protectionOf,
    protectionAt: (folder) => protectionOf(folders[folder] ?? "not protected"),
    usesProjects: () => Effect.void,
  };
};

/** The settings service as it is with `record` in the loaded policy. */
export const settingsWithRecord = <E, R>(
  settings: Layer.Layer<ServerSettings.ServerSettingsService, E, R>,
  record: ProtectedRecord,
) =>
  Layer.effect(
    ServerSettings.ServerSettingsService,
    Effect.map(
      ServerSettings.ServerSettingsService,
      (service): ServerSettings.ServerSettingsService["Service"] =>
        Object.assign(Object.create(service), { protectedProjects: record }),
    ),
  ).pipe(Layer.provide(settings));

const ownSettings = Layer.effect(
  ServerSettings.ServerSettingsService,
  ServerSettings.ServerSettingsService,
);
/** For a fixture's list of overrides: its own settings, with a record T3 cannot read if asked. */
export const settingsOverride = (recordUnreadable = false) =>
  recordUnreadable
    ? settingsWithRecord(ownSettings, { kind: "unreadable", reason: "The record is damaged." })
    : ownSettings;

/** The policy of a computer with a protected project, as `ManagedPolicy.layer` hands it on. */
export const protectedPolicy = (document: Partial<ManagedPolicyDocument> = {}) =>
  ManagedPolicy.fromDocument("/test/policy.json", {
    schemaVersion: 1,
    organization: PROTECTED_RECORD_ORGANIZATION,
    protectedProjects: { version: 1, recordedElsewhere: true },
    ...document,
  }).pipe(Effect.map(withOutsideClosed));

export const layerProtectedPolicy = Layer.effect(ManagedPolicy.ManagedPolicy, protectedPolicy());

/** The settings service as that policy makes it: its summary and its record. */
export const layerProtectedSettings = Layer.unwrap(
  protectedPolicy().pipe(
    Effect.map((policy) =>
      settingsWithRecord(
        ServerSettings.layerTest({}, policy.summary),
        recordOfPicks({ protected: "codex" }),
      ),
    ),
  ),
);
