/**
 * Fork (placement P7): a `delegate_task` worktree child on a linked machine, which upstream refuses.
 * With placement on, it runs there only from the parent's pushed commit, in a worktree at exactly
 * that commit. Placement off leaves upstream's refusal; the caller names the machine (P8 picks).
 */
import { type ProjectId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadLaunchWorkspaceStrategy } from "@t3tools/contracts/orchestrationV2";
import {
  type OrchestratorMcpDelegateTaskInput,
  OrchestratorMcpFailure,
} from "@t3tools/contracts/orchestratorMcp";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import { makePlacedWorktreePins } from "./placedWorktreePins.ts";
import { readPlacementForThisOs } from "./placementRead.ts";

/**
 * The commit pinned for one call. A symbol key: object spread keeps it, and no decoded tool input
 * can hold one, so an agent cannot name a base that skipped the check.
 */
const PINNED: unique symbol = Symbol("fork placement P7: the pinned worktree commit");

interface Pinned {
  readonly [PINNED]?: { readonly commitSha: string };
}

/** What `delegate_task`'s remote branch spreads into the call: nothing, or the pinned child. */
export type RemoteWorktreeSpread = { readonly isolation?: "shared" };

/** A full commit id (SHA-1 or SHA-256): only these are fetched, never a branch or a revision. */
const FULL_COMMIT = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/u;

export const REFUSED_PREFIX =
  'Isolation "worktree" on a linked machine starts the child from the parent\'s pushed commit.';
export const REFUSED_HINT =
  "Push it (the branch's tip or a commit behind it), or omit isolation to work in that machine's checkout.";

export type PushedCheck =
  | { readonly pushed: true; readonly commitSha: string }
  | { readonly pushed: false; readonly reason: string };

const short = (sha: string) => sha.slice(0, 12);

/**
 * Whether the checkout at `cwd` has its HEAD commit on its branch's remote, read now: the branch's
 * upstream (or the same name on `origin`) is fetched, so a force-push is seen, and a stale
 * tracking ref is never trusted. Never fails: each problem is a reason.
 */
export const checkPushed = Effect.fn("PlacedWorktree.checkPushed")(function* (
  git: GitVcsDriver.GitVcsDriver["Service"],
  cwd: string,
) {
  const head = yield* git
    .resolveCommit({ cwd, revision: "HEAD" })
    .pipe(Effect.asSome, Effect.orElseSucceed(Option.none));
  if (Option.isNone(head)) {
    return {
      pushed: false,
      reason: "The parent's checkout has no commit (or is no Git checkout).",
    } satisfies PushedCheck;
  }
  const commitSha = head.value.commitSha;
  const branch = yield* git.readCurrentBranch(cwd).pipe(Effect.orElseSucceed(() => null));
  if (branch === null) {
    return {
      pushed: false,
      reason: `The parent's checkout is on no branch (at ${short(commitSha)}), so its commit cannot be checked against a remote.`,
    } satisfies PushedCheck;
  }
  const tracked = yield* git
    .resolveWorktreeBaseRemote({ cwd, refName: branch })
    .pipe(Effect.orElseSucceed(() => null));
  const primary =
    tracked === null
      ? null
      : yield* git.resolvePrimaryRemoteName(cwd).pipe(Effect.orElseSucceed(() => null));
  if (tracked === null || primary === null) {
    return {
      pushed: false,
      reason: `Branch ${branch} has no remote to check its commit against.`,
    } satisfies PushedCheck;
  }
  // The machine there fetches the commit from its own primary remote (origin, else its first), so
  // the check reads this checkout's primary remote too: a branch pushed only elsewhere is refused.
  const remote =
    tracked.remoteName === primary
      ? tracked
      : { remoteName: primary, branchName: tracked.branchName };
  const where = `${remote.remoteName}/${remote.branchName}`;
  const elsewhere =
    tracked.remoteName === primary
      ? ""
      : ` (branch ${branch} tracks ${tracked.remoteName}/${tracked.branchName}, but the machine there fetches from its primary remote, ${primary}: push it to ${primary} too)`;
  const tip = yield* git.fetchWorktreeBaseCommit({ cwd, refName: branch, remote }).pipe(
    Effect.map((found) => ({ read: true as const, found })),
    Effect.orElseSucceed(() => ({ read: false as const, found: null })),
  );
  if (!tip.read) {
    return {
      pushed: false,
      reason: `${remote.remoteName} could not be read now (offline or no access), so ${short(commitSha)} is not known to be on ${where}.`,
    } satisfies PushedCheck;
  }
  if (tip.found === null) {
    return {
      pushed: false,
      reason: `${where} is not on the remote, so ${short(commitSha)} is not pushed${elsewhere}.`,
    } satisfies PushedCheck;
  }
  if (tip.found.commitSha === commitSha) return { pushed: true, commitSha } satisfies PushedCheck;
  const ancestor = yield* git
    .execute({
      operation: "PlacedWorktree.isAncestor",
      cwd,
      args: ["merge-base", "--is-ancestor", commitSha, tip.found.commitSha],
      allowNonZeroExit: true,
      timeoutMs: 10_000,
    })
    .pipe(
      Effect.map((result): number | null => result.exitCode),
      Effect.orElseSucceed(() => null),
    );
  if (ancestor === 0) return { pushed: true, commitSha } satisfies PushedCheck;
  return {
    pushed: false,
    reason:
      ancestor === 1
        ? `${short(commitSha)} is not on ${where} (at ${short(tip.found.commitSha)}): it has commits the remote lacks, or the branch there was rewritten${elsewhere}.`
        : `Whether ${short(commitSha)} is on ${where} could not be read.`,
  } satisfies PushedCheck;
});

