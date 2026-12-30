import { parseHandoffMessageId, parseHandoffWriteMessageId } from "./handoff/handoffFacts.ts";
import { typed } from "./typedQueue.ts";
import { PROVIDER_SEND_TURN_MAX_INPUT_CHARS } from "@t3tools/contracts/chatAttachment";
import {
  type OrchestrationV2ConversationMessage as Message,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2ExecutionNode,
  type OrchestrationV2Notification as Notification,
  type OrchestrationV2Run as Run,
  type OrchestrationV2RunAttempt,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2ThreadProjection,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import { type PullRequestDetail } from "@t3tools/contracts/pullRequest";
import { type ThreadPullRequestLink } from "@t3tools/contracts/threadPullRequest";
import { expandAssistantCitationsForProvider } from "@t3tools/shared/assistantCitations";
import type { OrchestratorDispatchError } from "../orchestration-v2/Orchestrator.ts";
import type * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import {
  combinePullRequestWatchWakes,
  pullRequestWatchMessage,
  type PullRequestWatchReport,
  type PullRequestWatchWake,
} from "../orchestration-v2/pullRequestWatch.ts";
import { threadPullRequestKeysEqual } from "../sourceControl/threadPullRequests.ts";

type Monitor = Extract<Notification["source"], { kind: "monitor" }>;
type Stamp = NonNullable<Monitor["pullRequest"]>;
type Group = Message & {
  notification: Notification & { source: Monitor & { queuedWaits: readonly string[] } };
};
type Projection = Pick<OrchestrationV2ThreadProjection, "messages" | "thread">;
type Emit = (
  event: Omit<OrchestrationV2DomainEvent, "id">,
) => Effect.Effect<unknown, OrchestratorDispatchError>;

export function grouped(message: Message | undefined): message is Group {
  const source = message?.notification?.source;
  return source?.kind === "monitor" && source.queuedWaits !== undefined;
}

export function isWatch(notification: Notification | undefined) {
  return notification?.source.kind === "monitor" && notification.source.pullRequest !== undefined;
}

export function hasWaits(projection: Projection, run: Run) {
  const message = projection.messages.find((item) => item.id === run.userMessageId);
  return grouped(message) && message.notification.source.queuedWaits.length > 0;
}

// Stable: the person's manual order, the server's requeued results and the relative order of
// automated deliveries all survive. Nothing is re-dispatched, cancelled or acknowledged here.
export function noticesLast(ordered: Run[], messages: readonly Message[]) {
  const queued = new Set(ordered.map((run) => run.userMessageId));
  const ranks = new Map<Message["id"], number>();
  for (const message of messages) {
    if (!queued.has(message.id)) continue;
    if (typed(message)) ranks.set(message.id, -1);
    else if (grouped(message)) ranks.set(message.id, 1);
  }
  // The handoff puts its own send first while preparing the new session. Moving it back
  // would cancel it at the final check. Keep its saved position among the people it moves.
  if (Array.from(ranks.values()).includes(-1)) {
    for (const { threadId, userMessageId } of ordered) {
      if (
        parseHandoffMessageId(threadId, userMessageId) !== null ||
        parseHandoffWriteMessageId(threadId, userMessageId) !== null
      )
        ranks.set(userMessageId, -1);
    }
  }
  if (ranks.size)
    ordered.sort((a, b) => (ranks.get(a.userMessageId) ?? 0) - (ranks.get(b.userMessageId) ?? 0));
}

const oneLine = (text: string) => text.replace(/\s+/gu, " ").trim();

// Read from upstream's finished message, which uses no more of the report than this: a migration
// imports pullRequestWatch.ts, so the fork may not export its parts there.
function watchWording(
  changes: PullRequestWatchReport["changes"],
  context: { readonly baseBranch: string; readonly headSha: string | null },
) {
  const only = changes[0];
  const report = {
    changes,
    currentFailures: only?.kind === "checks-failed" ? only.failed : [],
    exhausted: false,
  } as PullRequestWatchReport;
  const lines = pullRequestWatchMessage({ number: 0, url: "", ...context, report }).text.split(
    "\n",
  );
  return { changes: oneLine(lines.slice(1, -2).join(" ")), closing: lines.at(-1)! };
}
const WATCHING_CLOSING = watchWording([], { baseBranch: "", headSha: null }).closing;

// A watch reports deltas. A conflict can arrive while a failed check still needs fixing.
export function watchSection(
  link: Pick<ThreadPullRequestLink, "number" | "url">,
  detail: Pick<PullRequestDetail, "baseBranch" | "checks">,
  report: PullRequestWatchReport,
) {
  const { next, changes, exhausted } = report;
  const context = { baseBranch: detail.baseBranch, headSha: next.headSha };
  const facts: Record<string, string> = {};
  // A newer notice replaces the queued one, so approvals name every check still held on this head.
  const held = detail.checks.filter((check) => check.status === "action-required");
  for (const change of changes) {
    const shown =
      change.kind === "checks-awaiting-approval" && held.length > 0
        ? { ...change, checks: held }
        : change;
    facts[change.kind] = watchWording([shown], context).changes;
  }
  if (next.failedChecks.length && !facts["checks-finished"]) {
    const failed = report.currentFailures.length
      ? report.currentFailures
      : detail.checks.filter((check) => check.status === "failure" || check.status === "cancelled");
    facts["checks-failed"] = watchWording([{ kind: "checks-failed", failed }], context).changes;
  }
  if (next.conflicting) facts.conflicting = `Conflicts with ${detail.baseBranch}.`;
  if (next.rebaseRequired) facts["needs-rebase"] = `Rebase onto ${detail.baseBranch} required.`;
  if (next.awaitingApproval?.length && !facts["checks-awaiting-approval"]) {
    facts["checks-awaiting-approval"] = `Awaiting approval: ${next.awaitingApproval.join(", ")}`;
  }
  if (exhausted)
    facts.ended = "Stopped watching after repeated comments. Call watch_pull_request to resume.";
  const failed =
    next.failedChecks.length > 0 ||
    next.conflicting ||
    next.rebaseRequired ||
    facts["merge-queue-removed"];
  return {
    facts,
    text: `Pull request #${link.number} (${link.url})`,
    summary: `#${link.number}: ${Object.keys(facts).join(", ").replaceAll("-", " ")}`,
    outcome: failed
      ? ("failed" as const)
      : next.passed
        ? ("completed" as const)
        : ("updated" as const),
  };
}

function stamps(source: Monitor) {
  return source.pullRequest ? [source.pullRequest, ...(source.otherPullRequests ?? [])] : [];
}

function render(requests: readonly Stamp[], queuedWaits: readonly string[]) {
  const wakes: PullRequestWatchWake[] = requests.map(({ section }) => {
    const { text, summary, outcome, facts } = section!;
    return {
      text: oneLine([text, ...Object.values(facts ?? {})].join(" ")),
      notification: { source: { kind: "monitor" }, summary, outcome },
    };
  });
  const watching = requests.findLastIndex((stamp) => !stamp.watchEnded);
  if (watching >= 0) {
    const wake = wakes[watching]!;
    wakes[watching] = { ...wake, text: `${wake.text} ${WATCHING_CLOSING}` };
  }
  if (queuedWaits.length)
    wakes.push({
      text: queuedWaits.join("\n"),
      notification: { source: { kind: "monitor" }, summary: "Wait ended", outcome: "completed" },
    });
  const [first, ...others] = requests;
  const combined = combinePullRequestWatchWakes([wakes[0]!, ...wakes.slice(1)]);
  return {
    text: combined.text.replaceAll("\n\n", "\n"),
    notification: {
      ...combined.notification,
      source: {
        kind: "monitor" as const,
        queuedWaits,
        ...(first && { pullRequest: first }),
        ...(others.length && { otherPullRequests: others }),
      },
    },
  };
}

export function queued(notification: Notification | undefined, text: string) {
  const source = notification?.source;
  if (!notification || source?.kind !== "monitor") return {};
  if (source.queuedWaits?.length && !source.pullRequest) return render([], source.queuedWaits);
  // Upstream combines approvals and failures separately per head (combineQueuedCheckNotice).
  if (!source.pullRequest || source.approvalBatch || source.failureBatch) return {};
  const { outcome, summary } = notification;
  const requests = stamps(source);
  if (requests.length > 1 && requests.some((stamp) => !stamp.section)) return {};
  return render(
    requests.map((stamp) => ({ ...stamp, section: stamp.section ?? { text, outcome, summary } })),
    [],
  );
}

export function refresh(
  message: Group,
  projection: Projection,
  stale: (projection: Projection, stamp: Stamp) => boolean,
) {
  const source = message.notification.source;
  const requests = stamps(source);
  const current = requests.filter((stamp) => !stale(projection, stamp));
  // Older queued slot wakes have only a relative countdown. It began before queueing.
  const waits = source.queuedWaits.map((line) =>
    line.replace(
      /^(\[wait [^\]]+\] slot(?: [^:]+)?: free\. )Call delegate_task or t3_thread_send within \d+ s; the slot is held for this thread\./u,
      "$1The earlier hold may have expired. Try delegate_task or t3_thread_send again.",
    ),
  );
  if (
    current.length === requests.length &&
    waits.every((line, i) => line === source.queuedWaits[i])
  )
    return undefined;
  return { ...message, ...render(current, waits) };
}

