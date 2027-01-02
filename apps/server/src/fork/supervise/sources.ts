/**
 * Fork (supervisor step 4, fork issue 1627): the judge's snapshot from the records the server
 * already keeps. Pure: Supervisor.ts reads the records (threads and runs, delegated tasks and their
 * delivery state, the wait store, the PR watches, the links) and this maps them, so a test can give
 * it plain data. Nothing here is registered by an agent; everything is read again each tick.
 */
import type { EffectivePullRequestHold } from "@t3tools/contracts";

import { parseTaskLabels } from "../runRecords/runRecord.ts";
import type { PushedHead } from "../budgets/loopDetector.ts";
import { checkReport, mismatchText, type ReportRecords } from "./reportCheck.ts";
import {
  LOOP_GO_ON,
  taskWindow,
  type LinkRecord,
  type OtherTarget,
  type ProgressSample,
  type PullRequestRecord,
  type ReceiptRecord,
  type ReportCheckRecord,
  type RunRecord,
  type SupervisorSnapshot,
  type TaskRecord,
  type ThreadRecord,
  type WaitRecord,
} from "./judge.ts";

/** A thread shell, as far as the judge needs it. */
export interface SourceThread {
  readonly id: string;
  readonly projectId: string;
  readonly archived: boolean;
  /** Its newest run was stopped (the shell's `interrupted`): the wait service holds its messages. */
  readonly stopped: boolean;
}

/** A run of a thread here, in start order per thread. */
export interface SourceRun {
  readonly id: string;
  readonly thread: string;
  /** Upstream's run status, `preparing` to `rolled_back`. */
  readonly status: string;
  /** The delegated task this run served (upstream's `delegatedTaskId`). */
  readonly task: string | null;
  /** The run stored a non-empty assistant message; only read for runs a report can be due on. */
  readonly finalMessage: boolean;
  /**
   * The run started work; false: it ended still queued (cancelled before it started), so it did
   * nothing and owes nothing. Absent: started.
   */
  readonly started?: boolean;
  /** When it ended (ms); null or absent: not ended, or not known. */
  readonly endedAt?: number | null;
}

/**
 * A parent read its child: `t3_thread_read` of the child thread, or `task_status` of the task,
 * finished at `at` (ms). A read after the child's run ended is a receipt of that run.
 */
export interface SourceRead {
  readonly reader: string;
  readonly thread?: string;
  readonly task?: string;
  readonly at: number;
}

/** Whether `read` is the parent's read of this task's child. */
export const isReadOf = (
  read: SourceRead,
  task: Pick<SourceTask, "id" | "parent" | "child"> & {
    readonly remote?: { readonly threadId: string } | undefined;
  },
) =>
  read.reader === task.parent &&
  (read.task === task.id ||
    (read.thread !== undefined && read.thread === (task.child ?? task.remote?.threadId)));

/** A pull request as the forge shows it now, read just before an alarm about it. */
export interface CurrentPullRequest {
  readonly state: "open" | "closed" | "merged";
  readonly headSha: string | null;
  readonly conflicting: boolean;
  /** The PR's labels as the forge reported them; absent when labels were not read. */
  readonly labels?: ReadonlyArray<string>;
  readonly failedChecks: ReadonlyArray<string>;
  readonly passedChecks: ReadonlyArray<string>;
  readonly pendingChecks: ReadonlyArray<string>;
  readonly awaitingApproval: ReadonlyArray<string>;
}

/** A delegated task (upstream's subagent row, `isDelegatedTask`). */
export interface SourceTask {
  readonly id: string;
  readonly parent: string;
  /** The child thread here; null for a task on a linked machine. */
  readonly child: string | null;
  readonly remote?: {
    readonly environmentId: string;
    readonly threadId: string;
    /** The run there; absent on rows older than its field. */
    readonly runId?: string;
  };
  readonly status: string;
  /** `completionDelivery.state`; null: no delivery state. */
  readonly delivery: string | null;
  /** The task stored a result text (a linked child's report). */
  readonly result: boolean;
  /** When it ended (ms): a linked child's run has no other time here. Absent: not ended, or not known. */
  readonly endedAt?: number;
  readonly prompt: string | null;
}

/** An open wait of the wait store. `pr`: `<repository>#<number>` when the wait names its repository. */
export interface SourceWait {
  readonly id: string;
  readonly threadId: string;
  readonly kind: "pr" | "file" | "unit" | "check" | "slot";
  readonly pr?: string;
}

