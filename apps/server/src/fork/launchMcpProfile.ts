/**
 * Fork: a thread started by a narrower thread (`t3_thread_launch`, `create_threads`, a
 * `schedule_task` whose runs start new threads, a `t3_thread_transfer` fork) is refused unless its
 * profile is within the starter's or the starter is the assistant. The assistant's lineage, and one
 * marked outside input, mark what they start or are refused; `delegate_task` cuts to the parent.
 */
import {
  type EnvironmentId,
  type ProjectId,
  type ScheduledTaskId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { currentAssistantThreadId } from "@t3tools/contracts/settings";
import type * as Tool from "effect/ai/Tool";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import { loadCaller } from "../mcp/threadAccess.ts";
import type { OrchestratorToolkit } from "../mcp/toolkits/orchestrator/tools.ts";
import type { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import type { ThreadToolkit } from "../mcp/toolkits/thread/tools.ts";
import * as ScheduledTasks from "../scheduledTasks/ScheduledTaskService.ts";

import {
  type LineageThread,
  makeThreadMcpProfileReads,
  makeThreadMcpProfileRoleReads,
  makeThreadMcpProfiles,
} from "./claudeMcpProfile.ts";
import { checkHostToolsForwarded } from "../hostTools/hostReadTools.ts";
import * as ModelPolicyCheck from "./modelPolicyCheck.ts";
import * as PendingRequestDecision from "./pendingRequestDecision.ts";
import {
  isEveryMcpTool,
  isWithinMcpProfile,
  mcpProfileWiderParts,
  type McpProfileResolved,
} from "./mcpProfile.ts";
import { boundToWiderRefusal } from "./scheduledTaskMcpProfile.ts";
import { type AssistantThreadMarks, makeAssistantThreadMarks } from "./assistantThreadMarks.ts";
import { makeOutsideInputCarry } from "./outsideInputMarks.ts";
import * as ThreadStarters from "./threadStarters.ts";

type Refusal = { readonly reason: string };

/** The launcher's profile cannot be worked out: a refusal, never `all` on a guess. */
const launcherUnknown = (refusal: Refusal) =>
  new OrchestratorMcpFailure({
    code: "invalid_request",
    message: `This thread's MCP profile cannot be worked out, so it cannot start another thread. ${refusal.reason}`,
  });

const named = (resolved: McpProfileResolved) => `"${resolved.name}"`;

/**
 * Stands in for a new thread a check is not told the id of: it has no pick of its own, so its
 * project's or the server's profile applies. Nothing is marked for it.
 */
const UNNAMED_NEW_THREAD = ThreadId.make("(new thread)");

/** A thread that launches another, and where: its route words the refusal. */
export interface Launched {
  /** The new thread's id, when known before its dispatch. */
  readonly threadId?: ThreadId | undefined;
  readonly projectId: ProjectId;
  /** `create_threads` starts the thread in the caller's own project. */
  readonly route?: "t3_thread_launch" | "create_threads";
}

type ProfileFor = (
  thread: LineageThread,
) => Effect.Effect<McpProfileResolved, { readonly reason: string }>;

/** The new thread's profile, or a refusal: one that cannot be worked out never starts. */
const newThreadProfile = (profileFor: ProfileFor, launched: Launched) => {
  const threadId = launched.threadId ?? UNNAMED_NEW_THREAD;
  return profileFor({
    id: threadId,
    projectId: launched.projectId,
    lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: threadId },
  }).pipe(
    Effect.mapError(
      (refusal) =>
        new OrchestratorMcpFailure({
          code: "invalid_request",
          message: `The new thread's MCP profile cannot be worked out, so it was not started. ${refusal.reason}`,
        }),
    ),
  );
};

/** The launch check proper, for a launcher narrower than `all`. */
const checkWithin = Effect.fn("LaunchMcpProfile.within")(function* (
  own: McpProfileResolved,
  theirs: McpProfileResolved,
  launched: Launched,
) {
  if (isWithinMcpProfile(theirs.profile, own.profile)) return;
  const instead =
    launched.route === "create_threads"
      ? `Use delegate_task (its sub-agent keeps this thread's profile), or ask the owner to start it.`
      : `Use delegate_task (its sub-agent keeps this thread's profile), start the thread in a project whose MCP profile is within ${named(own)}, or ask the owner to start it.`;
  return yield* new OrchestratorMcpFailure({
    code: "capability_denied",
    message: `This thread's MCP profile is ${named(own)}, and a thread it starts in that project would get ${named(theirs)}, which keeps ${mcpProfileWiderParts(theirs.profile, own.profile)} ${named(own)} does not, so it was not started. ${instead}`,
  });
});

/**
 * Marks `threadId` as started by the assistant when `own` (its starter's profile) is the
 * assistant's lineage, before the thread is made: refused when that cannot be recorded, as the
 * thread would then run without the owner's rule.
 */
const markIfAssistant = (
  marks: AssistantThreadMarks,
  own: McpProfileResolved,
  threadId: ThreadId | undefined,
) =>
  !own.assistantLineage || threadId === undefined
    ? Effect.void
    : marks.mark(threadId).pipe(
        Effect.mapError(
          (reason) =>
            new OrchestratorMcpFailure({
              code: "orchestration_error",
              message: `This thread is the assistant or one it started, and the new thread could not be recorded as one it started, so it was not started (it would not get the owner's rule). ${reason}`,
            }),
        ),
      );

/**
 * The thread holding `threadRoles.assistant` may start work in any project (the owner's yes), for a
 * new thread with an id, marked first. The follower (`null` when unread) and `rolesAssistant`, the
 * settings read `own` came from, must both name it: mid-move the follower lags behind.
 */
const startsWorkAnywhere = (
  launcher: LineageThread,
  own: McpProfileResolved,
  launched: Launched,
  rolesAssistant: string | null,
): boolean =>
  own.assistantLineage &&
  launched.threadId !== undefined &&
  launcher.id === rolesAssistant &&
  launcher.id === currentAssistantThreadId();

/**
 * Refuses a launch whose new top-level thread in `projectId` would get anything the launcher's
 * profile does not keep, unless the launcher is the assistant; no calling thread is not checked.
 * The assistant's lineage marks the new thread, so it gets the owner's rule though it has no
 * parent; a lineage marked outside input marks it too, so it gets the read host tools at most.
 */
export const makeLaunchMcpProfileCheck = Effect.gen(function* () {
  const reads = yield* makeThreadMcpProfileRoleReads;
  const marks = yield* makeAssistantThreadMarks;
  const outsideInput = yield* makeOutsideInputCarry();
  return Effect.fn("LaunchMcpProfile.check")(function* (
    launcher: LineageThread | undefined,
    launched: Launched,
  ) {
    if (launcher === undefined) return yield* ThreadStarters.recordStarted(launched.threadId);
    const { profileFor, assistantThreadId } = yield* Effect.mapError(reads, launcherUnknown);
    const own = yield* Effect.mapError(profileFor(launcher), launcherUnknown);
    if (!isEveryMcpTool(own.profile)) {
      // Worked out for the assistant too: a new thread whose profile cannot be read is refused
      // here with its reason, not only later when it is made.
      const theirs = yield* newThreadProfile(profileFor, launched);
      if (!startsWorkAnywhere(launcher, own, launched, assistantThreadId)) {
        yield* checkWithin(own, theirs, launched);
      }
    }
    yield* markIfAssistant(marks, own, launched.threadId);
    yield* outsideInput.carry(launcher, launched.threadId, "the new thread");
    yield* ThreadStarters.recordStarted(launched.threadId, launcher.id);
  });
});

/** {@link makeLaunchMcpProfileCheck} for one `t3_thread_launch`, in the handler's services. */
export const checkLaunchMcpProfile = (
  launcher: OrchestrationV2ThreadShell | undefined,
  launched: Launched,
) => Effect.flatMap(makeLaunchMcpProfileCheck, (check) => check(launcher, launched));

/**
 * Refuses a thread `launcher` starts when `started`, as it would be made, would get anything the
 * launcher's profile does not keep; `what` names it, `instead` says how to go on. The assistant's
 * lineage, and a lineage marked outside input, mark it (`mark`) or are refused (`unmarked`: no id
 * yet, so no owner's rule and no outside input mark).
 */
const checkStarted = Effect.fn("LaunchMcpProfile.checkStarted")(function* (
  launcher: LineageThread,
  started: LineageThread,
  what: string,
  instead: (own: string) => string,
  assistant: { readonly mark: true } | { readonly unmarked: string },
) {
  const profileFor = yield* Effect.mapError(yield* makeThreadMcpProfileReads, launcherUnknown);
  const own = yield* Effect.mapError(profileFor(launcher), launcherUnknown);
  if (own.assistantLineage && "unmarked" in assistant) {
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message: `This thread is the assistant or one it started, and ${what} would not get the owner's rule, so it was not started. ${assistant.unmarked}`,
    });
  }
  if (!isEveryMcpTool(own.profile)) {
    const theirs = yield* profileFor(started).pipe(
      Effect.mapError(
        (refusal) =>
          new OrchestratorMcpFailure({
            code: "invalid_request",
            message: `The new thread's MCP profile cannot be worked out, so it was not started. ${refusal.reason}`,
          }),
      ),
    );
    if (!isWithinMcpProfile(theirs.profile, own.profile)) {
      return yield* new OrchestratorMcpFailure({
        code: "capability_denied",
        message: `This thread's MCP profile is ${named(own)}, and ${what} would get ${named(theirs)}, which keeps ${mcpProfileWiderParts(theirs.profile, own.profile)} ${named(own)} does not, so it was not started. ${instead(named(own))}`,
      });
    }
  }
  const outsideInput = yield* makeOutsideInputCarry();
  if ("mark" in assistant) {
    yield* markIfAssistant(yield* makeAssistantThreadMarks, own, started.id);
    yield* outsideInput.carry(launcher, started.id, what);
    yield* ThreadStarters.recordStarted(started.id, launcher.id);
  } else {
    yield* outsideInput.refuse(launcher, what, assistant.unmarked);
  }
});

