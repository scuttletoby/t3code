/**
 * Fork: reads the record of protected projects from the loaded policy and judges it: is it this
 * machine's, in this account, on a system where the wall was proven, and is a project's folder still
 * the one that was protected? Everything unsure is refused with a plain reason. Without a record it
 * hands the policy on as it is.
 */
import {
  notProtectedText,
  PROTECTED_CHECK_VERSION,
  PROTECTED_RECORD_ORGANIZATION,
  type ManagedPolicyDocument,
  type ProjectId,
  type ProtectedProjectEntry,
  type ProtectedProjectsKey,
  type ProtectedProjectsNotice,
  ProtectedProjectsRecord,
  ProtectedProjectsUnfinished,
  type ProtectedReason,
  type ProtectedSide,
} from "@t3tools/contracts";
import { managedPolicyPath } from "@t3tools/shared/managedPolicyFile";
import { normalizeProjectPathForComparison } from "@t3tools/shared/path";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as FileSystem from "effect/FileSystem";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as SubscriptionRef from "effect/SubscriptionRef";

import { windowsMountFor } from "../workspace/windowsDriveMount.ts";
import { makeControl } from "./freeTimeKeeper.ts";
import { freeTimeOf, makeDesk, workKeyOf } from "./freeTimePass.ts";
import { PROVEN_HOSTS, provenHost, type ProvenHost, unprovenUse } from "./protectedProven.ts";
import {
  type ProjectFolders,
  type ProtectedRecord,
  protectedRecordOf,
  type Protection,
} from "./protectedRecord.ts";
import { knowRecord } from "./protectedRepositories.ts";
import {
  hostSystem,
  KIND_NAMES,
  type ProtectedSystem,
  ProtectedSystemForTests,
} from "./protectedSystem.ts";

const STARTING = "T3 is still starting and cannot tell yet which project this is. Try again.";
const NO_PROJECTS =
  "T3 cannot read its list of projects, and a protected project is recorded on this computer. Nothing was started. Try again.";
const NOT_PROTECTED =
  "Only protected projects start here: this computer has a protected project, and this is not one.";
const NO_PROJECT_THERE =
  "Only protected projects start here, and this folder belongs to no project T3 knows.";

const refusedFor = (because: ProtectedReason, staysClosed = false): Protection => ({
  kind: "refused",
  reason: notProtectedText(because, { staysClosed }),
  because,
});
const unreadable = (because: ProtectedReason): ProtectedRecord => ({
  kind: "unreadable",
  reason: notProtectedText(because),
  because,
});

const decodeRecord = Schema.decodeEffect(Schema.fromJsonString(ProtectedProjectsRecord), {
  onExcessProperty: "error",
});

const isUnfinished = Schema.is(ProtectedProjectsUnfinished);

const samePath = (a: string, b: string) =>
  normalizeProjectPathForComparison(a) === normalizeProjectPathForComparison(b);

/** Two entries for one folder would leave open which account it has. */
const namesOneFolderTwice = (record: ProtectedProjectsRecord) => {
  const folders = record.projects.map(({ folder }) => folder);
  const numbers = folders.map(({ number }) => `${number.volume}:${number.file}`);
  const paths = folders.map(({ path }) => normalizeProjectPathForComparison(path));
  return new Set(numbers).size < folders.length || new Set(paths).size < folders.length;
};

/** The record, from the policy itself or from the system part. Undefined: it cannot be read. */
const recordIn = Effect.fnUntraced(function* (
  key: ProtectedProjectsRecord | ProtectedProjectsNotice,
  askRecord: ProtectedSystem["askRecord"],
): Effect.fn.Return<ProtectedProjectsRecord | undefined> {
  // Folders named where this system names none, or a record said to be where it has none.
  if ("projects" in key) return askRecord === undefined ? key : undefined;
  if (askRecord === undefined) return undefined;
  const text = yield* askRecord;
  if (text === undefined) return undefined;
  return yield* decodeRecord(text).pipe(Effect.orElseSucceed(() => undefined));
});

interface Usable {
  readonly record: ProtectedProjectsRecord;
  readonly system: ProtectedSystem;
  readonly entries: ReadonlyArray<ProvenHost>;
  readonly check: NonNullable<ProtectedSystem["check"]>;
}

