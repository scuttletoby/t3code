/**
 * Fork supervisor judge: one snapshot of records in, thread states and typed events out. Pure (no I/O, no clock).
 * Episodes come only from records, so the same snapshot always gives the same dedupe keys.
 */

import { isPullRequestHeldOnPurpose, type EffectivePullRequestHold } from "@t3tools/contracts";

import { detectLoop, type PushedHead } from "../budgets/loopDetector.ts";

/** The PR comment line by which a parent lets a looping task go on past a head. */
export const LOOP_GO_ON = "loop: go on after";

export interface ThreadRecord {
  readonly id: string;
  /** The thread's role, e.g. `writer`, `lens`, `orchestrator`; picks its silence threshold. */
  readonly kind: string;
  readonly status: "open" | "archived" | "stopped";
  /** A provider session is open for the thread. */
  readonly session: boolean;
  /** Opaque marker of the last change of `status` or `session`; the episode of what they cause. */
  readonly since: string;
  /** The machine the thread runs on; absent: this machine, which never loses its own link. */
  readonly machine?: string;
  /** The linked environment the thread is in, also while its link is unread; absent: this one. */
  readonly environment?: string;
}

/** One turn run of a thread. A thread's runs are in start order; its newest is the last. */
export interface RunRecord {
  readonly id: string;
  readonly thread: string;
  readonly status: "running" | "completed" | "failed" | "cancelled" | "interrupted";
  /** The run stored a final message: its report, deliverable again. */
  readonly finalMessage: boolean;
  /** The delegated task the run served, also one that is not in the snapshot; null or absent: none known. */
  readonly task?: string | null;
}

/**
 * A delegated task: the parent expects the child thread's report. A thread's tasks are in creation
 * order; a reused child serves its newest task only, so only that task's parent can be alarmed.
 */
export interface TaskRecord {
  readonly id: string;
  readonly parent: string;
  readonly child: string;
  /**
   * The task's creation point among its child's runs: the first run that served it. The task's runs
   * are that one up to the next run of another task on the same child, so an older task's run is never
   * the newest task's report. `null`: no run has served it yet. Absent: not known; the child's newest
   * run is the task's, unless it served another task or its receipt went to one.
   */
  readonly firstRun?: string | null;
}

export type TargetKind = "task" | "thread" | "wait" | "pr" | "shell" | "prompt" | "slot" | "usage";

export interface WaitTarget {
  readonly kind: TargetKind;
  readonly id: string;
}

/** An open wait; a delivered or cancelled wait is not in the snapshot. */
export interface WaitRecord {
  readonly id: string;
  readonly waiter: string;
  readonly target: WaitTarget;
}

/** An open PR watch: a wait on a PR by another record. */
export interface PrWatchRecord {
  readonly id: string;
  readonly watcher: string;
  readonly pr: string;
}

export interface CheckRun {
  readonly name: string;
  readonly head: string;
  /** Start order among runs of the same check; a re-run has a higher one. */
  readonly order: number;
  readonly status: "pending" | "success" | "failure" | "cancelled";
}

export interface PullRequestRecord {
  readonly id: string;
  /** The thread that pushed it, if known; named in that thread's evidence. */
  readonly owner?: string;
  readonly state: "open" | "closed" | "merged";
  readonly head: string;
  /**
   * Why the forge blocks the PR from merging: `checks` when its check rollup counts a run of the
   * head as failed, `other` for any other reason (a missing review or comment); `no`: not blocked.
   */
  readonly blocked: "no" | "checks" | "other";
  readonly checks: ReadonlyArray<CheckRun>;
  /** The forge says the head conflicts with its base; CI that runs on the merge never starts. */
  readonly conflicting?: boolean;
  /**
   * No check on the head is running or will start by itself. `missing`: the forge always reports
   * checks, yet showed none for the source's grace time. `quiet`: nothing is wrong (its checks await
   * a person's approval, or the repository may have no CI), so no event.
   */
  readonly noChecks?: "missing" | "quiet";
  /** Its judged heads from the head ledger (budgets/headLedger.ts), oldest first. */
  readonly pushes?: ReadonlyArray<PushedHead>;
  /** The parent let its task go on past this head (a `loop: go on after <head>` comment). */
  readonly continuedAfter?: string;
  /**
   * The PR's labels as last read from the forge; absent when labels were not read (or could not be
   * read), in which case the hold rule never hides a failure.
   */
  readonly labels?: ReadonlyArray<string>;
  /** The project's pull request hold rule; absent when the project configures none. */
  readonly hold?: EffectivePullRequestHold;
}

