/** Fork: the pure handoff facts (the quiet rule, the message ids) and the message text. */
import { describe, expect, it } from "@effect/vitest";
import {
  MessageId,
  type OrchestrationV2ThreadProjection,
  PROVIDER_SEND_TURN_MAX_INPUT_CHARS,
  ProviderThreadId,
  RunAttemptId,
  RunId,
  type ScheduledTask,
  ScheduledTaskId,
  ThreadId,
} from "@t3tools/contracts";
import { expandAssistantCitationsForProvider } from "@t3tools/shared/assistantCitations";
import * as Effect from "effect/Effect";

import {
  at,
  handoffMessageId,
  modelSelection,
  projection,
  run,
  runId,
  threadId,
  turnItem,
} from "./handoff.testkit.ts";
import { makeTurnUsageCheckpoints } from "../../orchestration-v2/turnUsageCheckpoints.ts";
import { handoffRecordMessageIds } from "./handoffDispatch.ts";
import {
  HANDOFF_ACCOUNT_SUFFIX,
  HANDOFF_FALLBACK_SUFFIX,
  HANDOFF_LOUD_SUFFIX,
  HANDOFF_RESEND_MARK,
  HANDOFF_RETRY_SUFFIX,
  handoffBlockers,
  handoffDispatchDropped,
  handoffThreadFacts,
  handoffWriteIds,
  latestStartedRun,
  parseHandoffMessageId,
  parseHandoffWrite,
  parseHandoffWriteMessageId,
  recordsAtRunEnd,
  runUnderWay,
  threadAvailable,
} from "./handoffFacts.ts";
import * as McpInvocationContext from "../../mcp/McpInvocationContext.ts";
import type { ThreadManagementService } from "../../orchestration-v2/ThreadManagementService.ts";
import { threadScheduledTasks } from "../orchestratorState.ts";
import {
  HANDOFF_NOTES_IN_THREAD,
  HANDOFF_RULES,
  handoffMessageText,
  handoffNewerRules,
} from "./handoffMessage.ts";
import { queuedSenders } from "./handoffNewer.ts";
import * as OwnHandoffRead from "./ownHandoffRead.ts";

const base = projection({ usedTokens: 160_000 });
type Records = OrchestrationV2ThreadProjection;
const kinds = (records: Records) => handoffBlockers(records).map((blocker) => blocker.kind);

describe("parseHandoffMessageId", () => {
  it("reads the source run, the loud mark and the retry, and nothing else", () => {
    expect(parseHandoffMessageId(threadId, handoffMessageId)).toEqual({
      runId,
      loud: false,
      retry: false,
      turn: false,
    });
    expect(parseHandoffMessageId(threadId, `${handoffMessageId}:retry1`)).toEqual({
      runId,
      loud: false,
      retry: true,
      turn: false,
    });
    expect(parseHandoffMessageId(threadId, `${handoffMessageId}:loud`)).toEqual({
      runId,
      loud: true,
      retry: false,
      turn: false,
    });
    expect(parseHandoffMessageId(threadId, `${handoffMessageId}:loud:retry1`)).toEqual({
      runId,
      loud: true,
      retry: true,
      turn: false,
    });
    expect(parseHandoffMessageId(threadId, `${handoffMessageId}:turn:loud:retry1`)).toEqual({
      runId,
      loud: true,
      retry: true,
      turn: true,
    });
    // The marks in the wrong order name no real run, and the loud mark still alerts.
    expect(parseHandoffMessageId(threadId, `${handoffMessageId}:retry1:loud`)).toEqual({
      runId: `${runId}:retry1`,
      loud: true,
      retry: false,
      turn: false,
    });
    expect(parseHandoffMessageId(threadId, `handoff:${threadId}::loud`)).toBeNull();
    expect(parseHandoffMessageId(ThreadId.make("other"), handoffMessageId)).toBeNull();
    expect(parseHandoffMessageId(threadId, "message-1")).toBeNull();
    expect(parseHandoffMessageId(threadId, `handoff:${threadId}:`)).toBeNull();
  });
});

