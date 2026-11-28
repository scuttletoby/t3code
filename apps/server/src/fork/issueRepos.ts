// @effect-diagnostics nodeBuiltinImport:off - read at one seam step in IssueService's methods, whose callers' context is not ours to widen; a FileSystem requirement would change upstream's layer.
/**
 * Fork (`.t3code/issues.json`): the repositories a project names narrow the ones T3 guesses from
 * its git remotes, so a fork checkout never lists or writes its upstream. It only narrows: a name
 * no git remote names is ignored, since the file comes with any clone. Per project: one without
 * the file keeps upstream's guess, upstream included, whatever projects sit next to it.
 */
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

import {
  FORK_ISSUES_CONFIG_PATH,
  ForkIssuesConfig,
  IssueOperationError,
  type ProjectId,
} from "@t3tools/contracts";
import { fromLenientJson } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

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

export const readIssuesConfig = (workspaceRoot: string): Effect.Effect<IssuesConfigRead> => {
  const file = NodePath.join(workspaceRoot, ...FORK_ISSUES_CONFIG_PATH);
  return Effect.tryPromise({
    try: () => NodeFSP.readFile(file, "utf8"),
    catch: (cause) => String((cause as { readonly code?: unknown } | undefined)?.code ?? cause),
  }).pipe(
    Effect.flatMap((raw) =>
      decodeConfig(raw).pipe(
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
 * the seam lines that explain why such a project serves no issue there (announced in
 * .github/fork-seams.json; see `unreadableFileFailure`).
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
    registry: { readonly standalone: ReadonlyArray<{ readonly kind: string }> },
  ) =>
  <B extends Binding>(bindings: ReadonlyArray<B>): Effect.Effect<ReadonlyArray<B>> =>
    readIssuesConfig(project.workspaceRoot).pipe(
      Effect.flatMap((config) => {
        const standaloneKinds = new Set(registry.standalone.map((tracker) => tracker.kind));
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