/**
 * A call placement sends on (P8, or a full machine's spill): pinned whatever `placement.mode`
 * says, since a placed child must start from the parent's commit. A symbol, as {@link PINNED}.
 */
const PLACED: unique symbol = Symbol("fork placement: a call placement sent to a linked machine");

export const asPlaced = <T extends object>(input: T): T => ({ ...input, [PLACED]: true });

/** The spread that sends the call on as shared, with `commitSha` pinned for the launch there. */
const pinnedSpread = (commitSha: string): RemoteWorktreeSpread => {
  const pinned: RemoteWorktreeSpread & Pinned = { isolation: "shared", [PINNED]: { commitSha } };
  return pinned;
};

/**
 * `delegate_task`'s check before a task goes to a linked machine. Nothing unless the task asks for
 * a worktree and placement is on or placed it; then the pinned child, or `parent_not_pushed`. A retry (the same
 * clientRequestId) gets the first call's pin before anything is checked, so the launch sent again
 * is the first one: the machine there replays the thread it started, or starts it at that commit.
 */
export const makeRemoteWorktree = Effect.fnUntraced(function* () {
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const git = yield* Effect.serviceOption(GitVcsDriver.GitVcsDriver);
  const pins = yield* makePlacedWorktreePins;

  const refuse = (reason: string) =>
    new OrchestratorMcpFailure({
      code: "parent_not_pushed",
      message: `${REFUSED_PREFIX} ${reason} ${REFUSED_HINT}`,
    });

  return Effect.fn("PlacedWorktree.remoteWorktree")(function* (
    scope: { readonly threadId: ThreadId; readonly requestNamespace: string },
    input: Pick<OrchestratorMcpDelegateTaskInput, "isolation" | "clientRequestId">,
  ) {
    const none: RemoteWorktreeSpread = {};
    if (input.isolation !== "worktree") return none;
    const { threadId } = scope;
    // The same parts as the task's own keys (the launch there, the record here).
    const key =
      input.clientRequestId === undefined
        ? undefined
        : [scope.requestNamespace, threadId, input.clientRequestId]
            .map(encodeURIComponent)
            .join(":");
    // A retry's pin is read before placement: with placement turned off since, the retry still
    // sends the first launch, so the machine there replays the task it started (see the docs).
    if (pins !== undefined && key !== undefined) {
      const first = yield* pins.get(key);
      if (first !== undefined) {
        yield* Effect.logInfo("placement.pinned-remote-worktree-retry", {
          threadId,
          commitSha: first,
        });
        return pinnedSpread(first);
      }
    }
    const settings = yield* serverSettings.getSettings.pipe(Effect.option);
    // Placement off and not placed (or unreadable settings): upstream's refusal stands, as before.
    if (Option.isNone(settings)) return none;
    const placed = (input as { readonly [PLACED]?: true })[PLACED] === true;
    if (!placed && (yield* readPlacementForThisOs(settings.value)).mode === "off") return none;
    if (Option.isNone(git) || Option.isNone(projects)) {
      return yield* refuse("This server cannot read Git checkouts, so the commit is not checked.");
    }
    const shell = yield* threads.getThreadShell(threadId).pipe(Effect.orElseSucceed(() => null));
    if (shell === null) return yield* refuse("The parent thread was not found.");
    const cwd =
      shell.worktreePath ??
      (yield* projects.value.getById(shell.projectId).pipe(
        Effect.map((project) => Option.getOrUndefined(project)?.workspaceRoot),
        Effect.orElseSucceed(() => undefined),
      ));
    if (cwd === undefined) return yield* refuse("The parent's project was not found.");
    const check = yield* checkPushed(git.value, cwd);
    if (!check.pushed) return yield* refuse(check.reason);
    // Recorded before anything is sent: a call stopped after the launch still has its pin. A call
    // with the same key at the same time may have pinned first; its pin stands.
    const commitSha =
      pins === undefined || key === undefined
        ? check.commitSha
        : yield* pins.pin(key, check.commitSha).pipe(
            Effect.mapError(
              (issue) =>
                new OrchestratorMcpFailure({
                  code: "orchestration_error",
                  message: `${REFUSED_PREFIX} The checked commit could not be recorded for a retry: ${issue}. Nothing was sent; retry with the same clientRequestId.`,
                }),
            ),
          );
    yield* Effect.logInfo("placement.pinned-remote-worktree", { threadId, commitSha });
    return pinnedSpread(commitSha);
  });
});