describe("parseHandoffWriteMessageId", () => {
  it("reads the source run of a write turn's id, and nothing else", () => {
    const ids = handoffWriteIds(threadId, runId);
    expect(ids).toEqual({
      commandId: `server:handoff-write:${threadId}:${runId}`,
      messageId: `handoff-write:${threadId}:${runId}`,
    });
    expect(parseHandoffWriteMessageId(threadId, ids.messageId)).toBe(runId);
    expect(parseHandoffWriteMessageId(threadId, `handoff-write:${threadId}:`)).toBeNull();
    expect(parseHandoffWriteMessageId(ThreadId.make("other"), ids.messageId)).toBeNull();
    expect(parseHandoffWriteMessageId(threadId, handoffMessageId)).toBeNull();
    expect(parseHandoffMessageId(threadId, ids.messageId)).toBeNull();
    // Loud: the suffix on the message id only, so the command id (the busy check's key) is the same.
    const loud = handoffWriteIds(threadId, runId, { loud: true });
    expect(loud).toEqual({
      commandId: ids.commandId,
      messageId: `${ids.messageId}${HANDOFF_LOUD_SUFFIX}`,
    });
    expect(parseHandoffWrite(threadId, loud.messageId)).toEqual({
      runId,
      loud: true,
      fallback: false,
      account: false,
      resend: false,
    });
    expect(parseHandoffWrite(threadId, ids.messageId)).toEqual({
      runId,
      loud: false,
      fallback: false,
      account: false,
      resend: false,
    });
    // The fallback follows its failure (any trigger but idle): before `:loud`, the same command id.
    const both = handoffWriteIds(threadId, runId, { loud: true, fallback: true });
    expect(both).toEqual({
      commandId: ids.commandId,
      messageId: `${ids.messageId}${HANDOFF_FALLBACK_SUFFIX}${HANDOFF_LOUD_SUFFIX}`,
    });
    expect(parseHandoffWrite(threadId, both.messageId)).toEqual({
      runId,
      loud: true,
      fallback: true,
      account: false,
      resend: false,
    });
    expect(
      parseHandoffWrite(threadId, handoffWriteIds(threadId, runId, { fallback: true }).messageId),
    ).toEqual({ runId, loud: false, fallback: true, account: false, resend: false });
    // Account reason: before `:fallback` and `:loud`, keeping the same command id.
    const accountAll = handoffWriteIds(threadId, runId, {
      loud: true,
      fallback: true,
      account: true,
      resend: false,
    });
    expect(accountAll).toEqual({
      commandId: ids.commandId,
      messageId: `${ids.messageId}${HANDOFF_ACCOUNT_SUFFIX}${HANDOFF_FALLBACK_SUFFIX}${HANDOFF_LOUD_SUFFIX}`,
    });
    expect(parseHandoffWrite(threadId, accountAll.messageId)).toEqual({
      runId,
      loud: true,
      fallback: true,
      account: true,
      resend: false,
    });
    expect(
      parseHandoffWrite(
        threadId,
        handoffWriteIds(threadId, runId, { fallback: true, account: true }).messageId,
      ),
    ).toEqual({ runId, loud: false, fallback: true, account: true, resend: false });
    // The send again after a restart: its own command id, its mark first, so the last marks read.
    const resend = handoffWriteIds(threadId, runId, { loud: true, fallback: true, resend: true });
    expect(resend).toEqual({
      commandId: `${ids.commandId}${HANDOFF_RESEND_MARK}`,
      messageId: `${ids.messageId}${HANDOFF_RESEND_MARK}${HANDOFF_FALLBACK_SUFFIX}${HANDOFF_LOUD_SUFFIX}`,
    });
    expect(parseHandoffWrite(threadId, resend.messageId)).toEqual({
      runId,
      loud: true,
      fallback: true,
      account: false,
      resend: true,
    });
    expect(parseHandoffWriteMessageId(threadId, loud.messageId)).toBe(runId);
    expect(parseHandoffWriteMessageId(threadId, accountAll.messageId)).toBe(runId);
    expect(
      parseHandoffWrite(threadId, `handoff-write:${threadId}:${HANDOFF_LOUD_SUFFIX}`),
    ).toBeNull();
    expect(
      parseHandoffWrite(
        threadId,
        `handoff-write:${threadId}:${HANDOFF_ACCOUNT_SUFFIX}${HANDOFF_FALLBACK_SUFFIX}`,
      ),
    ).toBeNull();
  });
});