/** A top-level thread in `projectId`, as a launch or a scheduled run makes it. */
const topLevel = (threadId: ThreadId, projectId: ProjectId): LineageThread => ({
  id: threadId,
  projectId,
  lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: threadId },
});

/** The thread a scheduled run starts has no id until it runs, and no pick can name it. */
const scheduledRun = (projectId: ProjectId) =>
  topLevel(ThreadId.make(`scheduled-task-run:${projectId}`), projectId);

/** A scheduled run's thread is made when it runs, with no starter to mark it by (either mark). */
const SCHEDULE_UNMARKED = {
  unmarked:
    "Bind the task to this thread (bindToCurrentThread: true), whose runs keep its rule, or ask the owner to schedule it.",
} as const;

const SCHEDULE_INSTEAD = (own: string) =>
  `Bind the task to this thread (bindToCurrentThread: true), schedule it in a project whose MCP profile is within ${own}, use delegate_task, or ask the owner to schedule it.`;

/**
 * `schedule_task` creating a task on this machine: a task whose runs start a new top-level thread
 * (not bound to the calling thread) is refused when that thread would get more than the caller's
 * profile. The project and binding are worked out as OrchestratorMcpService.scheduleTask does. A
 * retry with the same `clientRequestId` is checked again, before anything is stored.
 */