/** A pull request a thread links, with the watch upstream's PR watch keeps on it. */
export interface SourcePullRequest {
  readonly thread: string;
  readonly host: string;
  /** `<repository>#<number>`. */
  readonly pr: string;
  /** The link's source: `created` or `agent` means the thread pushed it. */
  readonly source: string;
  readonly state: "open" | "closed" | "merged";
  readonly syncedAt: string;
  readonly mergeability?: string;
  /** Absent: the thread does not watch it. */
  readonly watch?: {
    readonly headSha: string | null;
    readonly failedChecks: ReadonlyArray<string>;
    readonly passedChecks: ReadonlyArray<string>;
    readonly passed: boolean;
    readonly conflicting: boolean;
    /** Absent on a watch not read since the field existed. */
    readonly checksPending?: boolean;
    /** Checks of the head that wait for a person to approve their run. */
    readonly awaitingApproval?: ReadonlyArray<string>;
  };
  /** The PR's judged heads in the head ledger, oldest first. */
  readonly pushes?: ReadonlyArray<PushedHead>;
  /** The ledger's go-on head for the PR. */
  readonly continuedAfter?: string;
  /** Labels from the forge read; absent when not read or unreadable. */
  readonly labels?: ReadonlyArray<string>;
}

/**
 * A task's newest ended run with its report (fork issue 810): the run's final message, or a linked
 * child's stored result text, and what the records say about what it names.
 */
export interface SourceReport {
  readonly task: string;
  readonly run: string;
  readonly report: string;
  /** The task's whole prompt. */
  readonly brief: string | null;
  readonly records: ReportRecords;
}

export interface SourceLink {
  readonly machine: string;
  /** The name the person gave the link. */
  readonly label?: string;
  readonly status: "reachable" | "unreachable" | "expired";
  readonly lastReachedAt: string | null;
}

export interface SourceInput {
  readonly threads: ReadonlyArray<SourceThread>;
  readonly runs: ReadonlyArray<SourceRun>;
  readonly tasks: ReadonlyArray<SourceTask>;
  /** Null: the waits could not be read, so no thread is judged as holding none. */
  readonly waits: ReadonlyArray<SourceWait> | null;
  /** Null: the pull requests could not be read; their watches are waits too. */
  readonly pullRequests: ReadonlyArray<SourcePullRequest> | null;
  /** Null: the links could not be read, so no thread is judged by its machine on this tick. */
  readonly links: ReadonlyArray<SourceLink> | null;
  /** Threads here with a live provider session. */
  readonly liveSessions: ReadonlySet<string>;
  readonly samples: ReadonlyArray<ProgressSample>;
  readonly silenceTicks: Readonly<Record<string, number>>;
  /** Threads that exist but could not be read on this tick. */
  readonly unreadThreads?: ReadonlySet<string>;
  readonly reports?: ReadonlyArray<SourceReport>;
  /**
   * Threads here that still wait on background work of their own (a `t3_background_wait` that is
   * awaited, on a live session): a run that ended meanwhile is no final report.
   */
  readonly backgroundWaits?: ReadonlySet<string>;
  /** Parents' reads of their children's results. */
  readonly reads?: ReadonlyArray<SourceRead>;
  /** Per-project pull request hold rules (`projectSettingsOverrides.<id>.pullRequestHold`). */
  readonly pullRequestHolds?: ReadonlyMap<string, EffectivePullRequestHold>;
}

const ACTIVE_RUN = new Set(["preparing", "queued", "starting", "running", "waiting"]);
/** A run in these has its provider session; one still queued or starting has none yet. */
const IN_SESSION_RUN = new Set(["running", "waiting"]);
const SETTLED_DELIVERY = new Set(["acknowledged", "delivered", "disposed"]);
/**
 * GitHub shows a check on every head whose repository runs CI (the pull request reader's
 * `checksAlwaysReport`, which a stored watch does not keep). On any other host no check can mean no CI.
 */
const alwaysReportsChecks = (host: string) => {
  const name = host.toLowerCase();
  return name === "github.com" || name.endsWith(".ghe.com");
};
const NOT_STARTED_TASK = new Set(["idle", "pending"]);

