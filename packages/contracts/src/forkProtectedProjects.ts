/**
 * Fork: the record of protected projects, the key `protectedProjects` of the managed policy file, and
 * why a machine does not count as protected. One shape for every system: what a folder number or an
 * account number looks like is that system's own answer (apps/server/src/fork/protectedSystem.ts).
 */
import * as Schema from "effect/Schema";

import { TrimmedNonEmptyString } from "./baseSchemas.ts";
import { ProviderDriverKind, ProviderInstanceId } from "./providerInstance.ts";

/** WSL is a machine of its own. A kind says nothing about whether it is proven. */
export const ProtectedHostKind = Schema.Literals([
  "windows-pc",
  "windows-server",
  "mac",
  "linux",
  "wsl",
]);
export type ProtectedHostKind = typeof ProtectedHostKind.Type;

/**
 * The folder itself, whatever its name is now: a moved folder keeps it, a copy or a new folder in
 * its place does not. Written and compared as text, only ever made by the system's own answer.
 */
export const ProtectedFolderNumber = Schema.Struct({
  volume: TrimmedNonEmptyString,
  file: TrimmedNonEmptyString,
});
export type ProtectedFolderNumber = typeof ProtectedFolderNumber.Type;

export const ProtectedFolder = Schema.Struct({
  /** The real, absolute path: no link in it. */
  path: TrimmedNonEmptyString,
  number: ProtectedFolderNumber,
});
export type ProtectedFolder = typeof ProtectedFolder.Type;

/** The one account that may get the project's text. */
export const ProtectedPick = Schema.Struct({
  instanceId: ProviderInstanceId,
  driver: ProviderDriverKind,
  /** The login it had at the pick, as `providerAccountIdentity` reads it. */
  login: Schema.optionalKey(
    Schema.Struct({
      base: TrimmedNonEmptyString,
      workspaceId: Schema.optionalKey(TrimmedNonEmptyString),
    }),
  ),
});
export type ProtectedPick = typeof ProtectedPick.Type;

export const ProtectedProjectEntry = Schema.Struct({
  folder: ProtectedFolder,
  account: ProtectedPick,
  /** Folders a link in the project leads to, closed together with it. */
  linkedFolders: Schema.optionalKey(Schema.Array(ProtectedFolder)),
});
export type ProtectedProjectEntry = typeof ProtectedProjectEntry.Type;

/** The `check` a record was written for. Another number: set up again. */
export const PROTECTED_CHECK_VERSION = 1;

/**
 * Who the policy file is from when setup writes it. Any other name, or any other key beside the
 * record, is a company's own policy, and protection is refused.
 */
export const PROTECTED_RECORD_ORGANIZATION = "T3 Code protected projects";

export const ProtectedProjectsRecord = Schema.Struct({
  /** Another version does not decode, so this build does not start with it. */
  version: Schema.Literal(1),
  checkVersion: Schema.Int.check(Schema.isGreaterThan(0)),
  host: ProtectedHostKind,
  /** System account numbers: a SID on Windows, a user id elsewhere. */
  accounts: Schema.Struct({
    person: TrimmedNonEmptyString,
    freeTime: TrimmedNonEmptyString,
    /** Free-time accounts made before this one: undo removes their rights too. */
    earlierFreeTime: Schema.optionalKey(Schema.Array(TrimmedNonEmptyString)),
  }),
  projects: Schema.NonEmptyArray(ProtectedProjectEntry),
});
export type ProtectedProjectsRecord = typeof ProtectedProjectsRecord.Type;

/**
 * The key where everybody may read the policy file (Linux): it says that there is a record, and
 * names no folder. The record itself is the system's own second file, for administrators to change.
 */
export const ProtectedProjectsNotice = Schema.Struct({
  version: Schema.Literal(1),
  recordedElsewhere: Schema.Literal(true),
});
export type ProtectedProjectsNotice = typeof ProtectedProjectsNotice.Type;

export const ProtectedProjectsKey = Schema.Union([
  ProtectedProjectsRecord,
  ProtectedProjectsNotice,
]);

/**
 * Why a machine or a project is not protected, as English text with its blanks. The screens take the
 * key and the blanks for other languages; the server shows the text. `repair` names the button.
 */