/** A target the judge cannot read itself (a shell, an owner prompt, a slot, a usage reset). */
export interface OtherTarget {
  readonly kind: "shell" | "prompt" | "slot" | "usage";
  readonly id: string;
  readonly state: "open" | "done" | "failed";
}

/** A task's run whose report does not match the records (fork issue 810), in plain words. */
export interface ReportCheckRecord {
  readonly task: string;
  readonly run: string;
  readonly mismatches: ReadonlyArray<string>;
}

/** The parent holds the result of this run of this task. */
export interface ReceiptRecord {
  readonly task: string;
  readonly run: string;
}

export interface LinkRecord {
  readonly machine: string;
  readonly state: "reachable" | "unreachable" | "expired";
  /** Opaque marker of the last state change: one outage is one episode. */
  readonly since: string;
  /** The machine's name as the person linked it; absent: not known. */
  readonly label?: string;
}

/** One supervisor tick's reading of a run's session; counters only grow. */
export interface ProgressSample {
  readonly run: string;
  readonly tick: number;
  /** The machine was awake for this tick; a tick it slept through neither counts nor breaks. */
  readonly awake: boolean;
  readonly providerEvents: number;
  readonly cpuMs: number;
  readonly outputBytes: number;
  /** The checkout's head commit. */
  readonly head?: string;
}

export interface SupervisorSnapshot {
  readonly threads: ReadonlyArray<ThreadRecord>;
  readonly runs: ReadonlyArray<RunRecord>;
  readonly tasks: ReadonlyArray<TaskRecord>;
  readonly waits: ReadonlyArray<WaitRecord>;
  readonly prWatches: ReadonlyArray<PrWatchRecord>;
  readonly pullRequests: ReadonlyArray<PullRequestRecord>;
  readonly targets: ReadonlyArray<OtherTarget>;
  readonly receipts: ReadonlyArray<ReceiptRecord>;
  readonly links: ReadonlyArray<LinkRecord>;
  readonly samples: ReadonlyArray<ProgressSample>;
  /**
   * Flat awake ticks after which a running thread of a kind is silent, from that kind's measured
   * history. A kind with no whole number of at least 1 here is never silent.
   */
  readonly silenceTicks: Readonly<Record<string, number>>;
  /** The waits or the PR watches could not be read: any thread may hold one not listed here. */
  readonly waitsUnread?: boolean;
  /** Threads that exist but could not be read: a missing record of one proves nothing. */
  readonly unreadThreads?: ReadonlySet<string>;
  /** Reports checked against the records, with at least one mismatch. */
  readonly reports?: ReadonlyArray<ReportCheckRecord>;
}

export type SubjectState =
  | { readonly kind: "working" }
  | { readonly kind: "waiting-on"; readonly on: ReadonlyArray<WaitTarget> }
  | { readonly kind: "silent"; readonly flatTicks: number }
  | { readonly kind: "dead"; readonly why: string }
  | {
      readonly kind: "ended";
      readonly status: Exclude<RunRecord["status"], "running">;
      readonly report: boolean;
    };

export type SupervisorEventKind =
  | "target_failed"
  | "target_gone"
  | "ended_no_report"
  | "report_undelivered"
  | "child_dead"
  | "child_silent"
  | "wait_orphaned"
  | "wait_cycle"
  | "checks_cancelled"
  | "task_looping"
  | "report_mismatch";

export interface SupervisorEvent {
  readonly kind: SupervisorEventKind;
  /** `thread:<id>`, `wait:<id>`, `watch:<id>`, `pr:<id>` or `cycle:<ids>`. */
  readonly subject: string;
  /** The thread to wake; absent: nobody below the next level up (the ladder decides). */
  readonly notify?: string;
  /** What the records show, in plain words. */
  readonly evidence: string;
  /** `<kind>:<subject>:<episode>`; one delivery per key. */
  readonly key: string;
  /** A report event's delegated task. */
  readonly task?: string;
  /**
   * The step only a person can take, in plain words without ids; absent: agents can handle it, so
   * it never becomes a card for a person.
   */
  readonly person?: string;
}

export interface SupervisorJudgment {
  /** By thread id, for every thread with at least one run. */
  readonly states: ReadonlyMap<string, SubjectState>;
  /** Sorted by key. */
  readonly events: ReadonlyArray<SupervisorEvent>;
}

type Verdict = {
  readonly kind: "target_failed" | "target_gone";
  readonly episode: string;
  readonly why: string;
};