/** What is wrong with the record or the machine for every project alike, asked once at the start. */
const judgeMachine = Effect.fnUntraced(function* (input: {
  readonly document: ManagedPolicyDocument;
  readonly key: ProtectedProjectsKey;
  readonly source: string;
  readonly system: ProtectedSystem | undefined;
  readonly platform: NodeJS.Platform;
  readonly proven: ReadonlyArray<ProvenHost>;
}): Effect.fn.Return<Usable | { readonly wrong: ProtectedReason }, never, FileSystem.FileSystem> {
  const { document, system } = input;
  const wrong = (reason: ProtectedReason) => ({ wrong: reason });
  if (
    document.organization !== PROTECTED_RECORD_ORGANIZATION ||
    document.settings !== undefined ||
    document.limits !== undefined
  ) {
    return wrong({ key: "company-policy", blanks: { company: document.organization } });
  }
  if (system === undefined) {
    return wrong({ key: "kind-not-built", blanks: { kind: input.platform } });
  }
  // Nothing else is asked: a setup that was cut off may have closed half of it.
  if ("setup" in input.key) return wrong({ key: "setup-not-finished" });
  const refusal = yield* system.refusal;
  if (refusal !== undefined) return wrong(refusal);
  const record = yield* recordIn(input.key, system.askRecord);
  if (input.source !== system.recordPath || record === undefined || namesOneFolderTwice(record)) {
    return wrong({ key: "record-unreadable" });
  }
  if (record.host !== system.kind) return wrong({ key: "record-other-machine" });
  if (record.checkVersion !== PROTECTED_CHECK_VERSION) return wrong({ key: "record-other-check" });
  const kind = KIND_NAMES[system.kind];
  const { check, identityProvenBy } = system;
  if (check === undefined || identityProvenBy === undefined) {
    return wrong({ key: "kind-not-built", blanks: { kind } });
  }
  const version = yield* system.version;
  if (version === undefined) return wrong({ key: "system-not-proven", blanks: { system: kind } });
  const entries = provenHost(input.proven, system.kind, version);
  if ("key" in entries) return wrong(entries);
  const account = yield* system.account;
  if (account?.allPowerful === true) return wrong({ key: "built-in-administrator" });
  return account?.number === record.accounts.person
    ? { record, system, entries, check }
    : wrong({ key: "other-account" });
});