describe("handoffBlockers", () => {
  it("is empty for a quiet thread", () => {
    expect(handoffBlockers(base)).toEqual([]);
  });

  it.each([
    ["run-active", { runs: [run({ status: "running", completedAt: null })] }],
    ["run-active", { runs: [run(), run({ id: RunId.make("run-2"), status: "queued" })] }],
    ["request-pending", { runtimeRequests: [{ status: "pending" }] }],
    [
      "child-result-waiting",
      {
        runs: [
          run({
            delegatedCompletion: {
              disposition: "open",
              nextGeneration: 2,
              delivery: { generation: 1, messageId: MessageId.make("due"), taskIds: [] },
            },
          }),
        ],
      },
    ],
    ["fork-or-merge", { contextTransfers: [{ status: "pending" }] }],
    [
      "background-work",
      {
        providerThreads: [
          {
            ...base.providerThreads[0]!,
            pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command", description: "tests" }],
          },
        ],
      },
    ],
    [
      "goal-active",
      { providerThreads: [{ ...base.providerThreads[0]!, goal: { status: "active" } }] },
    ],
  ] as ReadonlyArray<readonly [string, unknown]>)("names %s", (kind, patch) => {
    expect(kinds({ ...base, ...(patch as Partial<Records>) })).toEqual([kind]);
  });

  it("does not count a delivered child result that already landed, or another session's work", () => {
    const landed = {
      ...base,
      runs: [
        run({
          delegatedCompletion: {
            disposition: "open",
            nextGeneration: 2,
            delivery: { generation: 1, messageId: MessageId.make("message-1"), taskIds: [] },
          },
        }),
      ],
    };
    expect(kinds(landed)).toEqual([]);
    const otherSession = {
      ...base,
      providerThreads: [
        ...base.providerThreads,
        {
          ...base.providerThreads[0]!,
          id: ProviderThreadId.make("old-session"),
          pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command" }],
        },
      ],
    } as Records;
    expect(kinds(otherSession)).toEqual([]);
  });

  it("does not count a running T3 child, but counts the session's own sub-agent", () => {
    const item = (origin: "app_owned" | "provider_native") =>
      ({
        id: `item-${origin}`,
        runId,
        type: "subagent",
        origin,
        status: "running",
        subagentId: `node-${origin}`,
        prompt: "a child still running",
      }) as unknown as Records["turnItems"][number];
    expect(kinds({ ...base, turnItems: [item("app_owned")] })).toEqual([]);
    expect(kinds({ ...base, turnItems: [item("provider_native")] })).toEqual(["background-work"]);
  });
});

it("a working turn's size is stored at once from the full line on, not each ten seconds", () => {
  // Seen in a real run: two quick reads went from under the line past the compact point.
  const turn = base.providerTurns[0]!;
  const sized = (usedTokens: number) =>
    ({
      type: "provider_turn.updated",
      providerTurn: {
        ...turn,
        status: "running",
        tokenUsage: { ...turn.tokenUsage!, usedTokens, autoCompactThreshold: 367_000 },
      },
    }) as unknown as Parameters<ReturnType<typeof makeTurnUsageCheckpoints>["offer"]>[0];
  const sizes = makeTurnUsageCheckpoints();
  const held = (usedTokens: number) => sizes.offer(sized(usedTokens), 0, false).hold;
  expect([300_000, 346_999, 347_000, 357_000].map(held)).toEqual([false, true, false, false]);
});