export const checkScheduleMcpProfile = Effect.fn("LaunchMcpProfile.schedule")(function* (input: {
  readonly projectId?: ProjectId | undefined;
  readonly bindToCurrentThread?: boolean | undefined;
}) {
  const { caller } = yield* loadCaller();
  if (caller === undefined) return;
  const projectId = input.projectId ?? caller.projectId;
  // Bound to the caller, its runs go into the caller's own thread and keep its profile. A bind
  // to a thread of another project is refused by the service.
  if (input.bindToCurrentThread ?? caller.projectId === projectId) return;
  return yield* checkStarted(
    caller,
    scheduledRun(projectId),
    "a thread this task's runs start in that project",
    SCHEDULE_INSTEAD,
    SCHEDULE_UNMARKED,
  );
});

/**
 * A task here whose runs, after a change (`bindToCurrentThread` and `prompt` as the call gives
 * them), start a thread wider than the caller's profile is refused, whoever made it, and so is a
 * change to the prompt or thread of a task bound to another, wider thread; `done` ends the refusal.
 */
const checkTaskRuns = Effect.fn("LaunchMcpProfile.taskRuns")(function* (
  scheduledTaskId: ScheduledTaskId,
  bindToCurrentThread: boolean | undefined,
  done: string,
  prompt?: string | undefined,
) {
  const { caller, threads } = yield* loadCaller();
  if (caller === undefined) return;
  const changesBound = prompt !== undefined || bindToCurrentThread !== undefined;
  // Upstream's orchestrator toolkit does not name this service (`schedule_task` declares only its
  // own services). The server hands every toolkit call the whole context it was built with
  // (McpHttpServer's `provideRegistrationServices`), which holds it; a test through that wiring
  // pins it (scheduleForkMcpProfile.test.ts). Without it the task cannot be read: refused.
  const service = yield* Effect.serviceOption(ScheduledTasks.ScheduledTaskService);
  if (Option.isNone(service)) {
    return yield* new OrchestratorMcpFailure({
      code: "orchestration_error",
      message: `The scheduled task cannot be read here, so ${done}.`,
    });
  }
  const { tasks } = yield* service.value.list().pipe(
    Effect.mapError(
      (error) =>
        new OrchestratorMcpFailure({
          code: "orchestration_error",
          message: `Could not load scheduled task: ${error.message}`,
        }),
    ),
  );
  const task = tasks.find((candidate) => candidate.id === scheduledTaskId);
  // Missing here: left to the service's "not found". A task made between this read and the
  // service's own is checked there, on the row it writes.
  if (task === undefined) return;
  // Bound to another thread: the service's rule (scheduledTaskMcpProfile.ts), here too so a refused
  // change does not use up the webhook secretRef it carries (the service consumes it first).
  if (task.threadId !== null && changesBound) {
    const profileFor = yield* Effect.mapError(yield* makeThreadMcpProfileReads, launcherUnknown);
    const own = yield* Effect.mapError(profileFor(caller), launcherUnknown);
    const refusal = yield* boundToWiderRefusal({
      profileFor,
      threads,
      own,
      callerId: caller.id,
      existing: task,
      next: {
        prompt: prompt ?? task.prompt,
        projectId: task.projectId,
        threadId:
          bindToCurrentThread === true
            ? caller.id
            : bindToCurrentThread === false
              ? null
              : task.threadId,
      },
    });
    if (refusal !== null) {
      return yield* new OrchestratorMcpFailure({ code: "capability_denied", message: refusal });
    }
  }
  if (bindToCurrentThread === true) return;
  // The service keeps the stored thread unless the call binds or unbinds it.
  const threadId = bindToCurrentThread === false ? null : task.threadId;
  if (threadId !== null) return;
  return yield* checkStarted(
    caller,
    scheduledRun(task.projectId),
    "a thread this task's runs start in its project",
    (own) => `${SCHEDULE_INSTEAD(own)} delete_scheduled_task removes it. The ${done.slice(4)}.`,
    SCHEDULE_UNMARKED,
  );
});