interface Edge {
  readonly subject: string;
  readonly id: string;
  readonly waiter: string;
  readonly target: WaitTarget;
}

function byId<T extends { readonly id: string }>(records: ReadonlyArray<T>): Map<string, T> {
  return new Map(records.map((record) => [record.id, record]));
}

/**
 * The newest run of each check on the PR's head; older runs of the same head apart. A cancelled
 * run is no result (superseded or stopped), so it is left out: never red, never the newest.
 */
function headChecks(pr: PullRequestRecord) {
  const newest = new Map<string, CheckRun>();
  const older: CheckRun[] = [];
  for (const run of pr.checks.filter(
    (entry) => entry.head === pr.head && entry.status !== "cancelled",
  )) {
    const seen = newest.get(run.name);
    if (seen === undefined || run.order > seen.order) {
      if (seen !== undefined) older.push(seen);
      newest.set(run.name, run);
    } else older.push(run);
  }
  return { newest: [...newest.values()], older };
}

const red = (run: CheckRun) => run.status === "failure";

const prHeldOnPurpose = (pr: PullRequestRecord, failing: ReadonlyArray<string>): boolean =>
  pr.state === "open" &&
  isPullRequestHeldOnPurpose({
    hold: pr.hold,
    prLabels: pr.labels,
    failedChecks: failing,
  });

/**
 * CI will move the PR on its own: some newest check on the head is still running, or no check has
 * started on a freshly pushed head yet (the writer pushed and waits on CI). A head that conflicts,
 * or showed no check for the source's grace time, gets none: it is not pending.
 */
const checksPending = (pr: PullRequestRecord | undefined) =>
  pr !== undefined &&
  (headChecks(pr).newest.some((run) => run.status === "pending") ||
    (pr.state === "open" &&
      pr.conflicting !== true &&
      pr.noChecks === undefined &&
      !pr.checks.some((run) => run.head === pr.head)));

/**
 * The forge blocks the open PR on checks, yet nothing is pending or red: the newest run of some
 * check on the head was cancelled. Not a failure, but CI will not move and no watch wakes.
 */
function cancelBlocked(pr: PullRequestRecord) {
  if (pr.state !== "open" || pr.blocked !== "checks" || checksPending(pr)) return undefined;
  if (
    prHeldOnPurpose(
      pr,
      headChecks(pr)
        .newest.filter(red)
        .map((run) => run.name),
    )
  ) {
    return undefined;
  }
  if (judgePullRequest(pr.id, pr) !== undefined) return undefined;
  const newest = new Map<string, CheckRun>();
  for (const run of pr.checks.filter((entry) => entry.head === pr.head)) {
    const seen = newest.get(run.name);
    if (seen === undefined || run.order > seen.order) newest.set(run.name, run);
  }
  const cancelled = [...newest.values()]
    .filter((run) => run.status === "cancelled")
    .map((run) => `${run.name}#${run.order}`)
    .toSorted();
  if (cancelled.length === 0) return undefined;
  return {
    episode: `${pr.id}@${pr.head}:cancelled:${cancelled.join(",")}`,
    why: `PR ${pr.id} is blocked on checks at head ${pr.head}, newest run cancelled: ${cancelled.join(", ")}`,
  };
}

