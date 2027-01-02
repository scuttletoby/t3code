/**
 * Fork: only the account picked for a protected project may receive its text. Unsure is refused,
 * with the reason. With no record every check here does nothing.
 */
import type {
  ProjectId,
  ProviderInstanceConfig,
  ProviderInstanceId,
  ServerProvider,
} from "@t3tools/contracts";
import { providerAccountIdentity } from "@t3tools/shared/usageLimits";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as HttpClientError from "effect/http/HttpClientError";
import type * as HttpClientRequest from "effect/http/HttpClientRequest";
import type * as HttpClientResponse from "effect/http/HttpClientResponse";
import * as Schema from "effect/Schema";

import { buildUnavailableProviderSnapshot } from "../provider/unavailableProviderSnapshot.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  type ProtectedAccount,
  type ProtectedRecord,
  type Protection,
  protectedRecordOf,
} from "./protectedRecord.ts";

/** A refusal; provider failures show its message as it is. */
export class ProtectedAccountError extends Schema.TaggedError<ProtectedAccountError>()(
  "ProtectedAccountError",
  { reason: Schema.String },
) {
  override get message(): string {
    return this.reason;
  }
}

/** The settings service carries the loaded policy's record, as it carries the policy's summary. */
type RecordCarrier = Pick<ServerSettings.ServerSettingsService["Service"], "protectedProjects">;

export const recordIn = (settings: RecordCarrier): ProtectedRecord => protectedRecordOf(settings);

const NOT_PICKED =
  "A protected project on this computer may only use the account picked for it. This is another account, so it does not start here.";
const NO_PROJECT =
  "T3 cannot tell which project this text belongs to, and more than one account is picked for protected projects. Nothing was sent.";

const otherAccount = (instanceId: ProviderInstanceId, account: ProtectedAccount) =>
  `This project is protected: only the account ${account.instanceId} may receive its text. Nothing was sent to ${instanceId}.`;

/** Why `instanceId` may not start on this computer, or undefined. */
const blockedInstanceReason = (
  record: ProtectedRecord,
  instanceId: ProviderInstanceId,
  driver: ProviderInstanceConfig["driver"],
): string | undefined =>
  record.kind === "none" || record.kind === "free-time"
    ? undefined
    : record.kind === "unreadable"
      ? record.reason
      : record.accounts.some(
            (account) =>
              account.instanceId === instanceId &&
              (account.driver === undefined || account.driver === driver),
          )
        ? undefined
        : NOT_PICKED;

/**
 * The registry's entry for an account that may not start. Only a registry built without the settings
 * service (upstream's own tests) goes unchecked: server.ts cannot be wired that way, as
 * ProviderInstanceRegistryHydration asks for the service in its type.
 */
export const blockedInstance = Effect.fn("ProtectedAccount.blockedInstance")(function* (
  instanceId: ProviderInstanceId,
  entry: ProviderInstanceConfig,
) {
  const settings = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  if (Option.isNone(settings)) return undefined;
  const reason = blockedInstanceReason(recordIn(settings.value), instanceId, entry.driver);
  if (reason === undefined) return undefined;
  const snapshot = yield* buildUnavailableProviderSnapshot({
    driverKind: entry.driver,
    instanceId,
    displayName: entry.displayName,
    accentColor: entry.accentColor,
    reason,
  });
  return { kind: "unavailable" as const, snapshot };
});

/**
 * The account a project's text may go to. `null` or no project: a text T3 cannot place (voice
 * clean-up names none), allowed only while there is one picked account it can belong to.
 */
export const protectionFor = (
  record: Exclude<ProtectedRecord, { readonly kind: "none" | "free-time" }>,
  projectId: ProjectId | null | undefined,
): Effect.Effect<Protection> => {
  if (record.kind === "unreadable") {
    return Effect.succeed({ kind: "refused", reason: record.reason });
  }
  if (projectId !== null && projectId !== undefined) return record.protectionOf(projectId);
  const [only, ...others] = record.accounts;
  return Effect.succeed(
    only !== undefined && others.length === 0
      ? { kind: "protected", account: only }
      : { kind: "refused", reason: NO_PROJECT },
  );
};

/** Why the instance's present login is not the picked one, or undefined. */
export const loginRefusal = (
  account: ProtectedAccount,
  provider: ServerProvider | undefined,
): string | undefined => {
  if (account.login === undefined) return undefined;
  const now = provider === undefined ? null : providerAccountIdentity(provider);
  if (now === null) {
    return `This project is protected, and T3 cannot tell which login ${account.instanceId} has now. Nothing was sent. Check its sign-in, then try again.`;
  }
  return now.base === account.login.base && now.workspaceId === account.login.workspaceId
    ? undefined
    : `This project is protected, and ${account.instanceId} is now signed in with another login than the one picked for it. Nothing was sent.`;
};

/** Why what belongs to `where`, a project or a folder, may not go to `instanceId`, or undefined. */
export const accountRefusal = Effect.fn("ProtectedAccount.accountRefusal")(function* (
  record: ProtectedRecord,
  where: ProjectId | { readonly folder: string },
  instanceId: ProviderInstanceId,
  snapshot: Effect.Effect<ServerProvider | undefined>,
) {
  if (record.kind === "none") return undefined;
  if (record.kind === "free-time") return yield* record.desk.refusal;
  const protection =
    typeof where === "string" || record.kind === "unreadable"
      ? yield* protectionFor(record, typeof where === "string" ? where : null)
      : yield* record.protectionAt(where.folder);
  if (protection.kind === "refused") return protection.reason;
  if (protection.account.instanceId !== instanceId) {
    return otherAccount(instanceId, protection.account);
  }
  return protection.account.login === undefined
    ? undefined
    : loginRefusal(protection.account, yield* snapshot);
});

/**
 * A step after "may this project use this account?": of a protected project only the picked one. The
 * account order, the pacing gate and the resume at a limit ask that question for each candidate,
 * so the work stays on its account and waits for the reset.
 */
export const onlyPicked =
  (
    settings: RecordCarrier,
    input: { readonly projectId: ProjectId; readonly instanceId: ProviderInstanceId },
  ) =>
  <E, R>(allowed: Effect.Effect<boolean, E, R>): Effect.Effect<boolean, E, R> => {
    const record = recordIn(settings);
    if (record.kind === "none" || record.kind === "free-time") return allowed;
    // The login is the session's question; here only the account counts.
    return protectionFor(record, input.projectId).pipe(
      Effect.flatMap((protection) =>
        protection.kind === "protected" && protection.account.instanceId === input.instanceId
          ? allowed
          : Effect.succeed(false),
      ),
    );
  };

/** A step over each cloud voice request: in Work, with a protected project recorded none is sent. */
export const noCloudVoice =
  (settings: RecordCarrier, request: HttpClientRequest.HttpClientRequest) =>
  <R>(
    send: Effect.Effect<HttpClientResponse.HttpClientResponse, HttpClientError.HttpClientError, R>,
  ): Effect.Effect<HttpClientResponse.HttpClientResponse, HttpClientError.HttpClientError, R> =>
    ["none", "free-time"].includes(recordIn(settings).kind)
      ? send
      : Effect.fail(
          new HttpClientError.HttpClientError({
            reason: new HttpClientError.TransportError({
              request,
              description:
                "Cloud voice is off on a computer with a protected project. Voice on this computer still works.",
            }),
          }),
        );