describe("handoffDispatchDropped: the send's own check", () => {
  it("drops a handoff on any blocker, but not on one its size handoff goes past", () => {
    const command = { threadId, messageId: handoffMessageId };
    const landing = {
      ...base,
      runs: [
        run({
          delegatedCompletion: {
            disposition: "open",
            nextGeneration: 2,
            delivery: { generation: 1, messageId: MessageId.make("due"), taskIds: [] },
          },
        }),
      ],
    } as Records;
    expect(handoffDispatchDropped(command, landing)).toBe(true);
    expect(
      handoffDispatchDropped(
        command,
        landing,
        (blocker) => blocker.kind !== "child-result-waiting",
      ),
    ).toBe(false);
  });

  it("allows fallback after a restart-cancelled write turn and retry after a recovery-cancelled handoff", () => {
    const cancelledWrite = {
      ...base,
      runs: [
        run(),
        run({
          id: RunId.make("write-2"),
          ordinal: 2,
          userMessageId: MessageId.make(
            handoffWriteIds(threadId, runId, { fallback: true }).messageId,
          ),
          status: "cancelled",
          startedAt: at(),
          completedAt: at(),
        }),
      ],
    } as Records;
    expect(handoffDispatchDropped({ threadId, messageId: handoffMessageId }, cancelledWrite)).toBe(
      false,
    );
    const cancelledHandoff = {
      ...base,
      runs: [
        run(),
        run({
          id: RunId.make("handoff-2"),
          ordinal: 2,
          userMessageId: handoffMessageId,
          status: "cancelled",
          startedAt: at(),
          completedAt: at(),
        }),
      ],
    } as Records;
    expect(
      handoffDispatchDropped(
        { threadId, messageId: `${handoffMessageId}${HANDOFF_RETRY_SUFFIX}` },
        cancelledHandoff,
      ),
    ).toBe(false);
  });
});

describe("handoffThreadFacts", () => {
  it("reads the latest run's kind and the active session's last usage", () => {
    expect(handoffThreadFacts(base)).toMatchObject({
      threadAvailable: true,
      lastRun: { id: runId, kind: "turn", state: "completed" },
      usedTokens: 160_000,
    });
    const compacted = {
      ...base,
      messages: [{ ...base.messages[0]!, text: " /COMPACT " }],
    };
    expect(handoffThreadFacts(compacted).lastRun?.kind).toBe("compact");
    const handedOff = { ...base, runs: [run({ userMessageId: handoffMessageId })] };
    expect(handoffThreadFacts(handedOff).lastRun?.kind).toBe("handoff");
    // The fresh session's start size: its handoff run's first turn; later turns give the size.
    const attempt = RunAttemptId.make("attempt-handoff");
    const startTurn = { ...base.providerTurns[0]!, runAttemptId: attempt };
    const fresh = {
      ...base,
      runs: [run({ userMessageId: handoffMessageId, activeAttemptId: attempt })],
      providerTurns: [
        {
          ...startTurn,
          tokenUsage: {
            ...startTurn.tokenUsage!,
            usedTokens: 54_000,
            updatedAt: "2026-01-01T00:00:00.000Z",
          },
        },
        ...base.providerTurns,
      ],
    };
    expect(handoffThreadFacts(fresh)).toMatchObject({ usedTokens: 160_000, startTokens: 54_000 });
    expect(handoffThreadFacts(base).startTokens).toBeUndefined();
    const written = {
      ...base,
      runs: [run({ userMessageId: MessageId.make(handoffWriteIds(threadId, runId).messageId) })],
    };
    expect(handoffThreadFacts(written).lastRun?.kind).toBe("handoff-write");
    // A removed queued message leaves a cancelled run that never started: it is not the latest.
    const removed = {
      ...base,
      runs: [
        run(),
        run({ id: RunId.make("run-2"), ordinal: 2, status: "cancelled", startedAt: null }),
      ],
    };
    expect(handoffThreadFacts(removed).lastRun?.id).toBe(runId);
    const otherSession = {
      ...base,
      thread: { ...base.thread, activeProviderThreadId: ProviderThreadId.make("new-session") },
    };
    expect(handoffThreadFacts(otherSession).usedTokens).toBeUndefined();
    // Claude's compact point: the reported threshold, else 33K under the model's window.
    const usage = base.providerTurns[0]!.tokenUsage!;
    const withUsage = (tokenUsage: typeof usage) => ({
      ...base,
      providerTurns: [{ ...base.providerTurns[0]!, tokenUsage }],
    });
    expect(
      handoffThreadFacts(withUsage({ ...usage, autoCompactThreshold: 167_000 })).compactAtTokens,
    ).toBe(167_000);
    expect(
      handoffThreadFacts(
        withUsage({ ...usage, autoCompactThreshold: undefined, maxTokens: 200_000 }),
      ).compactAtTokens,
    ).toBe(167_000);
    expect(
      handoffThreadFacts(withUsage({ ...usage, autoCompactThreshold: undefined, maxTokens: null }))
        .compactAtTokens,
    ).toBeUndefined();
    const deleted = { ...base, thread: { ...base.thread, deletedAt: at() } };
    expect(handoffThreadFacts(deleted).threadAvailable).toBe(false);
    // Cross-machine move (`thread.handoff`): unavailable while pending/departing/departed, available once failed.
    for (const state of ["pending", "departing", "departed"] as const) {
      const moving = {
        ...base,
        thread: { ...base.thread, handoff: { state } as unknown as Records["thread"]["handoff"] },
      };
      expect(threadAvailable(moving.thread)).toBe(false);
      expect(handoffThreadFacts(moving).threadAvailable).toBe(false);
      expect(handoffDispatchDropped({ threadId, messageId: handoffMessageId }, moving)).toBe(true);
    }
    const moveFailed = {
      ...base,
      thread: {
        ...base.thread,
        handoff: { state: "failed" } as unknown as Records["thread"]["handoff"],
      },
    };
    expect(threadAvailable(moveFailed.thread)).toBe(true);
    expect(handoffThreadFacts(moveFailed).threadAvailable).toBe(true);
    expect(handoffDispatchDropped({ threadId, messageId: handoffMessageId }, moveFailed)).toBe(
      false,
    );
  });
});

