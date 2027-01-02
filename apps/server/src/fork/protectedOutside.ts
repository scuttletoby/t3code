/**
 * Fork: while a protected project is recorded, nothing goes to guests, outside agents, other
 * machines, webhooks or feedback. What a policy can switch off is switched off that way, so what
 * was made before stops too and comes back without the record. The rest asks `outsideRefusal`.
 */
import {
  type AuthCreatePairingCredentialInput,
  AuthMcpRegistrationError,
  managedPolicyDeniedMessage,
  ProjectListEntriesError,
  ThreadHandoffError,
  PROTECTED_RECORD_ORGANIZATION,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import * as ManagedLimits from "../policy/managedLimits.ts";
import type * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ManagedSettings from "../policy/managedSettings.ts";
import { protectedRecordOf } from "./protectedRecord.ts";

type Policy = ManagedPolicy.ManagedPolicy["Service"];

/** Settings nobody can change while there is a record, whatever a policy says about them. */
const LOCKED = {
  // The owner's other answer, no T3 Connect at all, is `connect: false` in CLOSED_LIMITS.
  requireConnectDeviceApproval: { value: true, locked: true },
  guestSharingEnabled: { value: false, locked: true },
  "agentFeedback.mode": { value: "off", locked: true },
} as const;

const CLOSED_LIMITS = { webhookTasks: false, linkedEnvironments: false } as const;

const rootOf = (path: string) => path.split(".")[0];
const LOCKED_ROOTS: ReadonlySet<string | undefined> = new Set(Object.keys(LOCKED).map(rootOf));

/** The policy with the ways out closed when it carries a record; otherwise the same object. */
export const withOutsideClosed = (policy: Policy): Policy => {
  if (protectedRecordOf(policy).kind === "none") return policy;
  const own = Object.entries(policy.document?.settings ?? {}).filter(
    ([path]) => !LOCKED_ROOTS.has(rootOf(path)),
  );
  const made = ManagedSettings.makeManagedSettings(
    { ...Object.fromEntries(own), ...LOCKED },
    policy.document?.limits?.maxRuntimeMode,
  );
  // The policy's own settings were accepted before this, so only a renamed setting above gets here,
  // and then T3 must not start with a way out left open.
  if (made._tag === "Invalid") {
    throw new Error(`The locks for protected projects do not apply: ${made.reason}`);
  }
  return {
    ...policy,
    settings: made.settings,
    summary: {
      organization: PROTECTED_RECORD_ORGANIZATION,
      ...policy.summary,
      lockedSettings: made.settings.lockedPaths,
      limits: { ...policy.summary?.limits, ...CLOSED_LIMITS },
    },
  };
};

/** What no switch of upstream's closes, as the sentence names it. */
export type OutsideWay =
  | "outside agents"
  | "linked environments"
  | "moving threads between machines"
  | "copying projects to other machines";

/** Why `way` is closed on this computer, or undefined. */
export const outsideRefusal = (
  policy: Parameters<typeof protectedRecordOf>[0],
  way: OutsideWay,
): string | undefined =>
  protectedRecordOf(policy).kind === "none"
    ? undefined
    : managedPolicyDeniedMessage(PROTECTED_RECORD_ORGANIZATION, way);

export const refusal = (error: string, message: string) =>
  HttpServerResponse.jsonUnsafe(
    { error, message },
    { status: 403, headers: { "cache-control": "no-store" } },
  );

/**
 * Turns away an outside agent, or another machine's link, that has signed in. Like
 * fork/authUnavailable.ts the answer is a defect that is an HTTP response, so every route that lets
 * them in gives the same one. 403, never 401: that would end the other machine's link for good.
 */
export const turnAwayOutsider = (
  policy: Parameters<typeof protectedRecordOf>[0],
  client: { readonly peerLink: boolean },
): Effect.Effect<void> => {
  const reason = outsideRefusal(policy, client.peerLink ? "linked environments" : "outside agents");
  return reason === undefined
    ? Effect.void
    : Effect.die(
        refusal(client.peerLink ? "linked_environments_off" : "outside_agents_off", reason),
      );
};

/** No outside agent registers. One that did before is refused when it asks for its code. */
export const refuseAgentRegistration = (
  policy: Parameters<typeof protectedRecordOf>[0],
): Effect.Effect<void, AuthMcpRegistrationError> => {
  const reason = outsideRefusal(policy, "outside agents");
  return reason === undefined
    ? Effect.void
    : Effect.fail(
        new AuthMcpRegistrationError({
          error: "invalid_client_metadata",
          error_description: reason,
        }),
      );
};

/** No code is made for an outside agent or another machine; a plain one is for the person's device. */
export const refuseOutsideCode = (
  policy: Parameters<typeof protectedRecordOf>[0],
  input: AuthCreatePairingCredentialInput | undefined,
): Effect.Effect<void, ManagedLimits.ManagedPolicyRefusedError> =>
  input?.access === undefined || protectedRecordOf(policy).kind === "none"
    ? Effect.void
    : Effect.fail(
        new ManagedLimits.ManagedPolicyRefusedError({
          organization: PROTECTED_RECORD_ORGANIZATION,
          action:
            input.purpose === "peer-link"
              ? ("linked environments" satisfies OutsideWay)
              : ("outside agents" satisfies OutsideWay),
        }),
      );

/** Asked before a move reads its thread: nothing leaves a computer with a protected project. */
export const movesRefusedHere = (
  policy: Parameters<typeof protectedRecordOf>[0],
): Effect.Effect<void, ThreadHandoffError> => {
  const reason = outsideRefusal(policy, "moving threads between machines");
  return reason === undefined
    ? Effect.void
    : Effect.fail(new ThreadHandoffError({ reason: "refused", message: reason }));
};

/** The list of ignored files serves only the copy of a project to another machine. */
export const unlessCopyRefused =
  (policy: Parameters<typeof protectedRecordOf>[0], input: { readonly cwd: string }) =>
  <A, E, R>(list: Effect.Effect<A, E, R>): Effect.Effect<A, E | ProjectListEntriesError, R> => {
    const reason = outsideRefusal(policy, "copying projects to other machines");
    return reason === undefined
      ? list
      : Effect.fail(
          new ProjectListEntriesError({
            cwd: input.cwd,
            failure: "directory_list_failed",
            detail: reason,
          }),
        );
  };