/** The launch's worktree at the commit pinned on `input`, or nothing (the launch as upstream's). */
export const launchWorkspace = (
  input: object,
): { readonly workspaceStrategy?: OrchestrationV2ThreadLaunchWorkspaceStrategy } => {
  const pinned = (input as Pinned)[PINNED];
  return pinned === undefined
    ? {}
    : {
        workspaceStrategy: { type: "worktree", baseRef: pinned.commitSha, startFromOrigin: false },
      };
};

/** A fetch's quarantine folder in the checkout's Git folder, by this prefix. */
const QUARANTINE_PREFIX = "t3-placed-fetch-";

/** A quarantine this old was left by a server that stopped mid-fetch: removed at the next fetch. */
const STALE_QUARANTINE = Duration.minutes(10);

/**
 * `git fetch -- <remote> <commit>` into a quarantine object folder (the checkout's objects as an
 * alternate), moved in only once the fetch succeeded. So a fetch stopped part way (a timeout, an
 * interruption) leaves no `tmp_pack_*` in the checkout; FETCH_HEAD and the refs are not written.
 */
const fetchQuarantined = Effect.fn("PlacedWorktree.fetchQuarantined")(function* (
  git: GitVcsDriver.GitVcsDriver["Service"],
  fs: FileSystem.FileSystem,
  path: Path.Path,
  input: {
    readonly cwd: string;
    readonly remote: string;
    readonly commitSha: string;
    readonly timeout: Duration.Duration;
  },
) {
  const { cwd } = input;
  const gitPath = (args: ReadonlyArray<string>) =>
    git
      .execute({ operation: "PlacedWorktree.gitPath", cwd, args, timeoutMs: 10_000 })
      .pipe(Effect.map((result) => path.resolve(cwd, result.stdout.trim())));
  const objects = yield* gitPath(["rev-parse", "--git-path", "objects"]);
  const common = yield* gitPath(["rev-parse", "--git-common-dir"]);
  // A server stopped mid-fetch (killed, a crash) left its quarantine: only this prefix is removed.
  const now = DateTime.toEpochMillis(yield* DateTime.now);
  for (const name of yield* fs.readDirectory(common)) {
    if (!name.startsWith(QUARANTINE_PREFIX)) continue;
    const left = path.join(common, name);
    const mtime = yield* fs.stat(left).pipe(
      Effect.map((info) => Option.getOrUndefined(info.mtime)?.getTime()),
      Effect.orElseSucceed(() => undefined),
    );
    if (mtime !== undefined && now - mtime > Duration.toMillis(STALE_QUARANTINE)) {
      yield* fs.remove(left, { recursive: true }).pipe(Effect.ignore);
    }
  }
  yield* Effect.acquireUseRelease(
    fs.makeTempDirectory({ directory: common, prefix: QUARANTINE_PREFIX }),
    (quarantine) =>
      Effect.gen(function* () {
        const quarantined = path.join(quarantine, "objects");
        yield* fs.makeDirectory(path.join(quarantined, "pack"), { recursive: true });
        yield* git
          .execute({
            operation: "PlacedWorktree.fetchPinnedBase",
            cwd,
            args: [
              // One pack, never loose objects, so the move below is a few renames.
              "-c",
              "fetch.unpackLimit=1",
              "-c",
              "transfer.unpackLimit=1",
              "fetch",
              "--quiet",
              "--no-tags",
              "--no-write-fetch-head",
              "--no-auto-maintenance",
              "--",
              input.remote,
              input.commitSha,
            ],
            env: { GIT_OBJECT_DIRECTORY: quarantined, GIT_ALTERNATE_OBJECT_DIRECTORIES: objects },
            timeoutMs: Duration.toMillis(input.timeout) + 5_000,
          })
          .pipe(
            Effect.timeoutOrElse({
              duration: input.timeout,
              orElse: () =>
                Effect.fail(`it took longer than ${Duration.format(input.timeout)}` as const),
            }),
          );
        // Packs before their indexes (as Git moves a quarantine), so no reader sees an index
        // without its pack; a `.keep` stays behind with the quarantine.
        const rank = (name: string) =>
          name.endsWith(".pack") ? 0 : name.endsWith(".idx") ? 3 : name.endsWith(".rev") ? 1 : 2;
        const packs = (yield* fs.readDirectory(path.join(quarantined, "pack")))
          .filter((name) => name.startsWith("pack-") && !name.endsWith(".keep"))
          .toSorted((left, right) => rank(left) - rank(right));
        yield* Effect.uninterruptible(
          Effect.forEach(packs, (name) => {
            const target = path.join(objects, "pack", name);
            return fs
              .exists(target)
              .pipe(
                Effect.flatMap((exists) =>
                  exists ? Effect.void : fs.rename(path.join(quarantined, "pack", name), target),
                ),
              );
          }),
        );
      }),
    (quarantine) => fs.remove(quarantine, { recursive: true }).pipe(Effect.ignore),
  );
});

