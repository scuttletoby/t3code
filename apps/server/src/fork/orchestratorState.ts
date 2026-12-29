/**
 * Fork (issue 851): a thread's live state as T3 itself knows it, read now: its open child tasks,
 * open waits, scheduled tasks and watched pull requests. Part 1 of the handoff message and the
 * `state_now` tool say it in the same lines. Every list has a line, never left out: its entries,
 * none, off or unread.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type {
  OrchestrationV2ThreadProjection,
  OrchestrationV2ThreadShell,
} from "@t3tools/contracts/orchestrationV2";
import type { ScheduledTask } from "@t3tools/contracts/scheduledTask";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type { ScheduledTaskService } from "../scheduledTasks/ScheduledTaskService.ts";
import type { Waits } from "../waits/WaitWorker.ts";

/** How long the waits or the scheduled tasks may take to read before they say unread. */
export const STATE_LISTS_READ_LIMIT = Duration.seconds(2);

const OPEN_CHILD = new Set(["idle", "pending", "running", "waiting"]);

/** A list that could not be read: the reader checks it before it sets a wake. */
export type StateUnread = "unread";

/** The thread's open waits (`wait_for`); "off" where the server has waits switched off. */
export type StateWaits =
  | ReadonlyArray<{
      readonly waitId: string;
      readonly kind: string;
      readonly target: string;
      readonly state: string;
    }>
  | "off"
  | StateUnread;

/** The scheduled tasks whose runs come into this thread. */
export type StateScheduledTasks =
  | ReadonlyArray<Pick<ScheduledTask, "id" | "title" | "schedule" | "nextRunAt">>
  | StateUnread;

/**
 * A one-time task whose run came and was read: no run of it comes any more, though it stays enabled.
 * One that failed, never ran or still waits in the queue is not over, and stays listed.
 */
const isSpent = (task: ScheduledTask) =>
  task.schedule.type === "once" &&
  task.nextRunAt === null &&
  task.lastRunStatus === "succeeded" &&
  task.lastRunQueued !== true &&
  task.lastRunInProgress !== true;

/** The enabled scheduled tasks bound to `threadId` whose runs still continue it, from all tasks. */
export const threadScheduledTasks = (
  tasks: ReadonlyArray<ScheduledTask>,
  threadId: string,
): ReadonlyArray<ScheduledTask> =>
  tasks.filter(
    (task) =>
      task.enabled &&
      task.threadId === threadId &&
      task.threadMode !== "new_thread" &&
      !isSpent(task),
  );

/**
 * The thread's open waits and scheduled tasks. Unread where the service is absent, its store cannot
 * be read, or it is slower than the limit. The reads may stop even where their caller may not.
 */
export const readStateLists = Effect.fn("orchestratorState.readLists")(function* (input: {
  readonly waits: Option.Option<Waits["Service"]>;
  readonly scheduled: Option.Option<ScheduledTaskService["Service"]>;
  readonly threadId: ThreadId;
  readonly projectId: ProjectId;
}) {
  const unread = () => Effect.succeed("unread" as const);
  const boundedRead = <A, E>(read: Effect.Effect<A, E>) =>
    read.pipe(
      Effect.interruptible,
      Effect.timeoutOrElse({ duration: STATE_LISTS_READ_LIMIT, orElse: unread }),
      Effect.orElseSucceed(() => "unread" as const),
    );
  const readWaits: Effect.Effect<StateWaits> = Option.isNone(input.waits)
    ? unread()
    : boundedRead(
        input.waits.value
          .list({ threadId: input.threadId, projectId: input.projectId, scope: "thread" })
          .pipe(
            Effect.map((result) =>
              !result.enabled
                ? ("off" as const)
                : result.storeError === undefined
                  ? result.waits
                  : ("unread" as const),
            ),
          ),
      );
  const readScheduled: Effect.Effect<StateScheduledTasks> = Option.isNone(input.scheduled)
    ? unread()
    : boundedRead(
        input.scheduled.value
          .list()
          .pipe(Effect.map((result) => threadScheduledTasks(result.tasks, input.threadId))),
      );
  return yield* Effect.all(
    { waits: readWaits, scheduledTasks: readScheduled },
    { concurrency: "unbounded" },
  );
});

/** When it runs next; a one-time task's own time is said once. */
const nextRun = (task: Pick<ScheduledTask, "schedule" | "nextRunAt">) =>
  task.schedule.type === "once" && task.nextRunAt === task.schedule.runAt
    ? ""
    : `, next run ${task.nextRunAt ?? "none set"}`;

const whenRuns = (schedule: ScheduledTask["schedule"]) => {
  switch (schedule.type) {
    case "interval":
      return `every ${Math.max(1, Math.round(schedule.everyMs / 60_000))} min`;
    case "fixed_time":
      return `at ${schedule.timeOfDay}`;
    case "once":
      return `once at ${schedule.runAt}`;
    case "webhook":
      return "on its webhook";
  }
};

type PullRequests = OrchestrationV2ThreadShell["pullRequests"];