/**
 * `schedule_task` changing a scheduled task here (unbind, rewrite, re-enable, pause): refused by
 * the rules above. Deleting it or binding it to the caller is the way out; a missing task is the
 * service's.
 */
export const checkEditMcpProfile = (
  scheduledTaskId: ScheduledTaskId,
  bindToCurrentThread: boolean | undefined,
  prompt: string | undefined,
) => checkTaskRuns(scheduledTaskId, bindToCurrentThread, "the task was not changed", prompt);

/** `run_scheduled_task_now` here: the run starts the task's thread now, so the same rule holds. */
export const checkScheduleRunMcpProfile = (scheduledTaskId: ScheduledTaskId) =>
  checkTaskRuns(scheduledTaskId, undefined, "the task was not run");

/**
 * `t3_thread_transfer` with `action: "fork"`: the fork is a thread whose parent is `source`, so
 * its profile is its project's or the server's cut to the source's, which may be wider than the
 * caller's own when the caller forks another thread. Refused then, before the fork is made.
 */
export const checkForkMcpProfile = Effect.fn("LaunchMcpProfile.fork")(function* (
  source: LineageThread,
  targetThreadId: ThreadId,
) {
  const { caller } = yield* loadCaller();
  if (caller === undefined) return;
  // As ThreadForkService.plan makes it: the source's project, and none of its delegation.
  const fork: LineageThread = {
    id: targetThreadId,
    projectId: source.projectId,
    lineage: {
      parentThreadId: source.id,
      relationshipToParent: "fork",
      rootThreadId: source.lineage.rootThreadId,
    },
  };
  return yield* checkStarted(
    caller,
    fork,
    "a fork of that thread",
    (own) =>
      `Fork this thread instead, or a thread whose MCP profile is within ${own}, use delegate_task, or ask the owner to fork it.`,
    { mark: true },
  );
});

