/**
 * Fork: which projects are protected, and the one account each may send its text to. Nothing
 * writes the record yet: it is `none` outside tests until the policy key `protectedProjects` is
 * read. Types only besides the reader, so the policy loader can import it without a cycle.
 */
import type { ProjectId, ProviderInstanceId } from "@t3tools/contracts";
import type * as Effect from "effect/Effect";

/** The picked account: a provider instance and, when known at the pick, the login it had then. */
export interface ProtectedAccount {
  readonly instanceId: ProviderInstanceId;
  /** As `providerAccountIdentity` reads it. Set: another login on the same instance is refused. */
  readonly login?: { readonly base: string; readonly workspaceId?: string | undefined } | undefined;
}

/** What one project may do while a protected project is recorded on this computer. */
export type Protection =
  | { readonly kind: "protected"; readonly account: ProtectedAccount }
  /** Not protected, unknown, moved, or not readable now: it sends nothing. `reason` is shown. */
  | { readonly kind: "refused"; readonly reason: string };

export type ProtectedRecord =
  /** No protected project on this computer: T3 behaves as it does without this feature. */
  | { readonly kind: "none" }
  | {
      readonly kind: "recorded";
      /** Every account a protected project picked. No other account starts. */
      readonly accounts: ReadonlyArray<ProtectedAccount>;
      /** Never fails open: a project it cannot place is `refused`. */
      readonly protectionOf: (projectId: ProjectId) => Effect.Effect<Protection>;
    }
  /**
   * A record is there, but T3 cannot use it, or cannot prove the protection on this kind of
   * machine: nothing may be sent.
   */
  | { readonly kind: "unreadable"; readonly reason: string };

const NONE: ProtectedRecord = { kind: "none" };

/**
 * The record the loaded policy holds. The policy loader and the settings service always carry the
 * key as their own; a test's stand-in without it has no record, though it may claim every key.
 */
export const protectedRecordOf = (policy: {
  readonly protectedProjects?: ProtectedRecord | undefined;
  readonly document?: unknown;
}): ProtectedRecord =>
  Object.hasOwn(policy, "protectedProjects") && policy.protectedProjects !== undefined
    ? policy.protectedProjects
    : NONE;