const recorded = Effect.fnUntraced(function* ({
  record,
  system,
  entries,
  check,
}: Usable): Effect.fn.Return<ProtectedRecord, never, FileSystem.FileSystem> {
  const fs = yield* FileSystem.FileSystem;
  const known = yield* Ref.make<ProjectFolders | undefined>(undefined);

  /** The entry this folder is, or why it is none. */
  const entryFor = Effect.fnUntraced(function* (
    folder: string,
  ): Effect.fn.Return<ProtectedProjectEntry | Protection> {
    const real = yield* fs.realPath(folder).pipe(Effect.orElseSucceed(() => undefined));
    const at = record.projects.find((entry) => samePath(entry.folder.path, real ?? folder));
    if (real === undefined) {
      return at === undefined
        ? { kind: "refused", reason: NOT_PROTECTED }
        : refusedFor({ key: "folder-missing", blanks: { folder: at.folder.path } });
    }
    const number = yield* system.folderNumber(real);
    const same = record.projects.find(
      (entry) =>
        entry.folder.number.volume === number?.volume && entry.folder.number.file === number.file,
    );
    if (at === undefined && same === undefined) return { kind: "refused", reason: NOT_PROTECTED };
    return at !== undefined && at === same
      ? at
      : refusedFor({ key: "folder-changed", blanks: { folder: (at ?? same)!.folder.path } });
  });

  const protectionOf = Effect.fn("ProtectedPolicy.protectionOf")(function* (
    projectId: ProjectId,
  ): Effect.fn.Return<Protection> {
    const projects = yield* Ref.get(known);
    if (projects === undefined) return { kind: "refused", reason: STARTING };
    const folder = yield* projects.folderOf(projectId);
    if (folder === undefined) return { kind: "refused", reason: NO_PROJECTS };
    if (folder === null) return { kind: "refused", reason: NOT_PROTECTED };
    const entry = yield* entryFor(folder);
    if ("kind" in entry) return entry;
    const looked = yield* check(record);
    if (!looked.closed) return refusedFor(looked.reason);
    const unproven = unprovenUse(entries, {
      check: looked,
      folder: entry.folder.path,
      driver: entry.account.driver,
    });
    return unproven === undefined
      ? { kind: "protected", account: entry.account }
      : refusedFor(unproven, true);
  });

  const protectionAt = Effect.fn("ProtectedPolicy.protectionAt")(function* (
    folder: string,
  ): Effect.fn.Return<Protection> {
    const projects = yield* Ref.get(known);
    if (projects === undefined) return { kind: "refused", reason: STARTING };
    const owners = yield* projects.ownersAt(folder);
    if (owners === undefined) return { kind: "refused", reason: NO_PROJECTS };
    // Two projects can share a folder: each of them has to be protected.
    let found: Protection = { kind: "refused", reason: NO_PROJECT_THERE, noProject: true };
    for (const owner of owners) {
      found = yield* protectionOf(owner);
      if (found.kind === "refused") return found;
    }
    return found;
  });

  /** For Free time every protected project has to be closed, not only the one that starts. */
  const test = Effect.map(check(record), (looked) => {
    if (!looked.closed) return looked.reason;
    for (const { folder, account } of record.projects) {
      const use = { check: looked, folder: folder.path, driver: account.driver };
      const unproven = unprovenUse(entries, use);
      if (unproven !== undefined) return unproven;
    }
    return undefined;
  });

  return {
    kind: "recorded",
    ...(system.freeTime === undefined
      ? {}
      : { freeTime: yield* makeControl(system.freeTime, test) }),
    accounts: [
      ...new Map(record.projects.map(({ account }) => [account.instanceId, account])).values(),
    ],
    protectionOf,
    protectionAt,
    usesProjects: (projects) => Ref.set(known, projects),
  };
});

/**
 * This T3 says it is Free time. It is believed only in the account the record names, or where the
 * system says that this account may not ask for the record; in the person's own account the word
 * would open the gate.
 */
const judgeFreeTime = Effect.fnUntraced(function* (
  workKey: string,
  policy: { readonly path: string; readonly document: ManagedPolicyDocument | undefined },
  system: ProtectedSystem | undefined,
): Effect.fn.Return<ProtectedRecord> {
  const work = workKeyOf(workKey);
  const key = policy.document?.protectedProjects;
  if (
    work === undefined ||
    key === undefined ||
    // A setup or an undo that was cut off: half of it may be closed.
    "setup" in key ||
    policy.document?.organization !== PROTECTED_RECORD_ORGANIZATION ||
    system === undefined ||
    policy.path !== system.recordPath
  ) {
    return unreadable({ key: "setup-not-finished" });
  }
  const refusal = yield* system.refusal;
  if (refusal !== undefined) return unreadable(refusal);
  const account = yield* system.account;
  if (account === undefined || account.allPowerful) {
    return unreadable({ key: "too-many-rights", blanks: { group: "administrator" } });
  }
  const kept =
    "projects" in key
      ? system.recordKeptBack === undefined &&
        key.accounts.freeTime === account.number &&
        key.accounts.person !== account.number
      : system.recordKeptBack !== undefined && (yield* system.recordKeptBack);
  return kept
    ? {
        kind: "free-time",
        desk: makeDesk(work),
        side: yield* SubscriptionRef.make<ProtectedSide | undefined>(undefined),
      }
    : unreadable({ key: "other-account" });
});

/** What `recordText` says of a setup that has not ended. */
export const UNFINISHED = "unfinished";

/**
 * The record as a policy file holds it now: its text, "" without one, `UNFINISHED` during a setup,
 * undefined when it cannot be told.
 */
export const recordText = (text: string): string | undefined => {
  if (!text.includes("protectedProjects")) return "";
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed === null || typeof parsed !== "object" || !("protectedProjects" in parsed))
      return "";
    const key = parsed.protectedProjects;
    return isUnfinished(key) ? UNFINISHED : JSON.stringify(key);
  } catch {
    return undefined;
  }
};