describe("runUnderWay and recordsAtRunEnd (the clean pause's turn)", () => {
  const running = run({ status: "running", completedAt: null });
  const queued = run({ id: RunId.make("run-2"), ordinal: 2, status: "queued", startedAt: null });

  it("a queued follow-up: latestStartedRun and runUnderWay exclude queued runs", () => {
    expect(latestStartedRun([running, queued])?.id).toBe(runId);
    expect(latestStartedRun([run(), queued])?.id).toBe(runId);
    expect(latestStartedRun([queued])).toBeUndefined();
    expect(runUnderWay([running, queued])?.id).toBe(runId);
    expect(runUnderWay([run(), queued])?.id).toBe(runId);
  });

  it("drops only that run's activity: a queued follow-up still blocks, but is not lastRun", () => {
    expect(kinds(recordsAtRunEnd({ ...base, runs: [running] }, runId))).toEqual([]);
    const withQueued = recordsAtRunEnd({ ...base, runs: [running, queued] }, runId);
    expect(kinds(withQueued)).toEqual(["run-active"]);
    expect(handoffThreadFacts(withQueued).lastRun?.id).toBe(runId);
    expect(
      handoffThreadFacts(recordsAtRunEnd({ ...base, runs: [running] }, runId)).lastRun,
    ).toMatchObject({ id: runId, state: "completed" });
  });
});

describe("handoffRecordMessageIds", () => {
  it("selects only messages needed by latest started/active runs, queued runs, and open child deliveries", () => {
    const oldRun = run({
      id: RunId.make("run-old"),
      ordinal: 1,
      userMessageId: MessageId.make("msg-old"),
      delegatedCompletion: {
        disposition: "disposed",
        nextGeneration: 2,
        delivery: { generation: 1, messageId: MessageId.make("msg-closed-child"), taskIds: [] },
      },
    });
    const openChildRun = run({
      id: RunId.make("run-open-child"),
      ordinal: 2,
      userMessageId: MessageId.make("msg-open-child-owner"),
      delegatedCompletion: {
        disposition: "open",
        nextGeneration: 2,
        delivery: { generation: 1, messageId: MessageId.make("msg-open-child"), taskIds: [] },
      },
    });
    const latestRun = run({
      id: RunId.make("run-latest"),
      ordinal: 3,
      userMessageId: MessageId.make("msg-latest"),
    });
    const queuedRun = run({
      id: RunId.make("run-queued"),
      ordinal: 4,
      status: "queued",
      startedAt: null,
      completedAt: null,
      userMessageId: MessageId.make("msg-queued"),
    });
    expect(handoffRecordMessageIds([oldRun, openChildRun, latestRun, queuedRun])).toEqual([
      "msg-latest",
      "msg-open-child",
      "msg-queued",
    ]);
    expect(handoffRecordMessageIds([])).toEqual([]);
  });
});

