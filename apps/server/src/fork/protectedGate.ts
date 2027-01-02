/**
 * Fork: the one gate in front of everything T3 starts while a protected project is recorded here.
 * Agents ask by project (fork/protectedAccountCheck.ts), all else by folder. Without a record it
 * asks nothing. workAdmission.startPaths.test.ts turns red for a start nobody judged.
 */
import { ProjectId } from "@t3tools/contracts";
import type { DesktopAppControlAddress } from "@t3tools/shared/desktopAppControl";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { PtyAdapter, PtySpawnError } from "@t3tools/shared/PtyAdapter";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as References from "effect/References";
import * as Schedule from "effect/Schedule";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettings from "../serverSettings.ts";
import { isWithinRoot } from "../workspace/KnownWorkspaces.ts";
import { projectFolders } from "./piFolderPolicyAt.ts";
import { ProtectedAccountError, recordIn } from "./protectedAccount.ts";
import { recordText, UNFINISHED, windowsPolicyInWsl } from "./protectedPolicy.ts";
import { type ProjectFolders, protectedRecordOf } from "./protectedRecord.ts";
import { knowRecord } from "./protectedRepositories.ts";
import { isWsl } from "./protectedSystem.ts";

const NO_FOLDER =
  "Only protected projects start here: this computer has a protected project, and this command belongs to no project.";

type RecordCarrier = Pick<ServerSettings.ServerSettingsService["Service"], "protectedProjects">;

/** Why nothing may start in `folder` (undefined: it belongs to no project), or undefined. */
export const startRefusal = Effect.fn("ProtectedGate.startRefusal")(function* (
  settings: RecordCarrier,
  folder: string | undefined,
) {
  const record = recordIn(settings);
  if (record.kind === "none") return undefined;
  if (record.kind === "free-time") return yield* record.desk.refusal;
  if (record.kind === "unreadable") return record.reason;
  if (folder === undefined) return NO_FOLDER;
  const protection = yield* record.protectionAt(folder);
  return protection.kind === "refused" ? protection.reason : undefined;
});

/** Why the project of a thread may start nothing, or undefined. */
export const projectStartRefusal = Effect.fn("ProtectedGate.projectStartRefusal")(function* (
  settings: RecordCarrier,
  projectId: ProjectId,
) {
  const record = recordIn(settings);
  if (record.kind === "none") return undefined;
  if (record.kind === "free-time") return yield* record.desk.refusal;
  if (record.kind === "unreadable") return record.reason;
  const protection = yield* record.protectionOf(projectId);
  return protection.kind === "refused" ? protection.reason : undefined;
});

/** The same as a failure, whose message is the reason. */
export const assertProjectStarts = (settings: RecordCarrier, projectId: ProjectId) =>
  projectStartRefusal(settings, projectId).pipe(
    Effect.flatMap((reason) =>
      reason === undefined ? Effect.void : Effect.fail(new ProtectedAccountError({ reason })),
    ),
  );

/**
 * Whether a protected project is recorded, for a command in a process of its own that has no
 * settings. A policy T3 cannot use counts only when it names protected projects.
 */
export const recordIsThere = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  return yield* ManagedPolicy.ManagedPolicy.pipe(
    Effect.provide(ManagedPolicy.layer),
    // A company's policy would otherwise announce itself in the command's output.
    Effect.provideService(References.MinimumLogLevel, "None"),
    Effect.map((policy) => protectedRecordOf(policy).kind !== "none"),
    Effect.catchTags({
      ManagedPolicyFileError: (error) =>
        fs.readFileString(error.path).pipe(
          Effect.match({
            onSuccess: (text) => text.includes("protectedProjects"),
            // A registry key or a profile holds no record.
            onFailure: (cause) => cause.reason._tag !== "NotFound",
          }),
        ),
    }),
  );
});

export const APP_NOT_PROVEN =
  "This computer has a protected project, and T3 cannot make sure that the app that answers is T3 Code. Start or update the T3 Code app on this computer, then run `t3 app` again.";

/**
 * For `t3 app`, before it connects: the key in the app's folder tells the real app from another
 * program on its address. Without one nobody can prove that, so nothing is sent.
 */
export const requireAppProof = Effect.fn("ProtectedGate.requireAppProof")(function* (
  ...addresses: ReadonlyArray<DesktopAppControlAddress | undefined>
) {
  if (!(yield* recordIsThere)) return;
  for (const address of addresses) if (address !== undefined) address.keyNeeded = true;
});

/** For `t3 triage`, an agent that knows no projects: with a record it does not start. */
export const assertNoneProtected = Effect.gen(function* () {
  if (!(yield* recordIsThere)) return;
  return yield* new ProtectedAccountError({
    reason:
      "This computer has a protected project, so T3 starts agents only from the app, for that project.",
  });
});

/** A terminal shows only the message of a failed start, so here that is the reason. */
class RefusedSpawnError extends PtySpawnError {
  override get message(): string {
    return this.cause instanceof Error ? this.cause.message : super.message;
  }
}

