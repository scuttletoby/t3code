// oxlint-disable effecttsgo/node-builtin-import -- read at one seam step in IssueService's methods, whose callers' context is not ours to widen; a FileSystem requirement would change upstream's layer.
/**
 * Fork (`.t3code/issues.json`): the repositories a project names narrow the ones T3 guesses from
 * its git remotes, so a fork checkout never lists or writes its upstream. It only narrows: a name
 * no git remote names is ignored, since the file comes with any clone. Per project: one without
 * the file keeps upstream's guess, upstream included, whatever projects sit next to it.
 */
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

import {
  FORK_ISSUES_CONFIG_PATH,
  ForkIssuesConfig,
  isGitHubIssueRepository,
  IssueTrackerConnectionError,
  type IssueTrackerProjectBinding,
  type IssueError,
  IssueOperationError,
  type ProjectId,
} from "@t3tools/contracts";
import { fromLenientJson } from "@t3tools/shared/schemaJson";
import {
  IssueTrackerError,
  type IssueTrackerApi,
} from "@t3tools/source-control-core/server/IssueTracker";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as Option from "effect/Option";
import type { ProjectService } from "../project/ProjectService.ts";

const decodeConfig = Schema.decodeUnknownEffect(fromLenientJson(ForkIssuesConfig));

const FILE = NodePath.join(...FORK_ISSUES_CONFIG_PATH);

/**
 * What the file says: absent (keep the guess), the named repositories, or unreadable. `version`
 * names what was read (the content's hash, or the read error), so a warning is logged once per
 * version of the file, not on every request.
 */
export type IssuesConfigRead =
  | { readonly kind: "absent" }
  | {
      readonly kind: "named";
      readonly repositories: ReadonlyArray<string> | undefined;
      readonly version: string;
    }
  | { readonly kind: "unreadable"; readonly detail: string; readonly version: string };

const contentVersion = (raw: string) =>
  NodeCrypto.createHash("sha256").update(raw).digest("hex").slice(0, 16);

/** The largest file read: the schema allows 50 names, which fit many times over. */
const MAX_ISSUES_CONFIG_BYTES = 64 * 1024;

/** What is in the file's place, when it is not a small regular file to read. */
class NotReadable {
  readonly detail: string;
  readonly version: string;
  constructor(detail: string, version: string) {
    this.detail = detail;
    this.version = version;
  }
}

// The file comes with any clone, so its place may hold anything git keeps. A symbolic link is
// refused (it may point anywhere, a device or a FIFO among them); the open never blocks, and
// only a regular file of at most MAX_ISSUES_CONFIG_BYTES is read, never more than that. Windows has
// no O_NOFOLLOW (its open follows the link), so there the link is looked for first.
const OPEN_FLAGS =
  NodeFS.constants.O_RDONLY |
  (NodeFS.constants.O_NONBLOCK ?? 0) |
  (NodeFS.constants.O_NOFOLLOW ?? 0);

const readSmallRegularFile = async (file: string): Promise<string | NotReadable> => {
  if (NodeFS.constants.O_NOFOLLOW === undefined && (await NodeFSP.lstat(file)).isSymbolicLink()) {
    return new NotReadable("It is a symbolic link.", "symbolic link");
  }
  const handle = await NodeFSP.open(file, OPEN_FLAGS);
  try {
    const stat = await handle.stat();
    if (!stat.isFile()) return new NotReadable("It is not a regular file.", "not a regular file");
    if (stat.size > MAX_ISSUES_CONFIG_BYTES) return tooLarge(stat);
    const buffer = Buffer.alloc(MAX_ISSUES_CONFIG_BYTES + 1);
    let length = 0;
    while (length < buffer.length) {
      const { bytesRead } = await handle.read(buffer, length, buffer.length - length, length);
      if (bytesRead === 0) break;
      length += bytesRead;
    }
    if (length > MAX_ISSUES_CONFIG_BYTES) return tooLarge(stat);
    return buffer.toString("utf8", 0, length);
  } finally {
    await handle.close();
  }
};

const tooLarge = (stat: NodeFS.Stats) =>
  new NotReadable(
    `It is larger than ${MAX_ISSUES_CONFIG_BYTES} bytes.`,
    `too large ${stat.size} ${stat.mtimeMs}`,
  );

