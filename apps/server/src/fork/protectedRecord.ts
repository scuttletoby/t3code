/**
 * Fork: which projects are protected, and the one account each may send its text to. It comes from
 * the policy key `protectedProjects` (fork/protectedPolicy.ts), which nothing writes yet outside
 * tests. Types only besides the reader, so the policy loader can import it without a cycle.
 */
import {
  notProtectedText,
  type ProjectId,
  type ProtectedReason,
  type ProviderDriverKind,
  type ProviderInstanceId,
} from "@t3tools/contracts";
import type * as Effect from "effect/Effect";

import type { FreeTimeControl, FreeTimePart } from "./freeTimeKeeper.ts";
import type { FreeTimeDesk } from "./freeTimePass.ts";

/** The picked account: a provider instance and, when known at the pick, the login it had then. */
export interface ProtectedAccount {
  readonly instanceId: ProviderInstanceId;
  /** Set: the same instance on another provider is refused. */
  readonly driver?: ProviderDriverKind | undefined;
  /** As `providerAccountIdentity` reads it. Set: another login on the same instance is refused. */
  readonly login?: { readonly base: string; readonly workspaceId?: string | undefined } | undefined;
}

/** What one project may do while a protected project is recorded on this computer. */
export type Protection =
  | { readonly kind: "protected"; readonly account: ProtectedAccount }
  /** Not protected, unknown, moved, or not readable now: it sends nothing. `reason` is shown. */
  | {
      readonly kind: "refused";
      readonly reason: string;
      /** The reason as data, when it is one of the machine's (`PROTECTED_REASONS`). */
      readonly because?: ProtectedReason | undefined;
      /** The folder belongs to no project T3 knows. */
      readonly noProject?: true | undefined;
    };

/** What the record asks T3's database, once it can be read. Undefined: it could not answer. */
export interface ProjectFolders {
  /** The project's main folder; null for one that is not there or is deleted. */
  readonly folderOf: (projectId: ProjectId) => Effect.Effect<string | null | undefined>;
  /** Every project whose folder, added folder or worktree is the closest around `folder`. */
  readonly ownersAt: (folder: string) => Effect.Effect<ReadonlyArray<ProjectId> | undefined>;
}

export type ProtectedRecord =
  /** No protected project on this computer: T3 behaves as it does without this feature. */
  | { readonly kind: "none" }
  | {
      readonly kind: "recorded";
      /** Every account a protected project picked. No other account starts. */
      readonly accounts: ReadonlyArray<ProtectedAccount>;
      /** Never fails open: a project it cannot place is `refused`. */
      readonly protectionOf: (projectId: ProjectId) => Effect.Effect<Protection>;
      /** The same for what starts in a folder. A folder of no known project is `refused`. */
      readonly protectionAt: (folder: string) => Effect.Effect<Protection>;
      /** Until this is called every project is `refused`: T3 cannot place one yet. */
      readonly usesProjects: (projects: ProjectFolders) => Effect.Effect<void>;
      /** Undefined where the system has no Free time that Work could keep. */
      readonly freeTime?: FreeTimeControl | undefined;
    }
  /**
   * This T3 is Free time itself: any project and any account, while Work's pass is fresh. Its own
   * machine links and the like are its own business; Work is the side that refuses them.
   */
  | {
      readonly kind: "free-time";
      readonly desk: FreeTimeDesk;
      readonly side: FreeTimeControl["side"];
    }
  /**
   * A record is there, but T3 cannot use it, or cannot prove the protection on this kind of
   * machine: nothing may be sent.
   */
  | {
      readonly kind: "unreadable";
      readonly reason: string;
      readonly because?: ProtectedReason | undefined;
      /** What an earlier Work may have started there. */
      readonly freeTime?: Pick<FreeTimePart, "stop"> | undefined;
    };

const NONE: ProtectedRecord = { kind: "none" };
/** A policy that names protected projects, built without reading them. */
const NOT_READ: ProtectedRecord = {
  kind: "unreadable",
  reason: notProtectedText({ key: "record-unreadable" }),
  because: { key: "record-unreadable" },
};

const namesProtectedProjects = (document: unknown) =>
  document !== null &&
  typeof document === "object" &&
  "protectedProjects" in document &&
  document.protectedProjects !== undefined;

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
    : Object.hasOwn(policy, "document") && namesProtectedProjects(policy.document)
      ? NOT_READ
      : NONE;