function judgePullRequest(id: string, pr: PullRequestRecord | undefined): Verdict | undefined {
  if (pr === undefined)
    return { kind: "target_gone", episode: `${id}@missing`, why: `PR ${id} has no record` };
  const { newest, older } = headChecks(pr);
  const failing = newest
    .filter(red)
    .map((run) => run.name)
    .toSorted();
  const runs = (list: ReadonlyArray<CheckRun>) =>
    list
      .filter(red)
      .map((run) => `${run.name}#${run.order}`)
      .toSorted()
      .join(",");
  if (pr.state === "closed") {
    return { kind: "target_gone", episode: `${id}@${pr.head}:closed`, why: `PR ${id} is closed` };
  }
  if (pr.state === "merged") {
    return failing.length > 0
      ? {
          kind: "target_failed",
          episode: `${id}@${pr.head}:merged-red:${runs(newest)}`,
          why: `PR ${id} merged with ${failing.join(", ")} red on ${pr.head}`,
        }
      : { kind: "target_gone", episode: `${id}@${pr.head}:merged`, why: `PR ${id} is merged` };
  }
  if (newest.some((run) => run.status === "pending")) return undefined;
  if (failing.length > 0 && !prHeldOnPurpose(pr, failing)) {
    return {
      kind: "target_failed",
      episode: `${id}@${pr.head}:red:${runs(newest)}`,
      why: `${failing.join(", ")} ${failing.length === 1 ? "is" : "are"} red on PR ${id} head ${pr.head}`,
    };
  }
  // GitHub runs no pull_request CI on a head that conflicts with its base: nothing will move.
  if (pr.conflicting === true) {
    return {
      kind: "target_failed",
      episode: `${id}@${pr.head}:conflicting`,
      why: `PR ${id} head ${pr.head} conflicts with its base, so its CI does not run`,
    };
  }
  if (pr.noChecks === "missing" && !pr.checks.some((run) => run.head === pr.head)) {
    return {
      kind: "target_failed",
      episode: `${id}@${pr.head}:no-checks`,
      why: `no check started on PR ${id} head ${pr.head}`,
    };
  }
  // The newest run of every check passed, yet the forge's check rollup still blocks the PR on an
  // older failed run of the same head; nothing will move on its own. Blocked for a review: no.
  const stale = [...new Set(older.filter(red).map((run) => run.name))].toSorted();
  if (pr.blocked === "checks" && stale.length > 0 && !prHeldOnPurpose(pr, stale)) {
    return {
      kind: "target_failed",
      episode: `${id}@${pr.head}:stale-failed-run:${runs(older)}`,
      why: `PR ${id} is blocked by an older failed run of ${stale.join(", ")} on head ${pr.head}; the newest passed`,
    };
  }
  return undefined;
}

function runVerdict(label: string, id: string, run: RunRecord | undefined): Verdict | undefined {
  if (run === undefined || run.status === "running") return undefined;
  return run.status === "completed"
    ? { kind: "target_gone", episode: `${id}@${run.id}`, why: `${label} ended (run ${run.id})` }
    : {
        kind: "target_failed",
        episode: `${id}@${run.id}`,
        why: `${label} ${run.status} (run ${run.id})`,
      };
}

/** A lost machine is the one thing here only a person can mend: no agent can switch it on or link it. */
function machineStep(link: LinkRecord | undefined): string {
  const name = link?.label?.trim() ? `The machine "${link.label.trim()}"` : "A linked machine";
  if (link?.state === "expired") {
    return `${name} runs a task, but its link has expired. Link it again in T3 Code's settings.`;
  }
  if (link?.state === "unreachable") {
    return `${name} runs a task, but cannot be reached. Check that it is switched on and online.`;
  }
  return `${name} runs a task, but is no longer linked. Link it again in T3 Code's settings.`;
}

function plural(count: number, one: string, many: string) {
  return count === 1 ? one : many;
}