export const readIssuesConfig = (workspaceRoot: string): Effect.Effect<IssuesConfigRead> => {
  const file = NodePath.join(workspaceRoot, ...FORK_ISSUES_CONFIG_PATH);
  return Effect.tryPromise({
    try: () => readSmallRegularFile(file),
    catch: (cause) => String((cause as { readonly code?: unknown } | undefined)?.code ?? cause),
  }).pipe(
    Effect.flatMap((raw) =>
      raw instanceof NotReadable
        ? Effect.succeed<IssuesConfigRead>({
            kind: "unreadable",
            detail: raw.detail,
            version: raw.version,
          })
        : decodeConfig(raw).pipe(
            Effect.map((config): IssuesConfigRead => ({
              kind: "named",
              repositories: config.repositories,
              version: contentVersion(raw),
            })),
            Effect.catch((error) =>
              Effect.succeed<IssuesConfigRead>({
                kind: "unreadable",
                detail: String(error),
                version: contentVersion(raw),
              }),
            ),
          ),
    ),
    Effect.catch((code) =>
      Effect.succeed<IssuesConfigRead>(
        code === "ENOENT" || code === "ENOTDIR"
          ? { kind: "absent" }
          : code === "ELOOP"
            ? {
                kind: "unreadable",
                detail: "It is a symbolic link, which is never followed.",
                version: "symbolic link",
              }
            : {
                kind: "unreadable",
                detail: `The file could not be read (${code}).`,
                version: `error ${code}`,
              },
      ),
    ),
  );
};

interface Binding {
  readonly tracker: string;
  readonly host: string;
  readonly scope: string;
}

/** The bindings a project lists after its file, and the named repositories it ignored. */
export interface AppliedIssuesConfig<B> {
  readonly bindings: ReadonlyArray<B>;
  /** Named in the file but guessed from no git remote: neither listed nor writable. */
  readonly ignored: ReadonlyArray<string>;
}

/**
 * The bindings a project lists after its file: standalone trackers', then the guessed git-host
 * ones the file names, in its order. A name git did not guess is ignored, never served (a link
 * there opens read-only, as any repository on the host does). An unreadable file lists no git-host
 * repository, since the guess would list the upstream it leaves out.
 */
export function applyIssuesConfig<B extends Binding>(
  bindings: ReadonlyArray<B>,
  standaloneKinds: ReadonlySet<string>,
  config: IssuesConfigRead,
): AppliedIssuesConfig<B> {
  if (config.kind === "absent") return { bindings, ignored: [] };
  if (config.kind === "named" && config.repositories === undefined) {
    return { bindings, ignored: [] };
  }
  const standalone = bindings.filter((binding) => standaloneKinds.has(binding.tracker));
  if (config.kind === "unreadable") return { bindings: standalone, ignored: [] };
  const gitHost = bindings.filter((binding) => !standaloneKinds.has(binding.tracker));
  const named: B[] = [];
  const ignored: string[] = [];
  const seen = new Set<string>();
  for (const scope of config.repositories ?? []) {
    const key = scope.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const guessed = gitHost.filter((binding) => binding.scope.toLowerCase() === key);
    if (guessed.length > 0) named.push(...guessed);
    else ignored.push(scope);
  }
  return { bindings: [...standalone, ...named], ignored };
}

/**
 * What was last logged for each project's file, so a broken file (or a name it ignores) is
 * logged once per version of the file and of its git remotes, not on every request. Cleared when
 * the file reads clean again, so the next breakage is logged too. A server restart logs it again.
 */
const logged = new Map<string, string>();

/**
 * Projects whose file could not be read at their last read, with the git hosts it hid. Read by
 * `unreadableFileFailure`, which explains why such a project serves no issue there.
 */
const unreadable = new Map<
  ProjectId,
  { readonly title: string; readonly hosts: ReadonlySet<string> }
>();

const logOnce = (
  workspaceRoot: string,
  version: string | null,
  log: () => Effect.Effect<void>,
): Effect.Effect<void> =>
  Effect.suspend(() => {
    if (version === null) {
      logged.delete(workspaceRoot);
      return Effect.void;
    }
    if (logged.get(workspaceRoot) === version) return Effect.void;
    logged.set(workspaceRoot, version);
    return log();
  });