// A standalone failure stays an upstream batch until a wait or another kind of
// news joins it. A mixed notice must never be replaced wholesale on the next sweep.
function foldable(message: Message | undefined) {
  const source = message?.notification?.source;
  if (source?.kind !== "monitor") return undefined;
  if (source.queuedWaits !== undefined || (source.failureBatch && source.pullRequest?.section))
    return source;
  return undefined;
}

export const fold = Effect.fn("BusyNotices.fold")(function* (
  projection: Pick<OrchestrationV2ThreadProjection, "messages" | "runs">,
  incoming: Message,
  emit: Emit,
) {
  const source = foldable(incoming);
  if (!source) return false;
  const queuedIds = new Set(
    projection.runs.filter((run) => run.status === "queued").map((run) => run.userMessageId),
  );
  const target = projection.messages.findLast((message) => {
    if (!queuedIds.has(message.id)) return false;
    const earlier = foldable(message);
    if (!earlier) return false;
    // Upstream already tried combining failure batches on the same head.
    if (source.failureBatch && earlier.failureBatch) return false;
    return true;
  });
  const previous = foldable(target);
  if (!target || !previous) return false;
  const requests = stamps(previous);
  for (const stamp of stamps(source)) {
    const index = requests.findIndex((other) => threadPullRequestKeysEqual(other, stamp));
    if (index < 0) {
      requests.push(stamp);
      continue;
    }
    const old = requests[index]!;
    const prior = old.section?.facts;
    const section = stamp.section!;
    const facts = { ...section.facts };
    if (old.watchStartedAt === stamp.watchStartedAt && prior) {
      if (prior.remarks) facts.remarks = [prior.remarks, facts.remarks].filter(Boolean).join(" ");
      if (!stamp.watchEnded && prior["merge-queue-removed"])
        facts["merge-queue-removed"] ??= prior["merge-queue-removed"];
    }
    requests[index] = {
      ...stamp,
      ...(facts.remarks && { headSha: null }),
      section: { ...section, facts },
    };
  }
  const updated = render(requests, [
    ...(previous.queuedWaits ?? []),
    ...(source.queuedWaits ?? []),
  ]);
  // Spill into another queued run rather than lose an action at the provider's input limit.
  if (expandAssistantCitationsForProvider(updated.text).length > PROVIDER_SEND_TURN_MAX_INPUT_CHARS)
    return false;
  yield* emit({
    type: "message.updated",
    threadId: target.threadId,
    runId: target.runId!,
    occurredAt: incoming.createdAt,
    payload: { ...target, ...updated, updatedAt: incoming.createdAt },
  });
  return true;
});