export function judgeSupervision(snapshot: SupervisorSnapshot): SupervisorJudgment {
  const threads = byId(snapshot.threads);
  const tasks = byId(snapshot.tasks);
  const pullRequests = byId(snapshot.pullRequests);
  const others = new Map(snapshot.targets.map((target) => [`${target.kind}:${target.id}`, target]));
  const links = new Map(snapshot.links.map((link) => [link.machine, link]));
  const receipts = new Set(snapshot.receipts.map((receipt) => `${receipt.task}\n${receipt.run}`));
  const openWaits = new Set(snapshot.waits.map((wait) => wait.id));
  const unreadThread = (id: string | undefined) =>
    id !== undefined && snapshot.unreadThreads?.has(id) === true;

  const lastRun = new Map<string, RunRecord>();
  for (const run of snapshot.runs) lastRun.set(run.thread, run);

  const edges: Edge[] = [
    ...snapshot.waits.map((wait) => ({
      subject: `wait:${wait.id}`,
      id: wait.id,
      waiter: wait.waiter,
      target: wait.target,
    })),
    ...snapshot.prWatches.map((watch) => ({
      subject: `watch:${watch.id}`,
      id: watch.id,
      waiter: watch.watcher,
      target: { kind: "pr" as const, id: watch.pr },
    })),
  ];
  const edgesOf = new Map<string, Edge[]>();
  for (const edge of edges) edgesOf.set(edge.waiter, [...(edgesOf.get(edge.waiter) ?? []), edge]);
  /** Each child thread's newest task; an older task on a reused thread is superseded. */
  const taskOf = new Map<string, TaskRecord>();
  for (const task of snapshot.tasks) taskOf.set(task.child, task);

  /** The thread a task or thread target stands for; other kinds stand for none. */
  const targetThread = (target: WaitTarget) =>
    target.kind === "thread"
      ? target.id
      : target.kind === "task"
        ? tasks.get(target.id)?.child
        : undefined;

  /**
   * The thread holds an open wait that wakes it by itself: the target is still in flight or
   * already settled for it. A watch on a PR whose newest checks all settled green wakes nobody.
   * A PR blocked on a cancelled check holds it too: checks_cancelled tells its writer's parent.
   */
  const holdsWait = (id: string) => {
    const record = threads.get(id);
    if (record === undefined || record.status !== "open" || !record.session) return false;
    if (snapshot.waitsUnread === true) return true;
    return (edgesOf.get(id) ?? []).some((edge) => {
      if (edge.target.kind !== "pr") return true;
      const pr = pullRequests.get(edge.target.id);
      return (
        judgePullRequest(edge.target.id, pr) !== undefined ||
        checksPending(pr) ||
        (pr !== undefined &&
          (cancelBlocked(pr) !== undefined ||
            prHeldOnPurpose(
              pr,
              headChecks(pr)
                .newest.filter(red)
                .map((run) => run.name),
            )))
      );
    });
  };

  const runsOf = new Map<string, RunRecord[]>();
  for (const run of snapshot.runs) runsOf.set(run.thread, [...(runsOf.get(run.thread) ?? []), run]);
  const tasksOn = new Map<string, TaskRecord[]>();
  for (const task of snapshot.tasks)
    tasksOn.set(task.child, [...(tasksOn.get(task.child) ?? []), task]);

  /**
   * The task's newest run. With a creation point: the last run from its first run up to the next
   * run of another task on the child. Without: the child's newest run, unless it served another
   * task or its receipt went to one (then this task has none known).
   */
  const runFor = (task: TaskRecord): RunRecord | undefined => {
    if (task.firstRun === null) return undefined;
    if (task.firstRun === undefined) {
      const run = lastRun.get(task.child);
      if (run?.task != null && run.task !== task.id) return undefined;
      return snapshot.receipts.some((entry) => entry.run === run?.id && entry.task !== task.id)
        ? undefined
        : run;
    }
    const runs = runsOf.get(task.child) ?? [];
    const window = taskWindow(
      task.firstRun,
      (tasksOn.get(task.child) ?? []).map((other) => other.firstRun),
      runs,
    );
    const last = window.at(-1);
    return last === undefined ? undefined : runs[last];
  };

  /**
   * The child's run whose result the task's parent should take now. A child that ended its turn
   * on an open wait (push, wait on CI, end the turn) still works: its wait is its own, not a result.
   */
  const reportDue = (task: TaskRecord) => {
    // An older task on a reused child reports only from its own runs, known by its creation point.
    if (taskOf.get(task.child) !== task && typeof task.firstRun !== "string") return undefined;
    const run = runFor(task);
    if (run === undefined || run.status === "running") return undefined;
    if (receipts.has(`${task.id}\n${run.id}`)) return undefined;
    if (run.status === "completed" && holdsWait(task.child)) return undefined;
    return run;
  };

  /** The waiter's own task on this child has a report due: that event alone tells it. */
  const reported = (edge: Edge, child: string) => {
    const task = edge.target.kind === "task" ? tasks.get(edge.target.id) : taskOf.get(child);
    return (
      task !== undefined &&
      task.child === child &&
      task.parent === edge.waiter &&
      reportDue(task) !== undefined
    );
  };

  /** The heads of the PRs a thread watches: a report alarm's key says which head it is about. */
  const watchedHeads = (id: string) =>
    (edgesOf.get(id) ?? [])
      .filter((edge) => edge.target.kind === "pr")
      .map((edge) => `${edge.target.id}@${pullRequests.get(edge.target.id)?.head ?? "missing"}`)
      .toSorted()
      .map((head) => `:${head}`)
      .join("");

  const events: SupervisorEvent[] = [];
  const emit = (
    kind: SupervisorEventKind,
    subject: string,
    episode: string,
    evidence: string,
    notify?: string,
    task?: string,
    person?: string,
  ) => {
    const key = `${kind}:${subject}:${episode}`;
    // A thread elsewhere cannot be read by its id alone.
    const environment = subject.startsWith("thread:")
      ? threads.get(subject.slice("thread:".length))?.environment
      : undefined;
    events.push({
      kind,
      subject,
      ...(notify === undefined ? {} : { notify }),
      evidence:
        environment === undefined
          ? evidence
          : `${evidence} The thread is in a linked environment: give its tools environmentId ${environment}.`,
      key,
      ...(task === undefined ? {} : { task }),
      ...(person === undefined ? {} : { person }),
    });
  };

  // Targets: a waiter still waits on something that has ended, failed or is gone.
  const settled = new Set<Edge>();
  for (const edge of edges) {
    const { kind, id } = edge.target;
    let verdict: Verdict | undefined;
    if (kind === "pr") verdict = judgePullRequest(id, pullRequests.get(id));
    else if (kind === "task" || kind === "thread") {
      const child = targetThread(edge.target);
      const record = child === undefined ? undefined : threads.get(child);
      const task = kind === "task" ? tasks.get(id) : undefined;
      const run = record === undefined ? undefined : task ? runFor(task) : lastRun.get(record.id);
      if (record === undefined && unreadThread(child)) verdict = undefined;
      else if (record === undefined) {
        verdict = {
          kind: "target_gone",
          episode: `${id}@missing`,
          why: `${kind} ${id} has no thread`,
        };
      } else if (reported(edge, record.id)) {
        settled.add(edge);
      } else if (
        task !== undefined &&
        task.firstRun === undefined &&
        taskOf.get(task.child) !== task
      ) {
        // A newer task took the child and no creation point says which runs were this task's:
        // told once per task, not again on each new run of the reused child.
        verdict = {
          kind: "target_gone",
          episode: `${id}@superseded`,
          why: `${kind} ${id} was superseded by task ${taskOf.get(task.child)!.id} on thread ${record.id}`,
        };
      } else if (record.status === "archived") {
        verdict = {
          kind: "target_gone",
          episode: `${id}@${record.since}`,
          why: `thread ${record.id} is archived`,
        };
      } else if (!(run?.status === "completed" && holdsWait(record.id))) {
        verdict = runVerdict(`${kind} ${id}`, id, run);
      }
    } else if (kind === "wait") {
      verdict = openWaits.has(id)
        ? undefined
        : { kind: "target_gone", episode: `${id}@closed`, why: `wait ${id} is no longer open` };
    } else {
      const other = others.get(`${kind}:${id}`);
      if (other === undefined || other.state !== "open") {
        verdict = {
          kind: other?.state === "failed" ? "target_failed" : "target_gone",
          episode: `${id}@${other?.state ?? "missing"}`,
          why: `${kind} ${id} ${other === undefined ? "has no record" : other.state === "failed" ? "failed" : "is done"}`,
        };
      }
    }
    if (verdict !== undefined) {
      settled.add(edge);
      emit(
        verdict.kind,
        edge.subject,
        verdict.episode,
        `${edge.waiter} still waits: ${verdict.why}.`,
        edge.waiter,
      );
    }

    const waiter = threads.get(edge.waiter);
    if (
      waiter === undefined
        ? !unreadThread(edge.waiter)
        : waiter.status !== "open" || !waiter.session
    ) {
      const why =
        waiter === undefined
          ? "has no record"
          : waiter.status !== "open"
            ? `is ${waiter.status}`
            : "has no provider session";
      emit(
        "wait_orphaned",
        edge.subject,
        `${edge.waiter}@${waiter?.since ?? "missing"}`,
        `Nobody can receive ${edge.subject}: thread ${edge.waiter} ${why}.`,
      );
    }
  }

  // A PR the forge blocks on a cancelled check: its writer's (owner's) parent is told, once per
  // cancelled run.
  for (const pr of snapshot.pullRequests) {
    const stuck = cancelBlocked(pr);
    if (stuck === undefined) continue;
    const task = pr.owner === undefined ? undefined : taskOf.get(pr.owner);
    emit("checks_cancelled", `pr:${pr.id}`, stuck.episode, `${stuck.why}.`, task?.parent);
  }

  // An open PR of a delegated child that goes round in circles: the task's parent is told once per
  // PR and stop head, so it stops sending fix rounds like the last ones.
  for (const pr of snapshot.pullRequests) {
    const owner = pr.owner === undefined ? undefined : threads.get(pr.owner);
    if (pr.state !== "open" || owner === undefined || owner.status === "archived") continue;
    const task = taskOf.get(owner.id);
    if (task === undefined) continue;
    const loop = detectLoop({
      task: pr.id,
      heads: pr.pushes ?? [],
      ...(pr.continuedAfter === undefined ? {} : { continuedAfter: pr.continuedAfter }),
    });
    if (loop.kind !== "stop") continue;
    emit(
      "task_looping",
      `pr:${pr.id}`,
      loop.head,
      `PR ${pr.id} of ${owner.id} is going round in circles: ${loop.why} Fix the cause by hand or change the approach; to let it go on, comment "${LOOP_GO_ON} ${loop.head}" on the PR.`,
      task.parent,
    );
  }

  // A report that does not match the records: the task's parent is told once per run. Only the
  // task's newest run is its report; also after the parent took it.
  for (const report of snapshot.reports ?? []) {
    const task = tasks.get(report.task);
    if (task === undefined || report.mismatches.length === 0) continue;
    if (taskOf.get(task.child) !== task && typeof task.firstRun !== "string") continue;
    const run = runFor(task);
    if (run === undefined || run.id !== report.run || run.status === "running") continue;
    emit(
      "report_mismatch",
      `thread:${task.child}`,
      run.id,
      `The report of run ${run.id} (task ${task.id}) does not match the records: ${report.mismatches.join("; ")}.`,
      task.parent,
      task.id,
    );
  }

  // Cycles: strongly connected waiters over unsettled task and thread targets (Tarjan). A running
  // waiter is not stuck (its turn ends and wakes the other side), so only ended members can cycle.
  const live = (edge: Edge) =>
    settled.has(edge) || lastRun.get(edge.waiter)?.status === "running"
      ? undefined
      : targetThread(edge.target);
  const index = new Map<string, number>();
  const low = new Map<string, number>();
  const stack: string[] = [];
  const onStack = new Set<string>();
  let counter = 0;
  const visit = (node: string) => {
    index.set(node, counter);
    low.set(node, counter);
    counter += 1;
    stack.push(node);
    onStack.add(node);
    for (const edge of edgesOf.get(node) ?? []) {
      const next = live(edge);
      if (next === undefined) continue;
      if (!index.has(next)) {
        visit(next);
        low.set(node, Math.min(low.get(node)!, low.get(next)!));
      } else if (onStack.has(next)) low.set(node, Math.min(low.get(node)!, index.get(next)!));
    }
    if (low.get(node) !== index.get(node)) return;
    const members: string[] = [];
    let member: string;
    do {
      member = stack.pop()!;
      onStack.delete(member);
      members.push(member);
    } while (member !== node);
    const inCycle = new Set(members);
    const cycleWaits = members
      .flatMap((waiter) => edgesOf.get(waiter) ?? [])
      .filter((edge) => {
        const next = live(edge);
        return next !== undefined && inCycle.has(next);
      })
      .map((edge) => edge.id)
      .toSorted();
    if (cycleWaits.length === 0) return;
    const names = members.toSorted();
    emit(
      "wait_cycle",
      `cycle:${names.join(",")}`,
      cycleWaits.join(","),
      `${names.join(", ")} wait on each other (${cycleWaits.join(", ")}); none can end.`,
    );
  };
  for (const node of [...edgesOf.keys()].toSorted()) if (!index.has(node)) visit(node);

  // States, and the events a thread's own state proves.
  const states = new Map<string, SubjectState>();
  const samplesOf = new Map<string, ProgressSample[]>();
  for (const entry of snapshot.samples)
    samplesOf.set(entry.run, [...(samplesOf.get(entry.run) ?? []), entry]);

  for (const record of [...threads.values()].toSorted((a, b) =>
    a.id < b.id ? -1 : a.id > b.id ? 1 : 0,
  )) {
    const run = lastRun.get(record.id);
    if (run === undefined) continue;
    const subject = `thread:${record.id}`;
    const link = record.machine === undefined ? undefined : links.get(record.machine);
    const waitsOn = (edgesOf.get(record.id) ?? []).map((edge) => edge.target);
    /** The newest task's parent is told, the task in its key; a thread with no task: the ladder. */
    const tell = (
      kind: SupervisorEventKind,
      episode: string,
      evidence: string,
      person?: string,
    ) => {
      const task = taskOf.get(record.id);
      if (task === undefined) emit(kind, subject, episode, evidence, undefined, undefined, person);
      else emit(kind, subject, `${task.id}/${episode}`, evidence, task.parent, undefined, person);
    };

    if (run.status === "running" && record.machine !== undefined && link?.state !== "reachable") {
      const why = `machine ${record.machine} is ${link?.state ?? "not linked"}`;
      states.set(record.id, { kind: "dead", why });
      tell(
        "child_dead",
        `${record.machine}@${link?.since ?? "missing"}`,
        `Run ${run.id} is open but ${why}.`,
        machineStep(link),
      );
      continue;
    }
    if (run.status === "running" && !record.session) {
      states.set(record.id, { kind: "dead", why: "no provider session" });
      tell(
        "child_dead",
        `${run.id}@${record.since}`,
        `Run ${run.id} is open but has no provider session.`,
      );
      continue;
    }
    // Steps 4-5: debounce report_undelivered for a just-finished child; hold target_failed while the PR's writer works.
    for (const task of tasksOn.get(record.id) ?? []) {
      const due = reportDue(task);
      if (due === undefined) continue;
      // The PR heads say which push a report alarm is about; an older task's run has its own key.
      const episode = `${task.id}@${due.id}${due === run ? watchedHeads(record.id) : ""}`;
      const prs = snapshot.pullRequests
        .filter((pr) => pr.owner === record.id)
        .map((pr) => `PR ${pr.id} is ${pr.state} at ${pr.head}`);
      const tail = prs.length > 0 ? ` ${prs.join("; ")}.` : "";
      if (due.finalMessage) {
        emit(
          "report_undelivered",
          subject,
          episode,
          `Run ${due.id} ${due.status} with a stored final message; ${task.parent} holds no receipt of it.${tail}`,
          task.parent,
          task.id,
        );
      } else {
        // Also when a green PR waits only on a review or the merge queue: the missing report is the fact.
        emit(
          "ended_no_report",
          subject,
          episode,
          `Run ${due.id} ended without a report (${due.status}, no final message); ${task.parent} holds no receipt of it.${tail}`,
          task.parent,
          task.id,
        );
      }
    }
    if (waitsOn.length > 0) {
      states.set(record.id, { kind: "waiting-on", on: waitsOn });
      continue;
    }
    if (run.status === "running") {
      const threshold = snapshot.silenceTicks[record.kind];
      const silent =
        snapshot.waitsUnread !== true &&
        threshold !== undefined &&
        Number.isInteger(threshold) &&
        threshold >= 1
          ? flatSince(samplesOf.get(run.id) ?? [])
          : undefined;
      if (silent !== undefined && silent.flat >= threshold!) {
        states.set(record.id, { kind: "silent", flatTicks: silent.flat });
        tell(
          "child_silent",
          `${run.id}@${silent.lastChange}`,
          `Run ${run.id}: no provider event, CPU time, output or commit for ${silent.flat} awake ${plural(silent.flat, "tick", "ticks")} since tick ${silent.lastChange}, and no wait.`,
        );
      } else states.set(record.id, { kind: "working" });
      continue;
    }

    states.set(record.id, { kind: "ended", status: run.status, report: run.finalMessage });
  }

  return {
    states,
    events: events.toSorted((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0)),
  };
}