/** A run that ended before it ever started did no work: it is no run of its thread or task. */
const ranAtAll = (run: Pick<SourceRun, "status" | "started">) =>
  run.started !== false || ACTIVE_RUN.has(run.status);

/**
 * Each thread's newest run that ever ran, from runs in order. Supervisor.ts reads the sessions of
 * these runs and the snapshot judges them, so both must pick the same one: a queued message
 * cancelled behind a working run is not the newest (issue 3170).
 */
export const newestRuns = <R extends Pick<SourceRun, "thread" | "status" | "started">>(
  runs: ReadonlyArray<R>,
): ReadonlyMap<string, R> =>
  new Map(runs.filter(ranAtAll).map((run) => [run.thread, run] as const));
const SETTLED_TASK = new Set(["completed", "failed", "cancelled", "interrupted"]);

export const runStatus = (status: string): RunRecord["status"] =>
  ACTIVE_RUN.has(status)
    ? "running"
    : status === "failed" || status === "cancelled" || status === "interrupted"
      ? status
      : "completed";

/** A task's kind for its silence threshold: the role its prompt names, else `task`. */
export const taskKind = (prompt: string | null): string =>
  parseTaskLabels(prompt).role?.trim().toLowerCase() || "task";

/**
 * Each task's creation point: the first run here tagged with it; a task with no tagged run yet is
 * not started (`null`) where its child's runs carry tags, else unknown. A linked child's run is the
 * task's own.
 */
function firstRunOf(
  task: SourceTask,
  runs: ReadonlyArray<Pick<SourceRun, "id" | "task">>,
): string | null | undefined {
  if (task.remote !== undefined && task.child === null) {
    return NOT_STARTED_TASK.has(task.status) ? null : remoteRunId(task);
  }
  const tagged = runs.find((run) => run.task === task.id);
  if (tagged !== undefined) return tagged.id;
  return NOT_STARTED_TASK.has(task.status) && runs.some((run) => run.task !== null)
    ? null
    : undefined;
}

const remoteRunId = (task: SourceTask) => task.remote?.runId ?? `${task.id}#remote`;

/**
 * Supervisor.ts reads a final message only for these runs: the newest run of each task's runs,
 * once it ended (a report can be due on no other).
 */
export function reportRuns(
  tasks: ReadonlyArray<SourceTask>,
  runs: ReadonlyArray<Omit<SourceRun, "finalMessage">>,
): ReadonlyArray<{ readonly thread: string; readonly run: string }> {
  const out: Array<{ thread: string; run: string }> = [];
  for (const [child, own] of groupBy(tasks, (task) => task.child)) {
    if (child === null) continue;
    const childRuns = runs.filter((run) => run.thread === child && ranAtAll(run));
    const firsts = own.map((task) => firstRunOf(task, childRuns));
    const picks = new Set<string>();
    own.forEach((_, index) => {
      const first = firsts[index];
      const window =
        typeof first === "string"
          ? taskWindow(first, firsts, childRuns).map((at) => childRuns[at]!)
          : childRuns;
      const last = window.at(-1);
      if (last !== undefined && runStatus(last.status) !== "running") picks.add(last.id);
    });
    for (const run of picks) out.push({ thread: child, run });
  }
  return out;
}

function groupBy<T, K>(items: ReadonlyArray<T>, key: (item: T) => K): Map<K, T[]> {
  const groups = new Map<K, T[]>();
  for (const item of items) groups.set(key(item), [...(groups.get(key(item)) ?? []), item]);
  return groups;
}

const GO_ON_LINE = new RegExp(`^\\s*${LOOP_GO_ON} ([0-9a-f]{40}|[0-9a-f]{64})\\s*$`, "im");

/**
 * The head named by the newest `loop: go on after <full head>` line of the PR's author. Anyone may
 * comment on a public PR, so nobody else's line counts; the parent posts with the author's account.
 */
export function loopGoOnAfter(activity: {
  readonly author?: { readonly login: string } | null | undefined;
  readonly comments: ReadonlyArray<{
    readonly author: { readonly login: string } | null;
    readonly body: string;
    readonly createdAt: string;
  }>;
}): string | undefined {
  const author = activity.author?.login.toLowerCase();
  if (author === undefined) return undefined;
  const lines = activity.comments
    .filter((comment) => comment.author?.login.toLowerCase() === author)
    .flatMap((comment) => {
      const head = GO_ON_LINE.exec(comment.body)?.[1];
      return head === undefined ? [] : [{ head: head.toLowerCase(), at: comment.createdAt }];
    })
    .toSorted((a, b) => Date.parse(a.at) - Date.parse(b.at));
  return lines.at(-1)?.head;
}

