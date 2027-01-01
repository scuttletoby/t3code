/**
 * Fork (issue 2542): before upstream's usage-limit resume is sent, an old delegated child asks its
 * parent instead, a resume whose account still reads spent waits, and so does one whose turn on the
 * account has not come (limitResumeTurn.ts). A held resume stores nothing, as a refused slot does;
 * upstream asks again next tick. Docs: settings/server.limitResumeChildMaxAge.md.
 */
import {
  CommandId,
  isDelegatedAppThread,
  isProviderNativeSubagentThread,
  MessageId,
  type OrchestrationV2Run,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2TurnItem,
  type RunId,
  type ServerProvider,
  type ServerSettingsError,
  type ThreadId,
} from "@t3tools/contracts";
import { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import { LimitResumeTurn } from "./limitResumeTurn.ts";

type LimitResume = Extract<OrchestrationV2ServerCommand, { readonly type: "message.dispatch" }>;

/** Upstream's resume of a run that failed on a usage limit. */
export const isLimitResume = (command: OrchestrationV2ServerCommand): command is LimitResume =>
  command.type === "message.dispatch" && command.usageLimitContinuationOfRunId !== undefined;

/** Items that show a run worked; an automatic resume that only met the limit again has none. */
const WORK_ITEMS: ReadonlyArray<OrchestrationV2TurnItem["type"]> = [
  "assistant_message",
  "reasoning",
  "command_execution",
  "file_change",
  "file_search",
  "web_search",
  "dynamic_tool",
  "subagent",
];

/** Upstream's own arm and resume ids (or a legacy arm with none); any other is a person's choice. */
const armedAutomatically = (requestId: string | undefined) =>
  requestId === undefined ||
  requestId.startsWith("limit-arm:") ||
  requestId.startsWith("limit-resume:");

type ChainRun = Pick<OrchestrationV2Run, "id" | "completedAt" | "usageLimitContinuationOfRunId">;

/** `runId` and the automatic resumes before it, newest first, back to the run they continue. */
function resumeChain(runs: ReadonlyArray<ChainRun>, runId: RunId): ReadonlyArray<ChainRun> {
  const byId = new Map(runs.map((run) => [run.id, run]));
  const chain: Array<ChainRun> = [];
  let run = byId.get(runId);
  while (run !== undefined && chain.length <= runs.length) {
    chain.push(run);
    run =
      run.usageLimitContinuationOfRunId === undefined
        ? undefined
        : byId.get(run.usageLimitContinuationOfRunId);
  }
  return chain;
}

/** When the child last did real work: the stop of the newest run in `chain` that worked, or of its first run. */
function lastWorkStop(
  chain: ReadonlyArray<ChainRun>,
  worked: ReadonlySet<RunId>,
): DateTime.Utc | null {
  const run = chain.find((one) => worked.has(one.id)) ?? chain.at(-1);
  return run?.completedAt ?? null;
}

/** The spent window of the account that holds the resume, with its later reset; null: room. */
function spentUntil(
  provider: ServerProvider | undefined,
  model: string,
  nowMs: number,
): { readonly label: string; readonly resetsAt: string } | null {
  const window = exhaustedUsageWindow(provider, nowMs, model);
  // A window with no reset clock is not evidence of when it opens: it does not hold a resume.
  if (window?.resetsAt == null || !(Date.parse(window.resetsAt) > nowMs)) return null;
  return { label: window.label, resetsAt: window.resetsAt };
}

const iso = (at: DateTime.Utc) => DateTime.formatIso(at);

/** The notice to the parent; `prompt` is the task's brief, cut to its start. */
function oldChildNotice(input: {
  readonly childThreadId: ThreadId;
  readonly taskId: string;
  readonly title: string;
  readonly prompt: string;
  readonly stoppedAt: DateTime.Utc;
  readonly resetAt: string;
  readonly maxAge: Duration.Duration;
}): { readonly text: string; readonly summary: string } {
  const brief = input.prompt.replace(/\s+/g, " ").trim();
  const start = brief.length > 300 ? `${brief.slice(0, 300)}…` : brief;
  const hours = Math.round(Duration.toHours(input.maxAge));
  return {
    summary: `Not resumed after its usage limit: "${input.title}", stopped ${iso(input.stoppedAt)}. Resume or cancel?`,
    text: [
      `T3: your delegated task "${input.title}" (task ${input.taskId}, thread ${input.childThreadId}) stopped on a usage limit at ${iso(input.stoppedAt)}. Its account reset at ${input.resetAt}, but T3 did not resume it: it last worked more than ${hours} hours ago, so its work may have been done another way since.`,
      `It was doing: ${start}`,
      `To resume it, send it a message (t3_thread_send). To cancel it, task_cancel task ${input.taskId}. It waits until you choose.`,
    ].join("\n\n"),
  };
}

interface HoldDeps {
  readonly maxAge: Effect.Effect<Duration.Duration, ServerSettingsError>;
  readonly providers: Effect.Effect<ReadonlyArray<ServerProvider>>;
  readonly turn: LimitResumeTurn["Service"];
}

/**
 * `threads` with upstream's usage-limit resumes checked first (see the file's comment). A held
 * resume returns what a refused slot does. A check that cannot read its records holds too, and
 * logs once; upstream asks again next tick.
 */
const holdLimitResumes = (
  threads: ThreadManagement.ThreadManagementService["Service"],
  deps: HoldDeps,
): ThreadManagement.ThreadManagementService["Service"] => {
  /** The last reason logged per resume, so a waiting resume is logged once per reason. */
  const told = new Map<CommandId, string>();
  const held = Effect.fn("LimitResumeHold.held")(function* (
    command: LimitResume,
    message: string,
    detail: Record<string, unknown>,
  ) {
    if (told.get(command.commandId) !== message) {
      told.set(command.commandId, message);
      yield* Effect.logInfo(message, { threadId: command.threadId, ...detail });
    }
    return { sequence: 0, storedEvents: [] };
  });

  /** The parent's notice, then the child's resume off; `false`: not sent, so not switched off. */
  const askParent = Effect.fn("LimitResumeHold.askParent")(function* (
    command: LimitResume,
    child: { readonly title: string; readonly parentThreadId: ThreadId | null },
    recovery: { readonly runId: RunId; readonly resetAt: string },
    stoppedAt: DateTime.Utc,
    maxAge: Duration.Duration,
  ) {
    const identity = `${command.threadId}:${recovery.runId}:${Date.parse(recovery.resetAt)}`;
    const parent =
      child.parentThreadId === null ? null : yield* threads.getThreadShell(child.parentThreadId);
    const task =
      parent === null || parent.archivedAt !== null || parent.deletedAt !== null
        ? undefined
        : (yield* threads.getThreadRecords(parent.id, ["subagents"], {
            subagentChildThreadIds: [command.threadId],
          })).subagents[0];
    if (parent !== null && task !== undefined) {
      const notice = oldChildNotice({
        childThreadId: command.threadId,
        taskId: task.id,
        title: task.title ?? child.title,
        prompt: task.prompt,
        stoppedAt,
        resetAt: recovery.resetAt,
        maxAge,
      });
      // Fixed ids: sent again after a restart, the engine stores nothing new.
      yield* threads.dispatch({
        type: "message.dispatch",
        commandId: CommandId.make(`fork-limit-old-child:${identity}`),
        messageId: MessageId.make(`message:fork-limit-old-child:${identity}`),
        threadId: parent.id,
        text: notice.text,
        notification: {
          source: { kind: "delegated_task", taskIds: [task.id] },
          outcome: "updated",
          summary: notice.summary,
        },
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "agent",
        creationSource: "server",
      });
    }
    yield* threads.dispatch({
      type: "thread.metadata.update",
      commandId: CommandId.make(`fork-limit-old-child-off:${identity}`),
      threadId: command.threadId,
      limitRecovery: { runId: recovery.runId, resetAt: recovery.resetAt, autoResume: false },
    });
    yield* Effect.logInfo(
      task === undefined
        ? "usage-limit resume of an old delegated child is off; no parent here to ask"
        : "usage-limit resume of an old delegated child is off; its parent was asked",
      {
        threadId: command.threadId,
        parentThreadId: child.parentThreadId,
        stoppedAt: iso(stoppedAt),
      },
    );
    return { sequence: 0, storedEvents: [] };
  });

  const check = Effect.fn("LimitResumeHold.check")(function* (command: LimitResume) {
    const runId = command.usageLimitContinuationOfRunId!;
    // No such thread: upstream's to refuse, as the slot gate leaves it.
    if ((yield* threads.getThreadShell(command.threadId)) === null)
      return yield* threads.dispatch(command);
    const { thread, runs } = yield* threads.getThreadRecords(command.threadId, ["runs"]);
    const now = yield* DateTime.now;
    const maxAge = yield* deps.maxAge;
    const recovery = thread.limitRecovery;
    if (
      Duration.toMillis(maxAge) > 0 &&
      isDelegatedAppThread(thread) &&
      !isProviderNativeSubagentThread(thread) &&
      armedAutomatically(command.usageLimitRecoveryRequestId) &&
      recovery != null &&
      recovery.runId === runId
    ) {
      const chain = resumeChain(runs, runId);
      const resumes = chain.slice(0, -1).map((run) => run.id);
      const { turnItems } =
        resumes.length === 0
          ? { turnItems: [] }
          : yield* threads.getThreadRecords(command.threadId, ["turnItems"], {
              turnItemRunIds: resumes,
              turnItemTypes: WORK_ITEMS,
            });
      const worked = new Set(
        turnItems.flatMap((item) => (item.runId === null ? [] : [item.runId])),
      );
      const stoppedAt = lastWorkStop(chain, worked);
      if (
        stoppedAt !== null &&
        DateTime.toEpochMillis(now) - DateTime.toEpochMillis(stoppedAt) > Duration.toMillis(maxAge)
      ) {
        return yield* askParent(
          command,
          { title: thread.title, parentThreadId: thread.lineage.parentThreadId },
          recovery,
          stoppedAt,
          maxAge,
        );
      }
    }
    const provider = (yield* deps.providers).find(
      (candidate) => candidate.instanceId === thread.providerInstanceId,
    );
    const spent = spentUntil(provider, thread.modelSelection.model, DateTime.toEpochMillis(now));
    if (spent !== null)
      return yield* held(command, "usage-limit resume waits: its account still reads spent", {
        instanceId: thread.providerInstanceId,
        window: spent.label,
        resetsAt: spent.resetsAt,
      });
    // A person who pressed Resume on this thread does not wait behind automatic resumes.
    if (!armedAutomatically(command.usageLimitRecoveryRequestId)) {
      told.delete(command.commandId);
      return yield* threads.dispatch(command);
    }
    const turn = yield* deps.turn.take(command.threadId, thread.providerInstanceId);
    if (turn.type === "wait")
      return yield* held(command, "usage-limit resume waits for its turn on its account", {
        instanceId: thread.providerInstanceId,
        live: turn.live,
        max: turn.max,
      });
    const giveBack = deps.turn.giveBack(command.threadId);
    const sent = yield* threads.dispatch(command).pipe(Effect.onError(() => giveBack));
    // Nothing was stored: no agent slot is free, so it is not live on the account either.
    if (sent.sequence === 0) yield* giveBack;
    else told.delete(command.commandId);
    return sent;
  });

  return {
    ...threads,
    dispatch: (command) =>
      isLimitResume(command)
        ? check(command).pipe(
            Effect.catch((cause) =>
              held(command, "usage-limit resume waits: its records could not be read", {
                cause,
              }),
            ),
          )
        : threads.dispatch(command),
  };
};

/** Upstream's thread management with usage-limit resumes checked first (see the file's comment). */
export const layerOver = Layer.effect(
  ThreadManagement.ThreadManagementService,
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    const settings = yield* ServerSettings.ServerSettingsService;
    const registry = yield* ProviderRegistry;
    const turn = yield* LimitResumeTurn;
    return holdLimitResumes(threads, {
      maxAge: settings.getSettings.pipe(Effect.map((current) => current.limitResumeChildMaxAge)),
      providers: registry.getProviders,
      turn,
    });
  }),
);
