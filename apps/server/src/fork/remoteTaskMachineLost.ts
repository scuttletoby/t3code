/**
 * Fork (placement P10, issues 883 and 884): a parent is told once per outage when its task's linked
 * machine has not answered for `LOST_AFTER` (with the branch last seen there), and once when it
 * answers again; nothing is re-run. Silence is counted in memory: after a restart, later, never twice.
 */
import {
  CommandId,
  type EnvironmentId,
  MessageId,
  type NodeId,
  type ProjectId,
  type ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { repositoryGroupingKeyOf } from "@t3tools/contracts/environment";
import { type OrchestrationV2Subagent } from "@t3tools/contracts/orchestrationV2";
import { reportLabel } from "@t3tools/provider-core/server/notification";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import { forkParked } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { admitSend, leaveLine } from "./agentSlotRoutes.ts";

/** A machine silent this long counts as lost for the tasks it runs. */
export const LOST_AFTER = Duration.minutes(10);
/** Between two probes of the machines that run open tasks. */
const POLL_INTERVAL = Duration.minutes(1);
/**
 * A refused notice keeps its place in the slot gate's line over 2 missed ticks (1 min each); the
 * gate's default (30 s) would drop it between two asks, so every later waiter would go first.
 */
const NOTICE_PLACE_STALE = Duration.minutes(5);
const PLACE = "remote-task-machine:";

/**
 * Fixed by parent, task and episode (`:1`, `:2`, ...): a restart or a second server process sends
 * no second notice of a kind for one outage; the next outage, after a back notice, is told again.
 */
const LOST_COMMAND = "server:remote-task-machine-lost:";
export const LOST_MESSAGE = "message:remote-task-machine-lost:";
const BACK_COMMAND = "server:remote-task-machine-back:";
const BACK_MESSAGE = "message:remote-task-machine-back:";

const SETTLED_TASK = new Set(["completed", "failed", "cancelled", "interrupted"]);

/**
 * What one probe of a machine says. `answers`: an address answered as that machine. `silent`: no
 * address answered. `unjudged`: the link cannot be used (expired, forgotten, no credential), which
 * upstream's follower ends the task for; it is no outage.
 */
export type Probe = "answers" | "silent" | "unjudged";

export type ProbeMachine = (environmentId: EnvironmentId) => Effect.Effect<Probe>;

/** Probes through this machine's links: `resolve` asks the machine's addresses, nothing more. */
export const makeProbe =
  (links: Pick<PeerLinks.PeerLinks["Service"], "resolve">): ProbeMachine =>
  (environmentId) =>
    links.resolve(environmentId).pipe(
      Effect.as("answers" as const),
      Effect.catch((error) =>
        Effect.succeed(
          error.reason === "unreachable" ? ("silent" as const) : ("unjudged" as const),
        ),
      ),
      // A probe that breaks says nothing about the machine.
      Effect.catchCause(() => Effect.succeed("unjudged" as const)),
    );

/**
 * When each machine was first found silent, since it last answered. Pure: the watcher feeds it
 * one probe per machine and tick.
 */
const observe = (
  silentSince: Map<EnvironmentId, number>,
  environmentId: EnvironmentId,
  probe: Probe,
  now: number,
): void => {
  if (probe !== "silent") {
    silentSince.delete(environmentId);
    return;
  }
  if (!silentSince.has(environmentId)) silentSince.set(environmentId, now);
};

/** The time a machine went silent, once it has been silent `after` or longer; else null. */
const lostSince = (
  silentSince: ReadonlyMap<EnvironmentId, number>,
  environmentId: EnvironmentId,
  now: number,
  after: Duration.Input,
): number | null => {
  const since = silentSince.get(environmentId);
  if (since === undefined) return null;
  return now - since >= Duration.toMillis(Duration.fromInputUnsafe(after)) ? since : null;
};

const quoted = (task: OrchestrationV2Subagent) => {
  const label = reportLabel(task.title?.trim() || task.prompt);
  return label === undefined ? "" : ` "${label}"`;
};

const iso = (at: number) => DateTime.formatIso(DateTime.makeUnsafe(at));

/**
 * What a task's thread there showed: its branch (`null`: none), and the key of the repository its
 * project there pushes to (`null`: not known).
 */
export interface ThreadThere {
  readonly branch: string | null;
  readonly repository: string | null;
}

/**
 * The thread there when last read. Read each tick its machine answers, kept in memory only, so
 * after a restart it is known again once that machine answers.
 */
interface SeenBranch extends ThreadThere {
  readonly at: number;
}

/** Where a branch stands on the parent checkout's primary remote, read when the notice is sent. */
export type OnRemote =
  | { readonly kind: "at"; readonly remote: string; readonly commitSha: string }
  | { readonly kind: "absent"; readonly remote: string }
  | { readonly kind: "unread"; readonly why: string };

/**
 * What the watcher reads about a task besides whether its machine answers. Neither fails:
 * `threadThere` gives `undefined` when the thread there could not be read.
 */
export interface TaskWhere {
  readonly threadThere: (
    parent: {
      readonly threadId: ThreadId;
      readonly instanceId: OrchestrationV2Subagent["providerInstanceId"];
    },
    remote: NonNullable<OrchestrationV2Subagent["remoteChild"]>,
  ) => Effect.Effect<ThreadThere | undefined>;
  /** `unread` unless the parent's checkout has the repository the task ran in. */
  readonly onRemote: (
    parentThreadId: ThreadId,
    branch: string,
    repositoryThere: string | null,
  ) => Effect.Effect<OnRemote>;
}

/** A thread read or `git ls-remote` that takes longer says nothing: the next tick reads again. */
const READ_TIMEOUT = Duration.seconds(20);

/** Nobody is there to answer a credential prompt: `git ls-remote` fails instead of asking. */
const NO_PROMPT_ENV: NodeJS.ProcessEnv = {
  GCM_INTERACTIVE: "never",
  GIT_ASKPASS: "",
  GIT_TERMINAL_PROMPT: "0",
  SSH_ASKPASS: "",
  SSH_ASKPASS_REQUIRE: "never",
};

/**
 * Reads the task's thread there as its parent, the way upstream's follower of linked tasks does
 * (peer/RemoteDelegation.ts `followScope`), and looks a branch up on the primary remote of the
 * parent's checkout (its worktree, else its project's folder) with `git ls-remote`, which changes
 * nothing in that checkout. A task sent to a project with another repository is not looked up.
 */
export const makeWhere = Effect.fn("RemoteTaskMachineLost.makeWhere")(function* () {
  const forwarding = yield* PeerForwarding.PeerForwarding;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const hereId = yield* ServerEnvironment.ServerEnvironment.pipe(
    Effect.flatMap((environment) => environment.getEnvironmentId),
  );
  const git = yield* Effect.serviceOption(GitVcsDriver.GitVcsDriver);
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const identities = yield* Effect.serviceOption(
    RepositoryIdentityResolver.RepositoryIdentityResolver,
  );

  /** Keys already read, so each project there is read until its repository is known, then no more. */
  const repositories = new Map<string, string>();
  const repositoryThere = Effect.fn("RemoteTaskMachineLost.repositoryThere")(
    function* (
      scope: McpInvocationContext.McpThreadInvocationScope,
      environmentId: EnvironmentId,
      projectId: ProjectId,
    ) {
      const id = `${environmentId}:${projectId}`;
      const known = repositories.get(id);
      if (known !== undefined) return known;
      // Reads blank until that machine has resolved it, which this read starts: the next tick has it.
      const { repositoryIdentity } = yield* forwarding.call(
        scope,
        ProjectToolkit.tools.t3_project_read,
        environmentId,
        { projectId },
      );
      if (repositoryIdentity == null) return null;
      const key = repositoryGroupingKeyOf(repositoryIdentity);
      repositories.set(id, key);
      return key;
    },
    Effect.timeout(READ_TIMEOUT),
    Effect.catchCause(() => Effect.succeed(null)),
  );

  const threadThere: TaskWhere["threadThere"] = (parent, remote) => {
    const scope: McpInvocationContext.McpThreadInvocationScope = {
      environmentId: hereId,
      requestNamespace: `remote-task:${parent.threadId}`,
      thread: {
        threadId: parent.threadId,
        providerSessionId: `remote-task:${remote.threadId}`,
        providerInstanceId: parent.instanceId,
      },
      client: undefined,
      capabilities: new Set(["orchestration"]),
      issuedAt: 0,
    };
    return forwarding
      .readThread(scope, remote.environmentId, {
        threadId: remote.threadId,
        limit: 1,
        runLimit: 1,
        maxCharsPerItem: 1,
      })
      .pipe(
        Effect.timeout(READ_TIMEOUT),
        Effect.flatMap(({ thread }) =>
          repositoryThere(scope, remote.environmentId, thread.projectId).pipe(
            Effect.map((repository): ThreadThere => ({ branch: thread.branch, repository })),
          ),
        ),
        Effect.orElseSucceed(() => undefined),
        Effect.catchCause(() => Effect.undefined),
      );
  };

  const onRemote: TaskWhere["onRemote"] = Effect.fn("RemoteTaskMachineLost.onRemote")(
    function* (parentThreadId: ThreadId, branch: string, repositoryOfTask: string | null) {
      if (Option.isNone(git) || Option.isNone(projects) || Option.isNone(identities)) {
        return { kind: "unread", why: "this server cannot read Git checkouts" } as const;
      }
      if (repositoryOfTask === null) {
        return {
          kind: "unread",
          why: "not checked: the repository it ran in is not known",
        } as const;
      }
      const shell = yield* threads
        .getThreadShell(parentThreadId)
        .pipe(Effect.orElseSucceed(() => null));
      const cwd =
        shell === null
          ? undefined
          : (shell.worktreePath ??
            (yield* projects.value.getById(shell.projectId).pipe(
              Effect.map((project) => Option.getOrUndefined(project)?.workspaceRoot),
              Effect.orElseSucceed(() => undefined),
            )));
      if (cwd === undefined) {
        return { kind: "unread", why: "the parent's checkout was not found" } as const;
      }
      const identity = yield* identities.value.resolve(cwd);
      if (identity === null) {
        return {
          kind: "unread",
          why: "not checked: the repository of the parent's checkout is not known",
        } as const;
      }
      if (repositoryGroupingKeyOf(identity) !== repositoryOfTask) {
        return {
          kind: "unread",
          why: "not checked: it ran in another repository than the parent's",
        } as const;
      }
      const remote = yield* git.value
        .resolvePrimaryRemoteName(cwd)
        .pipe(Effect.orElseSucceed(() => null));
      if (remote === null) {
        return { kind: "unread", why: "the parent's checkout has no remote" } as const;
      }
      return yield* git.value
        .execute({
          operation: "RemoteTaskMachineLost.onRemote",
          cwd,
          args: ["ls-remote", "--", remote, `refs/heads/${branch}`],
          env: NO_PROMPT_ENV,
          timeoutMs: Duration.toMillis(READ_TIMEOUT),
        })
        .pipe(
          Effect.map((result): OnRemote => {
            const commitSha = remoteTipOf(result.stdout, branch);
            return commitSha === null
              ? { kind: "absent", remote }
              : { kind: "at", remote, commitSha };
          }),
          Effect.orElseSucceed((): OnRemote => ({
            kind: "unread",
            why: `${remote} could not be read now`,
          })),
        );
    },
    Effect.catchCause(() => Effect.succeed<OnRemote>({ kind: "unread", why: "the check broke" })),
  );

  return { threadThere, onRemote } satisfies TaskWhere;
});

/** A watcher that reads nothing more: every notice says the branch is not known. */
const NOWHERE: TaskWhere = {
  threadThere: () => Effect.undefined,
  onRemote: () => Effect.succeed({ kind: "unread", why: "not read" }),
};

/**
 * A name a branch can have, so it goes to `git ls-remote` as a pattern that matches only itself:
 * no blank, control character or glob, not an option. Anything else is shown, never looked up.
 */
const lookupBranchName = (branch: string): boolean =>
  branch.length > 0 &&
  branch.length <= 255 &&
  !branch.startsWith("-") &&
  !branch.includes("..") &&
  !/[\u0000- \u007f~^:?*[\\]/.test(branch);

/** The commit `git ls-remote -- <remote> refs/heads/<branch>` printed for exactly that branch. */
export const remoteTipOf = (stdout: string, branch: string): string | null => {
  for (const line of stdout.split("\n")) {
    const [sha, ref] = line.replace(/\r$/, "").split("\t");
    if (ref === `refs/heads/${branch}` && sha !== undefined && /^[0-9a-f]{40,64}$/.test(sha)) {
      return sha;
    }
  }
  return null;
};

/** A branch name as the notice shows it: the name comes from another machine, at any length. */
const SHOWN_BRANCH_MAX = 120;
const shownBranch = (branch: string): string =>
  branch.length <= SHOWN_BRANCH_MAX
    ? branch
    : `${branch.slice(0, SHOWN_BRANCH_MAX).toWellFormed()}…`;

/** The branch part of a lost notice: what the task's thread there was last seen on, and if pushed. */
const branchText = (seen: SeenBranch | undefined, onRemote: OnRemote | undefined): string => {
  if (seen === undefined) {
    return " Its branch there is not known: its thread there was not read while the machine still answered (since this server started).";
  }
  if (seen.branch === null)
    return ` Its thread there showed no branch when last read (${iso(seen.at)}).`;
  const name = shownBranch(seen.branch);
  const last = `Its thread there was last seen on branch ${name} (read ${iso(seen.at)})`;
  if (onRemote === undefined || onRemote.kind === "unread") {
    return ` ${last}; whether it was pushed is not known (${onRemote?.why ?? "the name is not one to look up"}).`;
  }
  return onRemote.kind === "at"
    ? ` ${last}, and ${onRemote.remote} has ${name} at ${onRemote.commitSha.slice(0, 12)}: what it pushed is there.`
    : ` ${last}, and ${onRemote.remote} has no branch ${name} now: it was never pushed under that name, or it was merged and deleted. Check the pull requests before you redo it.`;
};

const lostText = (
  task: OrchestrationV2Subagent,
  since: number,
  now: number,
  where: string,
): string => {
  const remote = task.remoteChild!;
  const minutes = Math.floor((now - since) / 60_000);
  return `Delegated task ${task.id}${quoted(task)} runs on ${remote.label}, which has not answered for ${minutes} minutes (since ${iso(since)}). Its thread there is ${remote.threadId} (environmentId ${remote.environmentId}).${where} It may still be running, or it may have pushed, merged or deployed before ${remote.label} went away, so do not run it again by itself: decide what to do, and check the repository's remote for anything it pushed before you redo it. While ${remote.label} is away its task stays open here: if it comes back, its result still arrives and you are told it answers again. task_cancel ends the task here now and stops it there once ${remote.label} answers.`;
};

const backText = (task: OrchestrationV2Subagent): string => {
  const remote = task.remoteChild!;
  return `${remote.label} answers again. Delegated task ${task.id}${quoted(task)} on it (thread ${remote.threadId}) is followed there again: its result arrives here as usual, or task_cancel stops it.`;
};

export interface MachineLostOptions {
  readonly interval: Duration.Input;
  readonly lostAfter: Duration.Input;
}

/**
 * One notice of an episode. `rejected`: the engine refused its command (the parent was archived
 * in between, say); that id is refused again for good, so it is final for that episode, never
 * retried.
 */
type Told = "unsent" | "sent" | "rejected";

/**
 * What is known to be sent for one task's current episode: read from the receipts the first time
 * it is seen. An episode is over once its back notice is sent or rejected, or once the machine
 * answers after its lost notice was rejected: the next one starts unsent.
 */
interface Sent {
  episode: number;
  lost: Told;
  back: Told;
}

const commandsOf = (id: string, episode: number) => ({
  lost: CommandId.make(`${LOST_COMMAND}${id}:${episode}`),
  back: CommandId.make(`${BACK_COMMAND}${id}:${episode}`),
});

/** The watcher: `tick` probes every machine that runs an open task once; `run` repeats it. */
export const make = Effect.fn("RemoteTaskMachineLost.make")(function* (
  probe: ProbeMachine,
  options: MachineLostOptions = { interval: POLL_INTERVAL, lostAfter: LOST_AFTER },
  where: TaskWhere = NOWHERE,
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const silentSince = new Map<EnvironmentId, number>();
  const sentByTask = new Map<string, Sent>();
  const seenBranch = new Map<string, SeenBranch>();
  /** Warned once until it works again, so a broken parent is not logged every tick. */
  const warned = new Set<string>();

  const toldOf = (commandId: CommandId) =>
    receipts
      .getByCommandId(commandId)
      .pipe(
        Effect.map((receipt): Told =>
          Option.isNone(receipt)
            ? "unsent"
            : receipt.value.status === "rejected"
              ? "rejected"
              : "sent",
        ),
      );

  /** Notices refused by the gate, whose places in its line are kept: place key -> task id. */
  let waiting = new Map<string, string>();

  /**
   * The first episode not told whole (lost and back): what the receipts say, else memory. One
   * whose lost notice was rejected stays current: the receipts cannot say whether its outage
   * ended, so a restart sends nothing for it (it may miss telling the next outage, never doubles).
   */
  const sentOf = Effect.fn("RemoteTaskMachineLost.sentOf")(function* (id: string) {
    const known = sentByTask.get(id);
    if (known !== undefined) return known;
    let episode = 1;
    while (true) {
      const commands = commandsOf(id, episode);
      const lost = yield* toldOf(commands.lost);
      const back = lost === "sent" ? yield* toldOf(commands.back) : "unsent";
      if (back === "unsent") {
        const sent: Sent = { episode, lost, back };
        sentByTask.set(id, sent);
        return sent;
      }
      episode += 1;
    }
  });

  /**
   * One notice into the parent, queued after its active run; `unsent`: no slot now, next tick. A
   * refused notice is put in `asked`: its place is kept while it stays owed. Its receipt is read
   * before the gate is asked: one already there is final (sent, or rejected for good), so no slot
   * is taken for a send that cannot happen. A dispatch the engine rejects ends its slot unspent.
   */
  const send = Effect.fn("RemoteTaskMachineLost.send")(function* (
    task: OrchestrationV2Subagent,
    instanceId: OrchestrationV2Subagent["providerInstanceId"],
    asked: Map<string, string>,
    notice: {
      readonly commandId: CommandId;
      readonly messageId: MessageId;
      /** Made only for a notice still to send, before a slot is asked for. */
      readonly text: Effect.Effect<string>;
      readonly summary: string;
    },
  ) {
    const known = yield* toldOf(notice.commandId);
    if (known !== "unsent") return known;
    const text = yield* notice.text;
    const key = `${PLACE}${notice.commandId}`;
    const slot = yield* admitSend(gate, {
      callerThreadId: task.threadId,
      threadId: task.threadId,
      instanceId,
      keepsHeld: true,
      // Asked again each tick (1 min) while refused: it keeps its place in line, but holds a free
      // slot only `SlotGate.LINE_HOLD` (15 s) without asking, as a pull request watch does.
      place: { key, staleAfter: NOTICE_PLACE_STALE },
      // Ended below: queued into the parent, or nothing at all when the dispatch failed.
      endsItself: true,
    });
    if (slot.type === "refuse") {
      asked.set(key, `${task.threadId}:${task.id}`);
      return "unsent" as const;
    }
    const dispatched = yield* (
      threads
        .dispatch({
          type: "message.dispatch",
          commandId: notice.commandId,
          threadId: task.threadId,
          messageId: notice.messageId,
          text,
          notification: {
            source: { kind: "delegated_task", taskIds: [task.id] },
            outcome: "updated",
            summary: notice.summary,
          },
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          createdBy: "agent",
          creationSource: "server",
        })
        // Stopped mid-dispatch (the server stops): it may have queued, so it counts as sent.
        .pipe(
          Effect.onInterrupt(() => slot.end(task.threadId)),
          Effect.exit,
        )
    );
    if (Exit.isSuccess(dispatched)) {
      yield* slot.end(task.threadId);
      return "sent" as const;
    }
    // Rejected (now, or before by another process): final for this episode, not retried, and
    // its slot is free at once. Any other failure may have queued it: it counts as before.
    if ((yield* toldOf(notice.commandId)) === "rejected") {
      yield* slot.unused();
      return "rejected" as const;
    }
    yield* slot.end(task.threadId);
    return yield* Effect.failCause(dispatched.cause);
  });

  /** The open task, or null when it ended, was disposed, or its parent is gone. */
  const openTask = Effect.fn("RemoteTaskMachineLost.openTask")(function* (
    parentThreadId: ThreadId,
    taskId: NodeId,
  ) {
    const parent = yield* threads.getThreadRecords(parentThreadId, ["subagents"]);
    if (parent.thread.archivedAt !== null || parent.thread.deletedAt !== null) return null;
    const task = parent.subagents.find(
      (candidate) => candidate.id === taskId && candidate.origin === "app_owned",
    );
    if (
      task === undefined ||
      task.remoteChild === undefined ||
      task.result !== null ||
      SETTLED_TASK.has(task.status) ||
      task.completionDelivery?.state === "disposed"
    ) {
      return null;
    }
    return { task, instanceId: parent.thread.modelSelection.instanceId };
  });

  const checkTask = Effect.fn("RemoteTaskMachineLost.checkTask")(function* (
    task: OrchestrationV2Subagent,
    instanceId: OrchestrationV2Subagent["providerInstanceId"],
    probed: Probe,
    now: number,
    asked: Map<string, string>,
  ) {
    const remote = task.remoteChild!;
    const id = `${task.threadId}:${task.id}`;
    if (probed === "answers") {
      const there = yield* where.threadThere({ threadId: task.threadId, instanceId }, remote);
      if (there !== undefined) seenBranch.set(id, { ...there, at: now });
    }
    const since = lostSince(silentSince, remote.environmentId, now, options.lostAfter);
    if (since === null && probed !== "answers") return true;
    const sent = yield* sentOf(id);
    const commands = commandsOf(id, sent.episode);
    if (since !== null && sent.lost === "unsent") {
      sent.lost = yield* send(task, instanceId, asked, {
        commandId: commands.lost,
        messageId: MessageId.make(`${LOST_MESSAGE}${id}:${sent.episode}`),
        text: Effect.gen(function* () {
          const seen = seenBranch.get(id);
          const branch = seen?.branch ?? null;
          const onRemote =
            seen !== undefined && branch !== null && lookupBranchName(branch)
              ? yield* where.onRemote(task.threadId, branch, seen.repository)
              : undefined;
          return lostText(task, since, now, branchText(seen, onRemote));
        }),
        summary: `Delegated task${quoted(task)}: ${remote.label} does not answer`,
      });
    }
    if (probed === "answers" && sent.lost === "sent" && sent.back === "unsent") {
      sent.back = yield* send(task, instanceId, asked, {
        commandId: commands.back,
        messageId: MessageId.make(`${BACK_MESSAGE}${id}:${sent.episode}`),
        text: Effect.succeed(backText(task)),
        summary: `Delegated task${quoted(task)}: ${remote.label} answers again`,
      });
    }
    // Told whole (or as much as the engine takes): a later outage is the next episode.
    if (probed === "answers" && (sent.lost === "rejected" || sent.back !== "unsent")) {
      sentByTask.set(id, { episode: sent.episode + 1, lost: "unsent", back: "unsent" });
    }
    return true;
  });

  const quietly = <A, E, R>(
    key: string,
    message: string,
    effect: Effect.Effect<A, E, R>,
  ): Effect.Effect<A | undefined, never, R> =>
    effect.pipe(
      Effect.tap(() => Effect.sync(() => warned.delete(key))),
      // `undefined`: it failed (logged once until it works again).
      Effect.catchCause((cause) =>
        warned.has(key)
          ? Effect.undefined
          : Effect.sync(() => warned.add(key)).pipe(
              Effect.andThen(Effect.logWarning(message, { key, cause })),
              Effect.as(undefined),
            ),
      ),
    );

  const tick = quietly(
    "open-tasks",
    "remote task machines: the open tasks could not be read",
    Effect.gen(function* () {
      const listed = yield* projections.getOpenRemoteDelegatedTasks;
      const open: Array<{
        readonly task: OrchestrationV2Subagent;
        readonly instanceId: OrchestrationV2Subagent["providerInstanceId"];
      }> = [];
      /** Tasks this tick could not judge: their notices keep their places. */
      const unsure = new Set<string>();
      for (const { parentThreadId, taskId } of listed) {
        const found = yield* quietly(
          `read:${parentThreadId}:${taskId}`,
          "remote task machines: a parent could not be read",
          openTask(parentThreadId, taskId),
        );
        if (found === undefined) unsure.add(`${parentThreadId}:${taskId}`);
        if (found !== undefined && found !== null) open.push(found);
      }
      const now = yield* Clock.currentTimeMillis;
      // One probe per machine and tick, however many tasks it runs.
      const machines = [...new Set(open.map(({ task }) => task.remoteChild!.environmentId))];
      const probes = new Map<EnvironmentId, Probe>();
      yield* Effect.forEach(
        machines,
        (environmentId) =>
          probe(environmentId).pipe(
            Effect.tap((probed) => Effect.sync(() => probes.set(environmentId, probed))),
          ),
        { concurrency: "unbounded", discard: true },
      );
      for (const environmentId of silentSince.keys()) {
        // No open task runs there any more: its outage is no one's concern.
        if (!probes.has(environmentId)) silentSince.delete(environmentId);
      }
      for (const [environmentId, probed] of probes)
        observe(silentSince, environmentId, probed, now);
      const live = new Set<string>();
      const asked = new Map<string, string>();
      for (const { task, instanceId } of open) {
        const id = `${task.threadId}:${task.id}`;
        live.add(id);
        const checked = yield* quietly(
          `notice:${id}`,
          "remote task machines: a notice could not be sent",
          checkTask(task, instanceId, probes.get(task.remoteChild!.environmentId)!, now, asked),
        );
        if (checked === undefined) unsure.add(id);
      }
      for (const id of sentByTask.keys()) if (!live.has(id)) sentByTask.delete(id);
      // Kept over a failed read of the parent: during an outage the branch cannot be read again.
      for (const id of seenBranch.keys()) {
        if (!live.has(id) && !unsure.has(id)) seenBranch.delete(id);
      }
      // A notice no longer owed (its task ended, its machine answered first or cannot be judged)
      // leaves the line now, not after `NOTICE_PLACE_STALE`; a sent one left it when allowed.
      const gone: Array<string> = [];
      for (const [key, id] of waiting) {
        if (asked.has(key)) continue;
        if (unsure.has(id)) asked.set(key, id);
        else gone.push(key);
      }
      waiting = asked;
      if (gone.length > 0) yield* leaveLine(gate, gone);
    }),
  );

  const run = () =>
    Effect.forever(tick.pipe(Effect.andThen(Effect.sleep(options.interval))), {
      disableYield: false,
    } as never);

  return { tick, run };
});

/**
 * In the routes beside upstream's follower of linked tasks (fork/forkLayers.ts), which has the
 * links. A held server (`serve --hold-work`) does not watch, as it does not follow; its hold lasts
 * until the process exits (`WorkAdmission.release` keeps it), so there is no release to wait for.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const watcher = yield* make(
      makeProbe(yield* PeerLinks.PeerLinks),
      { interval: POLL_INTERVAL, lostAfter: LOST_AFTER },
      yield* makeWhere(),
    );
    yield* forkParked(watcher.run());
  }),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      // The server's one gate: layers memoize by reference.
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      ProjectionStore.layer,
    ),
  ),
);