/** A pull request's forge record as the current read shows it; the read checks of its head. */
export function currentPullRequest(detail: {
  readonly state: "open" | "closed" | "merged";
  readonly headSha?: string | undefined;
  readonly mergeability: string;
  readonly labels?: ReadonlyArray<{ readonly name: string }> | undefined;
  readonly checks: ReadonlyArray<{
    readonly name: string;
    readonly status: string;
    readonly placeholder?: boolean | undefined;
  }>;
}): CurrentPullRequest {
  const named = (statuses: ReadonlyArray<string>) =>
    detail.checks
      .filter((check) => check.placeholder !== true && statuses.includes(check.status))
      .map((check) => check.name);
  return {
    state: detail.state,
    headSha: detail.headSha ?? null,
    conflicting: detail.mergeability === "conflicting",
    ...(detail.labels === undefined ? {} : { labels: detail.labels.map((label) => label.name) }),
    failedChecks: named(["failure"]),
    passedChecks: named(["success", "skipped", "neutral"]),
    pendingChecks: named(["pending"]),
    awaitingApproval: named(["action-required"]),
  };
}

/**
 * The linked pull requests with each one in `current` as the forge shows it now: the stored watch
 * can still show a head that a push replaced.
 */
export function withCurrent(
  entries: ReadonlyArray<SourcePullRequest>,
  current: ReadonlyMap<string, CurrentPullRequest>,
): ReadonlyArray<SourcePullRequest> {
  return entries.map((entry) => {
    const now = current.get(entry.pr);
    if (now === undefined) return entry;
    const { mergeability: _stored, ...rest } = entry;
    return {
      ...rest,
      state: now.state,
      ...(now.conflicting ? { mergeability: "conflicting" } : {}),
      ...(now.labels === undefined ? {} : { labels: now.labels }),
      ...(entry.watch === undefined
        ? {}
        : {
            watch: {
              headSha: now.headSha ?? entry.watch.headSha,
              failedChecks: now.failedChecks,
              passedChecks: now.passedChecks,
              passed:
                now.failedChecks.length === 0 &&
                now.pendingChecks.length === 0 &&
                now.passedChecks.length > 0,
              conflicting: now.conflicting,
              // No check yet on the head is not "none will start": the watch's grace time decides that.
              ...(now.pendingChecks.length > 0 ||
              now.failedChecks.length > 0 ||
              now.passedChecks.length > 0 ||
              now.awaitingApproval.length > 0
                ? { checksPending: now.pendingChecks.length > 0 }
                : {}),
              awaitingApproval: now.awaitingApproval,
            },
          }),
    };
  });
}