export const PROTECTED_REASONS = {
  "system-not-proven": { text: "T3 has not been tested on {system} yet." },
  "version-not-proven": {
    text: "This computer now runs {system}. T3 has only been tested up to {tested}.",
  },
  "kind-not-built": { text: "T3 cannot protect projects on {kind} yet." },
  // Kinds that stay refused, each with its own sentence.
  "wsl-refused": {
    text: "T3 cannot protect projects inside WSL. Every account there can use Windows' own screen.",
  },
  "systemd-missing": {
    text: "T3 needs systemd {version} or newer to close Free time off, and this Linux does not have it.",
  },
  "processor-refused": { text: "T3 cannot run Free time on {computer}." },
  "system-too-old": { text: "T3 can protect projects only from {system} on." },
  "wall-missing": {
    text: "Only its account keeps Free time out here. On {system} T3 also needs its locked service.",
    repair: "repair",
  },
  "drive-cannot-hold": {
    text: "The drive {drive} ({format}) cannot keep other accounts out. Move the project to a drive with {formats}.",
  },
  "folder-not-local": {
    text: "This folder is on {place}. T3 cannot see who else can open it.",
  },
  "provider-not-proven": {
    text: "T3 has not been tested with {provider} on a protected project. Pick {providers}.",
  },
  "too-many-rights": {
    text: "The Free-time account has too many rights ({group}).",
    repair: "repair",
  },
  "built-in-administrator": {
    text: "T3 runs as the built-in Administrator. Set it up again under an account of your own.",
  },
  "domain-controller": { text: "This server manages a domain and has no accounts of its own." },
  "company-policy": { text: "{company} manages T3 on this computer. Ask them." },
  "other-t3-running": {
    text: "Another T3 on this computer does not know this protection. Update or close it.",
  },
  "setup-not-finished": { text: "Setup was not finished.", repair: "finish" },
  "file-open": { text: "Free time can read {file}.", repair: "repair" },
  "check-old": {
    text: "The last test was at {time}. T3 could not repeat it.",
    repair: "test-again",
  },
  "stop-not-confirmed": { text: "T3 could not stop Free time. Restart the computer." },
  "not-set-up-here": {
    text: "This project is protected on {machine}, not here.",
    repair: "protect-here",
  },
  "device-with-agents": {
    text: "This computer runs agents that can read what it shows. Set up Free time here first, or use your phone.",
  },
  "no-answer": { text: "Not known: {machine} has not answered since {time}." },
  // Not in the design's table: what this record can also be.
  "record-unreadable": { text: "T3 cannot read the record of protected projects." },
  "record-other-machine": {
    text: "The record of protected projects was made for another kind of computer.",
  },
  "record-other-check": {
    text: "The protection was set up by another version of T3.",
    repair: "finish",
  },
  "other-account": { text: "T3 runs in another account than the one that set up the protection." },
  "windows-record-in-wsl": {
    text: "Windows has a protected project, and T3 inside WSL can reach its drives.",
  },
  "folder-missing": { text: "T3 cannot find the protected folder {folder}." },
  "folder-changed": {
    text: "The folder {folder} is not the one that was protected. It was moved or replaced.",
  },
  // Folders that can never work, and what else a system part finds at setup.
  "folder-whole-drive": {
    text: "{folder} is a whole drive. Move the project into a folder of its own.",
  },
  "folder-of-system": {
    text: "{folder} belongs to the computer's own programs. Move the project to another folder.",
  },
  "folder-too-wide": {
    text: "{folder} holds more than one project. Pick the project's own folder.",
  },
  "folder-not-yours": { text: "The folder {folder} belongs to another account on this computer." },
  "account-taken": {
    text: "{name} is already there and T3 did not make it. Remove it, then set up again.",
  },
  "backup-disk": {
    text: "The backup disk {disk} can hold copies from before the protection. Detach it, or delete its older backups.",
  },
  "cannot-look": { text: "This computer does not let T3 look at {file}." },
  "cannot-close": { text: "T3 could not close {file} to Free time.", repair: "repair" },
  "step-failed": { text: "A step did not work: {step}.", repair: "finish" },
  "check-failed": { text: "T3 could not test the protection.", repair: "test-again" },
} as const satisfies Record<string, { readonly text: string; readonly repair?: string }>;
export type ProtectedReasonKey = keyof typeof PROTECTED_REASONS;

/** The names between braces in a text. */
type Blanks<Text extends string> = Text extends `${string}{${infer Name}}${infer Rest}`
  ? Name | Blanks<Rest>
  : never;

/** A reason with exactly the blanks its sentence has. */
export type ProtectedReason = {
  readonly [Key in ProtectedReasonKey]: {
    readonly key: Key;
  } & ([Blanks<(typeof PROTECTED_REASONS)[Key]["text"]>] extends [never]
    ? { readonly blanks?: undefined }
    : {
        readonly blanks: Readonly<Record<Blanks<(typeof PROTECTED_REASONS)[Key]["text"]>, string>>;
      });
}[ProtectedReasonKey];

/** What stands before and after the reason, always in this order. */
const PROTECTED_FRAME = {
  first: "Not protected on this machine.",
  nothingStarts: "No agents start on this project here.",
  /** Only when the system was seen to keep the folder closed. */
  staysClosed: "The folder stays closed to Free time.",
} as const;

export const protectedReasonText = (reason: ProtectedReason): string => {
  const blanks: Readonly<Record<string, string>> = reason.blanks ?? {};
  return PROTECTED_REASONS[reason.key].text.replace(
    /\{(\w+)\}/g,
    (whole, name: string) => blanks[name] ?? whole,
  );
};

/** The whole message a person reads. "No answer" is a state of its own and never says more. */
export const notProtectedText = (
  reason: ProtectedReason,
  options: { readonly staysClosed?: boolean } = {},
): string =>
  reason.key === "no-answer"
    ? protectedReasonText(reason)
    : [
        PROTECTED_FRAME.first,
        protectedReasonText(reason),
        PROTECTED_FRAME.nothingStarts,
        ...(options.staysClosed === true ? [PROTECTED_FRAME.staysClosed] : []),
      ].join(" ");