/**
 * Refuses a thread with a narrower profile than `all` starting a thread on another machine
 * (`t3_thread_launch` or `schedule_task` with `environmentId`): there the thread would get that
 * machine's profile, and a launch carries none. `delegate_task` to that machine carries it.
 */
const refuseLaunchElsewhere = Effect.fn("LaunchMcpProfile.elsewhere")(function* (
  launcher: OrchestrationV2ThreadShell | undefined,
  done = "it was not started",
) {
  if (launcher === undefined) return;
  const own = yield* Effect.mapError((yield* makeThreadMcpProfiles)(launcher), launcherUnknown);
  // A thread started there carries no mark of the assistant, so it would not get the owner's rule.
  if (own.assistantLineage) {
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message: `This thread is the assistant or one it started, and a thread started on another machine would not get the owner's rule, so ${done}. Use delegate_task with environmentId (the task is carried there as the assistant's), or start the thread on this machine.`,
    });
  }
  // There it reads that machine's settings, which hold no outside input mark of this thread's.
  yield* Effect.flatMap(makeOutsideInputCarry(), (outsideInput) =>
    outsideInput.refuse(
      launcher,
      "a thread started on another machine",
      "Start the thread on this machine, or use delegate_task on this machine.",
      done,
    ),
  );
  if (isEveryMcpTool(own.profile)) return;
  return yield* new OrchestratorMcpFailure({
    code: "capability_denied",
    message: `This thread's MCP profile is ${named(own)}, and a thread started on another machine gets that machine's profile, so ${done}. Use delegate_task with environmentId (the task keeps this thread's profile there), or start the thread on this machine.`,
  });
});

/** The callers of `McpToolAccess.startsThreads` that start their threads on this machine. */
const startingHere = new WeakSet<object>();

/**
 * McpToolAccess.startsThreads' own path, before it works out the new thread's modes: the thread
 * starts on this machine, where `checkLaunchMcpProfile` checks it. A caller is loaded per call.
 */