/**
 * Why `projectId` serves no issue (on `host`, when given), when its file could not be read at its
 * last read; null otherwise. The real reason, rather than upstream's "no project is on the host"
 * or "cannot be browsed yet", which would be wrong for this project.
 */
export function unreadableFileFailure(
  projectId: ProjectId,
  host?: string | undefined,
): IssueOperationError | null {
  const entry = unreadable.get(projectId);
  const onHost = host?.trim().toLowerCase();
  if (entry === undefined || (onHost !== undefined && !entry.hosts.has(onHost))) return null;
  return unreadableError(entry.title);
}

/**
 * The same for an issue link on `host` that no project serves: fails with the reason when one of
 * the projects there are now (`projects`, so a deleted project's last read is never named) had
 * its unreadable file hide that host; succeeds otherwise, for upstream's own message.
 */
export const failWhenFileHidHost = <E>(
  host: string,
  projects: {
    readonly listShells: () => Effect.Effect<ReadonlyArray<{ readonly id: ProjectId }>, E>;
  },
): Effect.Effect<void, IssueOperationError> =>
  unreadable.size === 0
    ? Effect.void
    : projects.listShells().pipe(
        Effect.orElseSucceed(() => []),
        Effect.flatMap((shells) => {
          for (const shell of shells) {
            const failure = unreadableFileFailure(shell.id, host);
            if (failure !== null) return Effect.fail(failure);
          }
          return Effect.void;
        }),
      );

const unreadableError = (title: string) =>
  new IssueOperationError({
    operation: "issuesConfig",
    detail: `The project "${title}" has a ${FILE} that could not be read, so T3 Code reads none of its git host's issues until the file is fixed. The server log says what is wrong with it.`,
  });

/**
 * The seam's step: reads the project's file and applies it. A file that cannot be read, or that
 * names a repository git does not, is logged once per version of the file, so a typo shows in the
 * server log without filling it.
 */
export const namedRepositories =
  (
    project: { readonly id: ProjectId; readonly title: string; readonly workspaceRoot: string },
    registry: { readonly standaloneKinds: ReadonlyArray<string> },
  ) =>
  <B extends Binding>(bindings: ReadonlyArray<B>): Effect.Effect<ReadonlyArray<B>> =>
    readIssuesConfig(project.workspaceRoot).pipe(
      Effect.flatMap((config) => {
        const standaloneKinds = new Set(registry.standaloneKinds);
        const applied = applyIssuesConfig(bindings, standaloneKinds, config);
        const annotations = { workspaceRoot: project.workspaceRoot };
        if (config.kind === "unreadable") {
          unreadable.set(project.id, {
            title: project.title,
            hosts: new Set(
              bindings
                .filter((binding) => !standaloneKinds.has(binding.tracker))
                .map((binding) => binding.host.toLowerCase()),
            ),
          });
          return logOnce(project.workspaceRoot, `unreadable ${config.version}`, () =>
            Effect.logWarning(
              `${FILE} could not be read; the project lists no git-host repository until it is fixed.`,
            ).pipe(Effect.annotateLogs({ ...annotations, detail: config.detail })),
          ).pipe(Effect.as(applied.bindings));
        }
        unreadable.delete(project.id);
        if (applied.ignored.length === 0) {
          return logOnce(project.workspaceRoot, null, () => Effect.void).pipe(
            Effect.as(applied.bindings),
          );
        }
        const version = `ignored ${config.kind === "named" ? config.version : ""} ${applied.ignored.join(" ")}`;
        return logOnce(project.workspaceRoot, version, () =>
          Effect.logWarning(
            `${FILE} names repositories no git remote of the project names; they are ignored, as the file only narrows the guessed ones: ${applied.ignored.join(", ")}.`,
          ).pipe(Effect.annotateLogs(annotations)),
        ).pipe(Effect.as(applied.bindings));
      }),
    );

export const __testing = {
  clear: () => {
    logged.clear();
    unreadable.clear();
  },
};

const githubSetup =
  "In Settings → Source control & issues → Issue trackers, set GitHub repository (owner/repo) for a project without a Git remote. Retrying without a change will not help.";