/** How long the fetch of the pinned commit there may take (it is one commit). */
const PINNED_FETCH_SECONDS = 60;

/**
 * There, before upstream's base check: a launch its peer link sent, with placement on here, at a
 * full commit id this checkout lacks fetches it from this checkout's primary remote. If it cannot,
 * the launch is refused naming the commit and the remote; no thread is made.
 */
export const fetchPinnedBase = Effect.fn("PlacedWorktree.fetchPinnedBase")(function* (args: {
  readonly projectId: ProjectId;
  readonly strategy: OrchestrationV2ThreadLaunchWorkspaceStrategy | undefined;
  readonly input: { readonly delegatedFrom?: unknown };
  readonly replaying: boolean;
  /** How long the fetch may take; tests shorten it. */
  readonly fetchSeconds?: number;
}) {
  const { strategy } = args;
  // Only a linked machine's own call (its peer link is the client), never an agent here that
  // writes delegatedFrom into its t3_thread_launch, nor a thread that inherited a link.
  const call = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
  if (
    args.replaying ||
    Option.isNone(call) ||
    call.value.client?.linked !== true ||
    args.input.delegatedFrom === undefined ||
    strategy?.type !== "worktree" ||
    strategy.startFromOrigin === true ||
    !FULL_COMMIT.test(strategy.baseRef)
  ) {
    return;
  }
  const commitSha = strategy.baseRef;
  // Placement off here (or settings that cannot be read): upstream's base check decides alone.
  const serverSettings = yield* Effect.serviceOption(ServerSettings.ServerSettingsService);
  if (Option.isNone(serverSettings)) return;
  const settings = yield* serverSettings.value.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) return;
  if ((yield* readPlacementForThisOs(settings.value)).mode === "off") return;
  const git = yield* Effect.serviceOption(GitVcsDriver.GitVcsDriver);
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const fs = yield* Effect.serviceOption(FileSystem.FileSystem);
  const path = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(git) || Option.isNone(projects) || Option.isNone(fs) || Option.isNone(path)) {
    return;
  }
  const cwd = yield* projects.value.getById(args.projectId).pipe(
    Effect.map((project) => Option.getOrUndefined(project)?.workspaceRoot),
    Effect.orElseSucceed(() => undefined),
  );
  if (cwd === undefined) return;
  const refuse = (why: string) =>
    new OrchestratorMcpFailure({
      code: "invalid_request",
      message: `The worktree cannot start from ${commitSha}, the parent's pushed commit that the linked machine pinned for this task: ${why} No thread was created. A retry with the same clientRequestId sends this same commit again, so it starts once this machine can get that commit; to start from a newer commit, retry with a new clientRequestId.`,
    });
  const exits = (operation: string, gitArgs: ReadonlyArray<string>) =>
    git.value
      .execute({ operation, cwd, args: gitArgs, allowNonZeroExit: true, timeoutMs: 10_000 })
      .pipe(
        Effect.map((result) => result.exitCode === 0),
        Effect.orElseSucceed(() => false),
      );
  const hasPinned = exits("PlacedWorktree.hasPinnedBase", [
    "cat-file",
    "-e",
    `${commitSha}^{commit}`,
  ]);
  // Upstream's base check passes on an unborn HEAD, and provisioning then falls back to the
  // default branch: refused here, so the child never starts anywhere but the pinned commit.
  if (
    !(yield* exits("PlacedWorktree.hasHead", ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"]))
  ) {
    return yield* refuse(
      "this machine's checkout of the project has no commit yet (its HEAD is unborn), or is no Git checkout. Fetch the repository there and check out a branch first.",
    );
  }
  if (yield* hasPinned) return;
  const remote = yield* git.value
    .resolvePrimaryRemoteName(cwd)
    .pipe(
      Effect.mapError(() =>
        refuse("it is not in this machine's checkout, which has no remote to fetch it from."),
      ),
    );
  yield* fetchQuarantined(git.value, fs.value, path.value, {
    cwd,
    remote,
    commitSha,
    timeout: Duration.seconds(args.fetchSeconds ?? PINNED_FETCH_SECONDS),
  }).pipe(
    Effect.mapError((error) =>
      refuse(
        `it is not in this machine's checkout, and fetching it from ${remote} failed (${
          typeof error === "string" ? error : "detail" in error ? error.detail : error.message
        }). Either ${remote} here is not the remote the parent pushed it to, or that server does not serve a commit by its id (Git protocol v0 serves only branch and tag tips): push it to ${remote} as a branch tip.`,
      ),
    ),
  );
  if (!(yield* hasPinned)) {
    return yield* refuse(`${remote} sent no such commit.`);
  }
});