/** The snapshot, and the project of each thread it names (for the dry run's per-project rows). */
export function buildSnapshot(input: SourceInput): {
  readonly snapshot: SupervisorSnapshot;
  readonly projectOf: ReadonlyMap<string, string>;
} {
  const sourcePullRequests = input.pullRequests ?? [];
  const projectOf = new Map(input.threads.map((thread) => [thread.id, thread.projectId]));
  const sourceRuns = input.runs.filter(ranAtAll);
  const runsOf = groupBy(sourceRuns, (run) => run.thread);
  const newestOf = newestRuns(input.runs);
  const tasksByChild = groupBy(input.tasks, (task) => task.child ?? task.remote?.threadId ?? "");

  const kindOf = new Map<string, string>();
  for (const task of input.tasks) {
    const child = task.child ?? task.remote?.threadId;
    if (child !== undefined) kindOf.set(child, taskKind(task.prompt));
  }

  const threads: ThreadRecord[] = input.threads.map((thread) => {
    const newest = newestOf.get(thread.id);
    const inSession = newest !== undefined && IN_SESSION_RUN.has(newest.status);
    const status = thread.archived ? "archived" : thread.stopped ? "stopped" : "open";
    return {
      id: thread.id,
      kind: kindOf.get(thread.id) ?? "thread",
      status,
      // An idle thread is woken by a new turn, which starts its own session, and a queued run
      // waits for one: only a run that works needs one open now.
      session: !inSession || input.liveSessions.has(thread.id),
      since: `${newest?.id ?? "none"}:${status}`,
    };
  });
  const runs: RunRecord[] = sourceRuns.map((run) => ({
    id: run.id,
    thread: run.thread,
    status: runStatus(run.status),
    finalMessage: run.finalMessage,
    task: run.task,
  }));

  const tasks: TaskRecord[] = [];
  const receipts: ReceiptRecord[] = [];
  for (const [child, own] of tasksByChild) {
    if (child === "") continue;
    const childRuns = runsOf.get(child) ?? [];
    const firsts = own.map((task) => firstRunOf(task, childRuns));
    own.forEach((task, index) => {
      const firstRun = firsts[index];
      tasks.push({
        id: task.id,
        parent: task.parent,
        child,
        ...(firstRun === undefined ? {} : { firstRun }),
      });
      const window =
        typeof firstRun === "string"
          ? taskWindow(firstRun, firsts, childRuns).map((at) => childRuns[at]!)
          : childRuns.slice(-1);
      // The parent read the result (as the supervisor's alarm asks) after the run ended.
      const read = (input.reads ?? []).filter((entry) => isReadOf(entry, task));
      if (task.child !== null) {
        for (const run of window) {
          const ended = run.endedAt;
          if (runStatus(run.status) === "running" || ended == null) continue;
          if (read.some((entry) => entry.at >= ended))
            receipts.push({ task: task.id, run: run.id });
        }
      } else if (SETTLED_TASK.has(task.status) && task.endedAt !== undefined) {
        // A linked child's one run here ended when its task did.
        const ended = task.endedAt;
        if (read.some((entry) => entry.at >= ended))
          receipts.push({ task: task.id, run: remoteRunId(task) });
      }
      if (task.delivery === null || !SETTLED_DELIVERY.has(task.delivery)) return;
      if (task.child === null) {
        receipts.push({ task: task.id, run: remoteRunId(task) });
        return;
      }
      // A settled delivery covers the runs the task had ended with; a later run is a new report.
      if (!SETTLED_TASK.has(task.status)) return;
      for (const run of window) {
        if (runStatus(run.status) !== "running") receipts.push({ task: task.id, run: run.id });
      }
    });
  }

  // A task on a linked machine: its thread there, its one run read from the task's own status.
  const linkOf = new Map((input.links ?? []).map((link) => [link.machine, link]));
  for (const task of input.tasks) {
    if (task.child !== null || task.remote === undefined) continue;
    const parentProject = projectOf.get(task.parent);
    if (parentProject !== undefined && !projectOf.has(task.remote.threadId)) {
      projectOf.set(task.remote.threadId, parentProject);
    }
    if (!threads.some((thread) => thread.id === task.remote!.threadId)) {
      threads.push({
        id: task.remote.threadId,
        kind: taskKind(task.prompt),
        status: "open",
        session: true,
        since: remoteRunId(task),
        // Links unread: no thread is judged dead by its machine on this tick.
        ...(input.links === null ? {} : { machine: task.remote.environmentId }),
        environment: task.remote.environmentId,
      });
    }
    if (NOT_STARTED_TASK.has(task.status)) continue;
    runs.push({
      id: remoteRunId(task),
      thread: task.remote.threadId,
      status: SETTLED_TASK.has(task.status) ? runStatus(task.status) : "running",
      finalMessage: task.result,
    });
  }
  const machines = new Set(threads.flatMap((thread) => (thread.machine ? [thread.machine] : [])));
  const links: LinkRecord[] = [...machines].flatMap((machine) => {
    const link = linkOf.get(machine);
    return link === undefined
      ? []
      : [
          {
            machine,
            state: link.status,
            since: link.lastReachedAt ?? "never",
            ...(link.label === undefined ? {} : { label: link.label }),
          },
        ];
  });

  // PR watches, and one record per PR from the newest read of any thread that links it.
  const prWatches = sourcePullRequests.flatMap((entry) =>
    entry.watch === undefined
      ? []
      : [{ id: `${entry.thread}:${entry.pr}`, watcher: entry.thread, pr: entry.pr }],
  );
  const pullRequests: PullRequestRecord[] = [];
  for (const [pr, entries] of groupBy(sourcePullRequests, (entry) => entry.pr)) {
    const read = entries.toSorted((a, b) => (a.syncedAt < b.syncedAt ? 1 : -1));
    const watched = read.find((entry) => entry.watch !== undefined);
    const newest = read[0]!;
    const watch = watched?.watch;
    const head = watch?.headSha ?? "unknown";
    const named = (names: ReadonlyArray<string>, status: "success" | "failure") =>
      names.map((name) => ({ name, head, order: 1, status }));
    const checks = watch
      ? [
          ...named(watch.failedChecks, "failure"),
          ...named(watch.passedChecks, "success"),
          ...(watch.checksPending === true
            ? [{ name: "(running)", head, order: 1, status: "pending" as const }]
            : []),
          ...(watch.passed && watch.passedChecks.length === 0
            ? [{ name: "(all)", head, order: 1, status: "success" as const }]
            : []),
        ]
      : [];
    const owner = read.find((entry) => entry.source === "created" || entry.source === "agent");
    const ledger = read.find((entry) => entry.pushes !== undefined);
    const labels = read.find((entry) => entry.labels !== undefined)?.labels;
    const holdProject = projectOf.get((watched ?? owner ?? newest).thread);
    const hold = holdProject === undefined ? undefined : input.pullRequestHolds?.get(holdProject);
    pullRequests.push({
      id: pr,
      ...(owner === undefined ? {} : { owner: owner.thread }),
      ...(ledger?.pushes === undefined ? {} : { pushes: ledger.pushes }),
      ...(ledger?.continuedAfter === undefined ? {} : { continuedAfter: ledger.continuedAfter }),
      ...(labels === undefined ? {} : { labels }),
      ...(hold === undefined ? {} : { hold }),
      state: newest.state,
      head,
      // The watch keeps no check rollup or run history, so the stale-run and cancelled-run rules
      // cannot be read from it: a later source with the rollup sets this.
      blocked: "no",
      checks,
      ...((watch?.conflicting === true || newest.mergeability === "conflicting") && {
        conflicting: true,
      }),
      // Upstream's watch stops counting a head as pending once it showed no check for its grace
      // time (PULL_REQUEST_WATCH_NO_CHECKS_MS), and while its checks only await an approval.
      ...(watched !== undefined &&
        watch?.checksPending === false &&
        checks.length === 0 && {
          noChecks:
            (watch.awaitingApproval ?? []).length === 0 && alwaysReportsChecks(watched.host)
              ? ("missing" as const)
              : ("quiet" as const),
        }),
    });
  }

  // Open waits: a PR the watches know is judged; any other target is judged by the wait service
  // itself, so it stays open here until the wait leaves the store.
  const known = new Set(pullRequests.map((pr) => pr.id));
  const targets: OtherTarget[] = [];
  const waits: WaitRecord[] = (input.waits ?? []).map((wait) => {
    if (wait.kind === "pr" && wait.pr !== undefined && known.has(wait.pr)) {
      return { id: wait.id, waiter: wait.threadId, target: { kind: "pr", id: wait.pr } };
    }
    const kind = wait.kind === "slot" ? "slot" : "shell";
    targets.push({ kind, id: wait.id, state: "open" });
    return { id: wait.id, waiter: wait.threadId, target: { kind, id: wait.id } };
  });
  // A thread's own awaited background work is a wait it holds: it wakes the thread when it ends.
  for (const thread of [...(input.backgroundWaits ?? [])].toSorted()) {
    const id = `background:${thread}`;
    targets.push({ kind: "shell", id, state: "open" });
    waits.push({ id, waiter: thread, target: { kind: "shell", id } });
  }

  const reports: ReportCheckRecord[] = (input.reports ?? []).flatMap((entry) => {
    const mismatches = checkReport(entry).map(mismatchText);
    return mismatches.length === 0 ? [] : [{ task: entry.task, run: entry.run, mismatches }];
  });

  return {
    snapshot: {
      threads,
      runs,
      tasks,
      waits,
      prWatches,
      pullRequests,
      targets,
      receipts,
      links,
      samples: input.samples,
      silenceTicks: input.silenceTicks,
      waitsUnread: input.waits === null || input.pullRequests === null,
      ...(input.unreadThreads === undefined ? {} : { unreadThreads: input.unreadThreads }),
      ...(reports.length === 0 ? {} : { reports }),
    },
    projectOf,
  };
}