/**
 * The indexes in `runs` (one child's, in start order) of a task's runs: from its first run up to the
 * next first run of another task on that child (`others`: every task's first run there), or the next
 * run tagged with another task, which need not be one that was read.
 */
export function taskWindow(
  firstRun: string,
  others: ReadonlyArray<string | null | undefined>,
  runs: ReadonlyArray<{ readonly id: string; readonly task?: string | null }>,
): ReadonlyArray<number> {
  const start = runs.findIndex((run) => run.id === firstRun);
  if (start < 0) return [];
  let end = runs.length;
  for (const other of others) {
    if (typeof other !== "string" || other === firstRun) continue;
    const at = runs.findIndex((run) => run.id === other);
    if (at > start && at < end) end = at;
  }
  const own = runs[start]!.task ?? null;
  if (own !== null) {
    const at = runs.findIndex(
      (run, index) => index > start && run.task != null && run.task !== own,
    );
    if (at > start && at < end) end = at;
  }
  return Array.from({ length: end - start }, (_, index) => start + index);
}

/** Trailing awake ticks with no change in any counter, and the tick of the last change. */
function flatSince(samples: ReadonlyArray<ProgressSample>) {
  let previous: ProgressSample | undefined;
  let flat = 0;
  let lastChange = 0;
  for (const entry of samples
    .filter((sample) => sample.awake)
    .toSorted((a, b) => a.tick - b.tick)) {
    const same =
      previous !== undefined &&
      entry.providerEvents === previous.providerEvents &&
      entry.cpuMs === previous.cpuMs &&
      entry.outputBytes === previous.outputBytes &&
      entry.head === previous.head;
    if (same) flat += 1;
    else {
      flat = 0;
      lastChange = entry.tick;
    }
    previous = entry;
  }
  return previous === undefined ? undefined : { flat, lastChange };
}