/** The terminals' way to a shell, in front of the real one. Scripts of a project run there too. */
export const gatedPty = Layer.effect(
  PtyAdapter,
  Effect.gen(function* () {
    const adapter = yield* PtyAdapter;
    const settings = yield* ServerSettings.ServerSettingsService;
    if (recordIn(settings).kind === "none") return adapter;
    return PtyAdapter.of({
      spawn: Effect.fnUntraced(function* (input) {
        const reason = yield* startRefusal(settings, input.cwd);
        if (reason === undefined) return yield* adapter.spawn(input);
        return yield* new RefusedSpawnError({
          adapter: "protected-project",
          cause: new ProtectedAccountError({ reason }),
        });
      }),
    });
  }),
);

const projectsOn = Effect.fn("ProtectedGate.projectsOn")(function* (sql: SqlClient.SqlClient) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const store = yield* ProjectStore.make.pipe(Effect.provideService(SqlClient.SqlClient, sql));
  const real = (folder: string) =>
    fs.realPath(folder).pipe(Effect.orElseSucceed(() => path.resolve(folder)));
  return {
    folderOf: (projectId) =>
      store.getShell(projectId).pipe(
        Effect.map((found) => Option.getOrUndefined(found)?.workspaceRoot ?? null),
        Effect.orElseSucceed(() => undefined),
      ),
    ownersAt: Effect.fnUntraced(
      function* (folder) {
        const { folders } = yield* projectFolders(sql);
        const target = yield* real(folder);
        let closest = -1;
        let owners = new Set<ProjectId>();
        for (const known of folders) {
          const root = yield* real(known.folder);
          if (root.length < closest || !isWithinRoot(path, target, root)) continue;
          if (root.length > closest) owners = new Set();
          owners.add(known.projectId);
          closest = root.length;
        }
        return [...owners];
      },
      Effect.orElseSucceed(() => undefined),
    ),
  } satisfies ProjectFolders;
});

/** Lets the record place projects, from when the database can be read. */
export const layerProjects = Layer.effectDiscard(
  Effect.gen(function* () {
    const record = recordIn(yield* ServerSettings.ServerSettingsService);
    if (record.kind !== "recorded") return;
    yield* record.usesProjects(yield* projectsOn(yield* SqlClient.SqlClient));
    // Before this every folder was refused, and git may have asked already.
    yield* knowRecord(record);
  }),
);

/**
 * Protection switched on, changed or taken away while T3 runs: what runs now started under the old
 * answer, so this server stops, and with it its agents and terminals. The app and the service start
 * it again with the new record. `stop` runs once. A setup that only begins stops nothing: nothing was
 * promised yet, and its record follows.
 */
export const watchRecord = Effect.fn("ProtectedGate.watchRecord")(function* (
  file: {
    readonly path: string;
    /** What the loaded policy said. Anything else that is there already came in between. */
    readonly loaded: "none" | "unfinished" | "recorded";
    /** The file does not hold the record (Linux): written again, it speaks of another one. */
    readonly recordElsewhere?: boolean;
  },
  stop: Effect.Effect<void>,
) {
  const fs = yield* FileSystem.FileSystem;
  const read = fs.readFileString(file.path).pipe(
    Effect.flatMap((text) =>
      file.recordElsewhere === true
        ? Effect.map(fs.stat(file.path), ({ ino, mtime }) => {
            const written = `${Option.getOrUndefined(ino)} ${Option.getOrUndefined(mtime)?.getTime()}`;
            return `${recordText(text)} ${written}`;
          })
        : Effect.succeed(recordText(text)),
    ),
    Effect.catchTags({
      PlatformError: (error) => Effect.succeed(error.reason._tag === "NotFound" ? "" : undefined),
    }),
  );
  const atStart =
    file.loaded === "none" ? "" : file.loaded === "unfinished" ? UNFINISHED : yield* read;
  let unread = 0;
  yield* read.pipe(
    Effect.map((now) => {
      // A file that is just being written is read again; one that stays unreadable is a change.
      unread = now === undefined ? unread + 1 : 0;
      if (now === undefined) return atStart !== undefined && unread > 2;
      return now !== atStart && !(atStart === "" && now === UNFINISHED);
    }),
    Effect.repeat({ schedule: Schedule.spaced("2 seconds"), until: (changed) => changed }),
  );
  yield* Effect.logWarning(
    "The record of protected projects changed. T3 stops, so that nothing started before goes on.",
  );
  yield* stop;
});

/** Watches the file this machine's record comes from, and in WSL Windows' own beside it. */
export const layerWatch = Layer.effectDiscard(
  Effect.gen(function* () {
    const policy = yield* ManagedPolicy.ManagedPolicy;
    const windows =
      (yield* HostProcess.Platform) === "linux" && (yield* isWsl)
        ? yield* windowsPolicyInWsl()
        : undefined;
    // Stop as a SIGTERM would: runMain's listener interrupts the server, so its shutdown path runs.
    const stop = Effect.sync(() => void process.emit("SIGTERM"));
    const key = policy.document?.protectedProjects;
    const own = {
      path: policy.path,
      loaded: key === undefined ? "none" : "setup" in key ? "unfinished" : "recorded",
      recordElsewhere: key !== undefined && !("setup" in key) && !("projects" in key),
    } as const;
    yield* watchRecord(own, stop).pipe(Effect.forkScoped);
    if (windows !== undefined) {
      const loaded = protectedRecordOf(policy).kind === "none" ? "none" : "recorded";
      yield* watchRecord({ path: windows, loaded }, stop).pipe(Effect.forkScoped);
    }
  }),
);