/** The pull request as its host last showed it: its state, checks and review. */
const prState = ({ snapshot }: NonNullable<PullRequests>[number]) =>
  snapshot == null
    ? ""
    : ` (${[
        snapshot.isDraft && snapshot.state === "open" ? "open, draft" : snapshot.state,
        ...(snapshot.checksState == null ? [] : [`checks ${snapshot.checksState}`]),
        ...(snapshot.reviewDecision == null ? [] : [`review ${snapshot.reviewDecision}`]),
        `read ${snapshot.syncedAt}`,
      ].join(", ")})`;

/** Bound whole entries, including multi-line titles. state_now still returns the full lists. */
export function stateList<T>(
  entries: ReadonlyArray<T>,
  render: (entry: T) => string,
  tool: string,
  budget = Infinity,
): string[] {
  const lines: string[] = [];
  for (const entry of entries) {
    const line = render(entry);
    budget -= line.length + 1;
    if (budget < 0) {
      lines.push(`+${entries.length - lines.length} more: ${tool}`);
      break;
    }
    lines.push(line);
  }
  return lines;
}

/** One line per list: open child tasks, open waits, scheduled tasks, watched PRs. */
export function stateLines(input: {
  readonly subagents: OrchestrationV2ThreadProjection["subagents"];
  readonly pullRequests: PullRequests;
  readonly waits: StateWaits;
  readonly scheduledTasks: StateScheduledTasks;
  readonly listBudget?: number;
}): ReadonlyArray<string> {
  const { waits, scheduledTasks: scheduled } = input;
  const children = input.subagents.filter(
    (child) => child.origin === "app_owned" && OPEN_CHILD.has(child.status),
  );
  const prs = (input.pullRequests ?? []).filter((pr) => pr.watch !== undefined);
  return [
    children.length === 0
      ? "Open child tasks: none."
      : [
          "Open child tasks (their results arrive here as messages):",
          ...stateList(
            children,
            (child) =>
              `- ${child.title ?? child.prompt.slice(0, 80)} (task ${child.id}, thread ${child.childThreadId ?? "none"}, ${child.status === "waiting" ? "waits for an approval or an answer" : child.status})`,
            "task_list",
            input.listBudget,
          ),
        ].join("\n"),
    waits === "unread"
      ? "Open waits: unread; check wait_list before setting one."
      : waits === "off"
        ? "Open waits: off on this server (wait_for is not available)."
        : waits.length === 0
          ? "Open waits: none."
          : [
              "Open waits (their wakes arrive here):",
              ...stateList(
                waits,
                (wait) => `- ${wait.waitId}: ${wait.kind} ${wait.target} (${wait.state})`,
                "wait_list",
                input.listBudget,
              ),
            ].join("\n"),
    scheduled === "unread"
      ? "Scheduled tasks: unread; check list_scheduled_tasks before setting one."
      : scheduled.length === 0
        ? "Scheduled tasks for this thread: none."
        : [
            "Scheduled tasks for this thread (their runs arrive here):",
            ...stateList(
              scheduled,
              (task) => `- ${task.id} ${task.title}: ${whenRuns(task.schedule)}${nextRun(task)}`,
              "list_scheduled_tasks",
              input.listBudget,
            ),
          ].join("\n"),
    prs.length === 0
      ? "Watched PRs: none."
      : [
          "Watched PRs (their wakes arrive here):",
          ...stateList(
            prs,
            (pr) =>
              `- #${pr.number} ${pr.url}${prState(pr)}: checks ${pr.watch?.failedChecks.length ? `failed (${pr.watch.failedChecks.join(", ")})` : pr.watch?.passed ? "passed" : "pending"}`,
            "list_thread_pull_requests",
            input.listBudget,
          ),
        ].join("\n"),
  ];
}

/** The pull requests linked to the thread that it does not watch: no wake comes for them. */
export function unwatchedPullRequestsLine(pullRequests: PullRequests, listBudget?: number): string {
  const unwatched = (pullRequests ?? []).filter(
    (pr) => pr.watch === undefined && pr.source !== "stack-dismissed",
  );
  const listed =
    listBudget === undefined ? unwatched : unwatched.filter((pr) => pr.snapshot?.state === "open");
  const finished = unwatched.filter(
    (pr) => pr.snapshot?.state === "merged" || pr.snapshot?.state === "closed",
  ).length;
  const unknown = unwatched.length - listed.length - finished;
  return [
    ...(listed.length === 0
      ? ["Linked PRs not watched: none."]
      : [
          "Linked PRs not watched (no wake comes here for them):",
          ...stateList(
            listed,
            (pr) => `- #${pr.number} ${pr.url}${prState(pr)}`,
            "list_thread_pull_requests",
            listBudget,
          ),
        ]),
    ...(listBudget !== undefined && finished > 0
      ? [`${finished} merged/closed PRs not listed: list_thread_pull_requests`]
      : []),
    ...(unknown > 0 ? [`${unknown} PRs with unknown state: list_thread_pull_requests`] : []),
  ].join("\n");
}