describe("handoffMessageText", () => {
  const child = (patch: Record<string, unknown>) => ({
    id: "task-1",
    origin: "app_owned",
    status: "running",
    title: "Build the thing",
    prompt: "Build the thing in full",
    childThreadId: "child-thread",
    ...patch,
  });
  type Input = Parameters<typeof handoffMessageText>[0];
  const text = (
    records: Partial<Records>,
    effort?: string,
    waits?: Input["waits"],
    scheduledTasks?: Input["scheduledTasks"],
  ) =>
    handoffMessageText({
      waits,
      scheduledTasks,
      records: { ...base, ...records },
      sourceRunId: runId,
      number: 2,
      nowIso: "2026-11-15T12:00:00.000Z",
      modelSelection:
        effort === undefined
          ? modelSelection
          : { ...modelSelection, options: [{ id: "reasoningEffort", value: effort }] },
    });

  it("fits large lists around whole notes and points back to notes too large to send", () => {
    const notes = "important ".repeat(9_000) + "last instruction";
    const input: Input = {
      records: {
        ...base,
        subagents: Array.from({ length: 2500 }, (_, id) =>
          child({ id: String(id) }),
        ) as unknown as Records["subagents"],
        thread: {
          ...base.thread,
          pullRequests: [
            ...Array.from({ length: 1100 }, (_, number) => ({
              number,
              url: "finished",
              snapshot: { state: number % 2 ? "merged" : "closed" },
            })),
            { number: 1101, url: "active", snapshot: { state: "open" } },
            { number: 1102, url: "unknown", snapshot: null },
          ],
        } as unknown as Records["thread"],
      },
      sourceRunId: runId,
      number: 1,
      nowIso: "2026-11-15T12:00:00.000Z",
      modelSelection,
      agent: { ok: true, text: notes },
      fenceToken: () => "unique-token",
    };
    const message = handoffMessageText(input);
    expect(expandAssistantCitationsForProvider(message).length).toBeLessThan(
      PROVIDER_SEND_TURN_MAX_INPUT_CHARS,
    );
    expect(message).toContain(notes);
    expect(message).toContain("1100 merged/closed PRs");
    expect(message).toContain("#1101 active");
    expect(message).not.toContain("#1102 unknown");
    expect(message).toMatch(/\+\d+ more.*task_list/);
    expect(handoffMessageText(input)).toBe(message);
    const huge = handoffMessageText({ ...input, agent: { ok: true, text: notes.repeat(2) } });
    expect(huge).toContain(HANDOFF_NOTES_IN_THREAD);
    expect(huge.length).toBeLessThan(PROVIDER_SEND_TURN_MAX_INPUT_CHARS);
  });

  it("lists open T3 children, waits, watched PRs and the effort; says no source wrote one", () => {
    const message = text(
      {
        subagents: [
          child({}),
          child({ id: "task-2", status: "waiting", title: null, prompt: "Answer me" }),
          child({ id: "task-3", status: "completed", title: "Done already" }),
          child({ id: "task-4", origin: "provider_native", title: "Native helper" }),
        ] as unknown as Records["subagents"],
        thread: {
          ...base.thread,
          pullRequests: [
            { number: 7, url: "https://example.test/pull/7", watch: { failedChecks: ["lint"] } },
            {
              number: 8,
              url: "https://example.test/pull/8",
              watch: { failedChecks: [], passed: true },
            },
            {
              number: 9,
              url: "https://example.test/pull/9",
              snapshot: {
                state: "open",
                isDraft: true,
                checksState: "failing",
                syncedAt: "2026-11-15T11:00:00.000Z",
              },
            },
          ],
        } as unknown as Records["thread"],
      },
      "xhigh",
      [{ waitId: "wait-1", kind: "pr", target: "#7", state: "waiting" }],
    );
    expect(message).toContain("Open waits (their wakes arrive here):\n- wait-1: pr #7 (waiting)");
    expect(message).toContain(`[T3 handoff 2] Thread ${threadId}, made from run ${runId}`);
    expect(message).toContain("effort xhigh");
    expect(message).toContain("- Build the thing (task task-1, thread child-thread, running)");
    expect(message).toContain(
      "- Answer me (task task-2, thread child-thread, waits for an approval",
    );
    expect(message).not.toContain("Done already");
    expect(message).not.toContain("Native helper");
    expect(message).toContain("- #7 https://example.test/pull/7: checks failed (lint)");
    expect(message).toContain("- #8 https://example.test/pull/8: checks passed");
    expect(message).toContain(
      "Linked PRs not watched (no wake comes here for them):\n- #9 https://example.test/pull/9 (open, draft, checks failing, read 2026-11-15T11:00:00.000Z)",
    );
    expect(message).toContain("No handoff source is set,");
  });

  it("leaves all queued text to its own turn, excluding the handoff itself", () => {
    const queued = { ...base.runs[0]!, status: "queued" as const };
    const next = MessageId.make("next");
    const held = MessageId.make("held");
    const waiting = queuedSenders(
      {
        runs: [
          queued,
          { ...queued, id: RunId.make("next"), userMessageId: next },
          { ...queued, id: RunId.make("held"), userMessageId: held, queueHeld: true },
        ],
        messages: [
          { ...base.messages[0]!, id: next, text: "Send once" },
          { ...base.messages[0]!, id: held, text: "/compact" },
        ],
      },
      queued,
    );
    expect(waiting).toEqual(["the person", "the person"]);
    const message = handoffMessageText({
      records: base,
      sourceRunId: runId,
      number: 1,
      nowIso: "2026-11-15T12:00:00.000Z",
      modelSelection,
      queuedSenders: waiting,
    });
    expect(message.endsWith(handoffNewerRules(2))).toBe(true);
    expect(message).not.toContain("Send once");
    expect(message).not.toContain("/compact");
  });

  it("says none when there are no children or watched PRs", () => {
    const message = text({});
    expect(message).toContain("Open child tasks: none.");
    expect(message).toContain("Watched PRs: none.");
    expect(message).toContain("no effort set (warning)");
  });

  // A wake the rules name but part 1 leaves out makes the new session set a second one.
  it.each([
    ["unread", undefined, undefined],
    ["none", [], []],
    ["off", "off" as const, []],
  ] as const)("has a line for every wake kind the rules name (%s)", (_case, waits, scheduled) => {
    const lines = {
      "child task": "Open child tasks",
      wait: "Open waits",
      "watched PR": "Watched PRs",
      "scheduled task": "Scheduled tasks",
    };
    const facts = text({}, undefined, waits, scheduled).split("\n\n")[0]!;
    for (const [kind, line] of Object.entries(lines)) {
      expect(HANDOFF_RULES).toContain(kind);
      expect(facts).toMatch(new RegExp(`^${line}`, "mu"));
    }
  });

  it("lists the thread's scheduled tasks, and says what to check when a list is unread", () => {
    const task = (patch: Partial<ScheduledTask>) =>
      ({
        id: "task-a",
        title: "Nightly check",
        enabled: true,
        threadId,
        threadMode: "continue",
        schedule: { type: "interval", everyMs: 1_800_000 },
        nextRunAt: "2026-11-15T12:30:00.000Z",
        ...patch,
      }) as ScheduledTask;
    const runAt = "2026-11-15T13:00:00.000Z";
    const once = (patch: Partial<ScheduledTask>) =>
      task({
        title: "Look once",
        schedule: { type: "once", runAt },
        nextRunAt: null,
        lastRunStatus: "succeeded",
        ...patch,
      });
    const bound = threadScheduledTasks(
      [
        task({}),
        task({ id: ScheduledTaskId.make("task-off"), enabled: false }),
        task({ id: ScheduledTaskId.make("task-other"), threadId: "other-thread" as ThreadId }),
        task({ id: ScheduledTaskId.make("task-new"), threadMode: "new_thread" }),
        once({ id: ScheduledTaskId.make("task-spent") }),
        once({ id: ScheduledTaskId.make("task-queued"), lastRunQueued: true }),
        once({ id: ScheduledTaskId.make("task-failed"), lastRunStatus: "failed" }),
        once({
          id: ScheduledTaskId.make("task-later"),
          lastRunStatus: "never",
          nextRunAt: runAt,
        }),
      ],
      threadId,
    );
    // A one-time task whose run was read brings nothing back; one still queued or failed is open.
    expect(bound.map((each) => each.id)).toEqual([
      "task-a",
      "task-queued",
      "task-failed",
      "task-later",
    ]);
    expect(text({}, undefined, [], bound)).toContain(
      "Scheduled tasks for this thread (their runs arrive here):\n- task-a Nightly check: every 30 min, next run 2026-11-15T12:30:00.000Z",
    );
    expect(text({}, undefined, [], bound)).toMatch(/^- task-later Look once: once at \S+Z$/mu);
    const unread = text({});
    expect(unread).toContain("Open waits: unread; check wait_list before setting one.");
    expect(unread).toContain(
      "Scheduled tasks: unread; check list_scheduled_tasks before setting one.",
    );
    expect(text({}, undefined, "off")).toContain("Open waits: off");
  });

  it("names what a size handoff went past: background work ended, a child result still landing", () => {
    const message = handoffMessageText({
      records: base,
      sourceRunId: runId,
      number: 2,
      nowIso: "2026-11-15T12:00:00.000Z",
      modelSelection,
      passed: [{ kind: "background-work", detail: "Monitor CI" }, { kind: "child-result-waiting" }],
    });
    expect(message).toContain(
      "No longer waited for: background work Monitor CI. It belonged to the old session, which has ended, and will not report here: check what it got done, and start it again if it is still needed.",
    );
    expect(message).toContain(
      "Not waited for: a child result still landing; it arrives in this thread.",
    );
  });
});