/** The existing Settings binding is a single choice. Never accept extra scopes or an account. */
export const validateGitHubBinding = (binding: IssueTrackerProjectBinding) =>
  isGitHubIssueRepository(binding.scope) &&
  binding.accountId === undefined &&
  !binding.additionalScopes?.length
    ? Effect.void
    : Effect.fail(
        new IssueTrackerConnectionError({
          tracker: binding.tracker,
          reason: "rejected",
          detail: "Enter one GitHub repository as owner/repo.",
        }),
      );

export function configuredRepository(binding: IssueTrackerProjectBinding | undefined) {
  return binding?.tracker === "github" && isGitHubIssueRepository(binding.scope)
    ? [
        {
          tracker: binding.tracker,
          host: "github.com",
          scope: binding.scope,
          accountId: null,
          fromSettings: true,
        },
      ]
    : [];
}

/** A redirect after a rename must not silently authorize another repository. */
export const verifyRepository = (project: {
  readonly api: IssueTrackerApi;
  readonly scope: string;
  readonly fromSettings?: boolean;
}) => {
  if (!project.fromSettings) return Effect.void;
  const refused = new IssueTrackerError({
    tracker: project.api.kind,
    operation: "verifyRepository",
    reason: "not-found",
    detail: `GitHub could not confirm ${project.scope}. Check repository access or update GitHub repository in Settings → Source control & issues → Issue trackers.`,
  });
  const read = project.api.repositoryName;
  if (!read) return Effect.fail(refused);
  return read(project.scope).pipe(
    Effect.mapError((error) => (error.reason === "not-found" ? refused : error)),
    Effect.filterOrFail(
      (name) => name.toLowerCase() === project.scope.toLowerCase(),
      () => refused,
    ),
    Effect.asVoid,
  );
};

export const checkRepository =
  (mapError: (error: IssueTrackerError) => IssueError) =>
  (project: Parameters<typeof verifyRepository>[0]) =>
    verifyRepository(project).pipe(Effect.mapError(mapError));

export const missingRepository = (operation: string, scope: string) =>
  new IssueOperationError({
    operation,
    detail: `The project does not track ${scope}. ${githubSetup}`,
  });

export const explainMissingBinding = Effect.fn("IssueRepos.explainMissingBinding")(function* (
  projects: ProjectService["Service"],
  projectId: ProjectId,
) {
  const shell = yield* projects.getShell(projectId).pipe(Effect.orElseSucceed(() => Option.none()));
  if (Option.isSome(shell) && shell.value.repositoryIdentity == null) {
    return yield* new IssueOperationError({
      operation: "scope",
      detail: `Project ${projectId} has no issue tracker. ${githubSetup}`,
    });
  }
});

// An issue transfer or a repository rename can change the URL. The link read already
// returns the canonical URL, so no additional request is needed.
export const checkLink =
  (
    project: {
      readonly fromSettings?: boolean;
      readonly scope: string;
      readonly writable: boolean;
    },
    key: string,
  ) =>
  ({ url }: { readonly url: string }) =>
    !project.fromSettings ||
    (project.writable &&
      url.toLowerCase() === `https://github.com/${project.scope.toLowerCase()}/issues/${key}`)
      ? Effect.void
      : Effect.fail(
          new IssueOperationError({
            operation: "link",
            detail: `The issue no longer matches ${project.scope}. Check the issue URL and GitHub repository in Settings → Source control & issues → Issue trackers.`,
          }),
        );

// Reading a URL may borrow another project's tracker. It cannot authorize links or edits.
export const guardIssueTarget = <E, R>(
  callerThread: () => Effect.Effect<{ readonly projectId: ProjectId } | undefined, E, R>,
) =>
  Effect.fn("IssueRepos.guardIssueTarget")(function* (
    target: {
      readonly host: string;
      readonly url: string | null;
      readonly projectId: ProjectId;
      readonly writable: boolean;
      readonly scope: string;
    },
    requested: ProjectId | undefined,
    operation: string,
  ) {
    if (target.host !== "github.com" || target.url === null) return;
    const projectId = requested ?? (yield* callerThread())?.projectId;
    if (!target.writable || (projectId !== undefined && target.projectId !== projectId))
      return yield* missingRepository(operation, target.scope);
  });