type Send = Extract<OrchestrationV2ServerCommand, { type: "message.dispatch" }>;
export const silentStart = (command: Send) =>
  command.creationSource === "server" &&
  command.dispatchMode.type === "defer_start" &&
  command.messageId.startsWith("message:slot-filler-start:");

// An idle local parent needs a run to own the child. Finish that run at release without starting a provider.
export const finishStart = Effect.fn("BusyNotices.finishStart")(function* (
  state: {
    run: Run;
    attempt: OrchestrationV2RunAttempt;
    rootNode: OrchestrationV2ExecutionNode;
    preparationItem: Extract<OrchestrationV2TurnItem, { type: "command_execution" }>;
  },
  now: DateTime.Utc,
  emit: Emit,
) {
  const { run, attempt, rootNode, preparationItem } = state;
  if (
    run.workspacePreparation ||
    !run.userMessageId.startsWith(`message:slot-filler-start:${run.threadId}:`)
  )
    return false;
  const event = {
    threadId: run.threadId,
    runId: run.id,
    nodeId: rootNode.id,
    providerInstanceId: run.providerInstanceId,
    occurredAt: now,
  };
  const done = { status: "completed" as const, completedAt: now };
  yield* emit({ ...event, type: "run-attempt.updated", payload: { ...attempt, ...done } });
  yield* emit({ ...event, type: "node.updated", payload: { ...rootNode, ...done } });
  yield* emit({
    ...event,
    type: "turn-item.updated",
    payload: { ...preparationItem, ...done, title: "Slot filler", exitCode: 0, updatedAt: now },
  });
  yield* emit({ ...event, type: "run.updated", payload: { ...run, ...done } });
  return true;
});