describe("a thread's read of its own handoff message (#2849)", () => {
  const oldRunId = RunId.make("run-old");
  const row = (forRun: RunId, position: number, text: string) => {
    const item = turnItem(forRun, 1, {
      type: "user_message",
      messageId: `handoff:${threadId}:source-of-${forRun}`,
      text,
    });
    return {
      position,
      visibility: "local" as const,
      sourceThreadId: threadId,
      sourceItemId: item.id,
      item,
    };
  };
  const items = [
    row(oldRunId, 1, "[T3 handoff 1] old facts"),
    row(runId, 2, "[T3 handoff 2] facts"),
  ];
  const threads = OwnHandoffRead.withoutOwnHandoff({
    getTimelinePage: () =>
      Effect.succeed({ items, totalItems: 2, hasMore: false, hasEarlier: false }),
    getThreadRecords: () =>
      Effect.succeed({
        ...base,
        runs: [
          run({ id: oldRunId, providerThreadId: ProviderThreadId.make("old-session") }),
          run(),
        ],
      }),
  } as unknown as ThreadManagementService["Service"]);
  const read = (caller: string, itemId?: (typeof items)[number]["sourceItemId"]) =>
    Effect.gen(function* () {
      const page = yield* threads.getTimelinePage(threadId, {
        limit: 10,
        view: "messages",
        ...(itemId === undefined ? {} : { itemId }),
      });
      return page.items.map(({ item }) => (item.type === "user_message" ? item.text : ""));
    }).pipe(
      Effect.provideService(McpInvocationContext.McpInvocationContext, {
        thread: { threadId: ThreadId.make(caller) },
      } as McpInvocationContext.McpInvocationScope),
    );
  const whole = items.map(({ item }) => (item.type === "user_message" ? item.text : ""));

  it.effect("leaves out only the text this session started from, and gives it when asked", () =>
    Effect.gen(function* () {
      const own = yield* read(threadId);
      expect(own[0]).toBe(whole[0]);
      expect(own[1]).toMatch(/^\[The handoff message this session started from \(20 characters\)/u);
      expect(yield* read(threadId, items[1]!.sourceItemId)).toEqual(whole);
      expect(yield* read("another-thread")).toEqual(whole);
    }),
  );
});