const MOUNTS = "/proc/self/mountinfo";

/**
 * Where T3 inside WSL finds Windows' own policy file. Undefined: Windows' drive is not mounted here,
 * and nobody can tell from inside whether Windows has a protected project.
 */
export const windowsPolicyInWsl = Effect.fn("ProtectedPolicy.windowsPolicyInWsl")(function* (
  mountsPath = MOUNTS,
) {
  const fs = yield* FileSystem.FileSystem;
  const mounts = yield* fs.readFileString(mountsPath).pipe(Effect.orElseSucceed(() => ""));
  const [drive, ...rest] = managedPolicyPath("win32").split("\\");
  for (const line of mounts.split("\n")) {
    const mount = windowsMountFor(mounts, line.split(" ")[4] ?? "");
    if (mount !== undefined && mount.windowsRoot === drive)
      return [mount.mountPoint, ...rest].join("/");
  }
  yield* Effect.logWarning(
    "Windows' system drive is not mounted here: T3 cannot tell whether Windows has a protected project.",
  );
  return undefined;
});

/**
 * Windows' record as T3 inside WSL finds it. Each side protects only its own folders, so T3 there
 * starts nothing while Windows has a protected project.
 */
const windowsRecord = Effect.fnUntraced(function* (path: string) {
  const fs = yield* FileSystem.FileSystem;
  const text = yield* fs.readFileString(path).pipe(
    Effect.catchTags({
      PlatformError: (error) => Effect.succeed(error.reason._tag === "NotFound" ? "" : undefined),
    }),
  );
  if (text === undefined) return unreadable({ key: "record-unreadable" });
  // Not decoded: whatever version wrote it, naming the key is enough to refuse.
  if (!text.includes("protectedProjects")) return undefined;
  return unreadable({
    key: recordText(text) === UNFINISHED ? "setup-not-finished" : "windows-record-in-wsl",
  });
});

const judgePolicy = Effect.fn("ProtectedPolicy.withProtectedRecord")(function* <
  Policy extends {
    readonly path: string;
    readonly document: ManagedPolicyDocument | undefined;
  },
>(policy: Policy, platform: NodeJS.Platform, proven: ReadonlyArray<ProvenHost> = PROVEN_HOSTS) {
  const key = policy.document?.protectedProjects;
  const work = yield* freeTimeOf;
  if (key === undefined && platform !== "linux" && Option.isNone(work)) return policy;
  const system = (yield* ProtectedSystemForTests) ?? (yield* hostSystem(platform));
  const windowsPath = system?.kind === "wsl" ? yield* windowsPolicyInWsl() : undefined;
  const windows = windowsPath === undefined ? undefined : yield* windowsRecord(windowsPath);
  if (windows !== undefined) return { ...policy, protectedProjects: windows };
  if (Option.isSome(work)) {
    return { ...policy, protectedProjects: yield* judgeFreeTime(work.value, policy, system) };
  }
  if (key === undefined || policy.document === undefined) return policy;
  const judged = yield* judgeMachine({
    document: policy.document,
    key,
    source: policy.path,
    system,
    platform,
    proven,
  });
  const protectedProjects =
    "wrong" in judged
      ? { ...unreadable(judged.wrong), freeTime: system?.freeTime }
      : yield* recorded(judged);
  if (protectedProjects.kind === "unreadable") {
    yield* Effect.logWarning("Protected projects are recorded, but T3 starts none of them.", {
      reason: protectedProjects.reason,
    });
  }
  return { ...policy, protectedProjects };
});

/**
 * The policy with its record judged, and told to the gate in front of git. The same object when
 * there is no record.
 */
export const withProtectedRecord = <
  Policy extends {
    readonly path: string;
    readonly document: ManagedPolicyDocument | undefined;
  },
>(
  policy: Policy,
  platform: NodeJS.Platform,
  proven?: ReadonlyArray<ProvenHost>,
) =>
  judgePolicy(policy, platform, proven).pipe(
    Effect.tap((judged) => knowRecord(protectedRecordOf(judged))),
  );