export const startsHere = (caller: object): void => void startingHere.add(caller);

/**
 * McpToolAccess.startsThreads' modes, worked out on both paths: a caller its own path did not mark
 * starts the thread on another machine, which a narrowed caller is refused (fail closed: any other
 * path to the modes is treated as that).
 */
export const refuseUnlessHere = (caller: {
  readonly caller: OrchestrationV2ThreadShell | undefined;
}) => (startingHere.has(caller) ? Effect.void : refuseLaunchElsewhere(caller.caller));

/**
 * The tools and parameters `checkForwarded` matches by name, typed against upstream's toolkits: a
 * rename there fails the typecheck here instead of dropping the check without a word.
 */
const FORK_TOOL = "t3_thread_transfer" satisfies keyof (typeof ThreadToolkit)["tools"];
const SCHEDULE_TOOL = "schedule_task" satisfies keyof (typeof OrchestratorToolkit)["tools"];
const RUN_NOW_TOOL = "run_scheduled_task_now" satisfies keyof (typeof ThreadToolkit)["tools"];
const PENDING_TOOL = "t3_pending_request" satisfies keyof (typeof ThreadToolkit)["tools"];
const LAUNCH_TOOL = "t3_thread_launch" satisfies keyof (typeof ProjectToolkit)["tools"];
type LaunchParams = Tool.Parameters<(typeof ProjectToolkit)["tools"][typeof LAUNCH_TOOL]>;
const OUTSIDE_INPUT = "outsideInput" satisfies keyof LaunchParams;
type ForkParams = Tool.Parameters<(typeof ThreadToolkit)["tools"][typeof FORK_TOOL]>;
type ScheduleParams = Tool.Parameters<(typeof OrchestratorToolkit)["tools"][typeof SCHEDULE_TOOL]>;
const ACTION = "action" satisfies keyof ForkParams;
const FORK_ACTION = "fork" satisfies ForkParams[typeof ACTION];
const TASK_ID = "scheduledTaskId" satisfies keyof ScheduleParams;

/**
 * A call forwarded to another machine, checked before it is sent (it sees no calling thread): model
 * policy, an approval's decision only for an own task there, a launch asking for the outside input
 * mark (kept by this machine only), then a narrowed caller's call that may start a thread there (a
 * fork, a scheduled task change or run). A refusal sends nothing.
 */
export const checkForwarded = Effect.fn("LaunchMcpProfile.forwarded")(function* (
  tool: string,
  params: object,
  environmentId: EnvironmentId | undefined,
) {
  yield* ModelPolicyCheck.checkForwarded(tool, params);
  // Fork (host tools, issue 885): this machine's hostTools setting, before a host tool call goes.
  yield* checkHostToolsForwarded(tool, environmentId);
  if (tool === PENDING_TOOL) yield* PendingRequestDecision.checkForwarded(params, environmentId);
  const input = params as {
    readonly [ACTION]?: unknown;
    readonly [TASK_ID]?: unknown;
    readonly [OUTSIDE_INPUT]?: unknown;
  };
  if (tool === LAUNCH_TOOL && input[OUTSIDE_INPUT] !== undefined) {
    return yield* new OrchestratorMcpFailure({
      code: "capability_denied",
      message:
        "outsideInput cannot be carried to a thread started on another machine (that machine reads its own settings), so it was not started. Start the thread on this machine, or ask the owner to mark it outside input on that machine.",
    });
  }
  const done =
    tool === FORK_TOOL && input[ACTION] === FORK_ACTION
      ? "it was not forked"
      : tool === SCHEDULE_TOOL && input[TASK_ID] !== undefined
        ? "the task was not changed"
        : tool === RUN_NOW_TOOL
          ? "the task was not run"
          : undefined;
  if (done === undefined) return;
  const { caller } = yield* loadCaller();
  return yield* refuseLaunchElsewhere(caller, done);
});
