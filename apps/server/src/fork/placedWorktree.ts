/**
 * Fork (placement P7): a `delegate_task` worktree child on a linked machine, which upstream refuses.
 * With placement on, it runs there only from the parent's pushed commit, in a worktree at exactly
 * that commit. Placement off leaves upstream's refusal; the caller names the machine (P8 picks).
 */
import {
  type OrchestrationV2ThreadLaunchWorkspaceStrategy,
  type OrchestratorMcpDelegateTaskInput,
  OrchestratorMcpFailure,
  type ProjectId,
  type ThreadId,
} from "@t3tools/contracts";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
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

/** How long the commit check there may wait for the fetch of the commit (it is one commit). */
export const PINNED_FETCH_TIMEOUT = Duration.seconds(60);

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
  const remote = yield* git
    .resolveWorktreeBaseRemote({ cwd, refName: branch })
    .pipe(Effect.orElseSucceed(() => null));
  if (remote === null) {
    return {
      pushed: false,
      reason: `Branch ${branch} has no remote to check its commit against.`,
    } satisfies PushedCheck;
  }
  const where = `${remote.remoteName}/${remote.branchName}`;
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
      reason: `${where} is not on the remote, so ${short(commitSha)} is not pushed.`,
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
        ? `${short(commitSha)} is not on ${where} (at ${short(tip.found.commitSha)}): it has commits the remote lacks, or the branch there was rewritten.`
        : `Whether ${short(commitSha)} is on ${where} could not be read.`,
  } satisfies PushedCheck;
});

/**
 * `delegate_task`'s check before a task goes to a linked machine. Nothing unless the task asks for
 * a worktree and placement is on; then the pinned child, or `parent_not_pushed`.
 */
export const makeRemoteWorktree = Effect.fnUntraced(function* () {
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const git = yield* Effect.serviceOption(GitVcsDriver.GitVcsDriver);

  const refuse = (reason: string) =>
    new OrchestratorMcpFailure({
      code: "parent_not_pushed",
      message: `${REFUSED_PREFIX} ${reason} ${REFUSED_HINT}`,
    });

  return Effect.fn("PlacedWorktree.remoteWorktree")(function* (
    threadId: ThreadId,
    input: Pick<OrchestratorMcpDelegateTaskInput, "isolation">,
  ) {
    const none: RemoteWorktreeSpread = {};
    if (input.isolation !== "worktree") return none;
    const settings = yield* serverSettings.getSettings.pipe(Effect.option);
    // Placement off (or unreadable settings): upstream's refusal stands, as before.
    if (Option.isNone(settings)) return none;
    if ((yield* readPlacementForThisOs(settings.value)).mode === "off") return none;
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
    yield* Effect.logInfo("placement.pinned-remote-worktree", {
      threadId,
      commitSha: check.commitSha,
    });
    const pinned: RemoteWorktreeSpread & Pinned = {
      isolation: "shared",
      [PINNED]: { commitSha: check.commitSha },
    };
    return pinned as RemoteWorktreeSpread;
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

/**
 * There, before upstream's base check: a launch from a linked machine (`delegatedFrom`) asking for
 * a worktree at a full commit id this checkout lacks fetches that commit from this checkout's own
 * remote (never a URL the sender names). Never fails: a failed or slow fetch is logged, and the
 * base check then refuses the launch with no thread made.
 */
export const fetchPinnedBase = Effect.fn("PlacedWorktree.fetchPinnedBase")(
  function* (args: {
    readonly projectId: ProjectId;
    readonly strategy: OrchestrationV2ThreadLaunchWorkspaceStrategy | undefined;
    readonly input: { readonly delegatedFrom?: unknown };
    readonly replaying: boolean;
  }) {
    const { strategy } = args;
    if (
      args.replaying ||
      args.input.delegatedFrom === undefined ||
      strategy?.type !== "worktree" ||
      strategy.startFromOrigin === true ||
      !FULL_COMMIT.test(strategy.baseRef)
    ) {
      return;
    }
    const commitSha = strategy.baseRef;
    const git = yield* Effect.serviceOption(GitVcsDriver.GitVcsDriver);
    const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
    if (Option.isNone(git) || Option.isNone(projects)) return;
    const cwd = yield* projects.value.getById(args.projectId).pipe(
      Effect.map((project) => Option.getOrUndefined(project)?.workspaceRoot),
      Effect.orElseSucceed(() => undefined),
    );
    if (cwd === undefined) return;
    const has = yield* git.value
      .execute({
        operation: "PlacedWorktree.hasPinnedBase",
        cwd,
        args: ["cat-file", "-e", `${commitSha}^{commit}`],
        allowNonZeroExit: true,
        timeoutMs: 10_000,
      })
      .pipe(
        Effect.map((result) => result.exitCode === 0),
        Effect.orElseSucceed(() => false),
      );
    if (has) return;
    const fetched = yield* git.value
      .fetchRefCommit({ cwd, ref: commitSha })
      .pipe(Effect.timeoutOption(PINNED_FETCH_TIMEOUT));
    if (Option.isNone(fetched)) {
      yield* Effect.logWarning("placement.pinned-base-fetch-timed-out", { commitSha });
    }
  },
  Effect.catchCause((cause) => Effect.logWarning("placement.pinned-base-fetch-failed", { cause })),
);
