import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  OrchestratorMcpThreadReadResult,
  ProjectId,
  ProviderInstanceId,
  RunId,
  ThreadId,
  TurnItemId,
  type OrchestratorMcpThreadRun,
  type OrchestratorMcpThreadTimelineItem,
} from "@t3tools/contracts";
import * as NetService from "@t3tools/shared/Net";
import * as ConfigProvider from "effect/ConfigProvider";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as TestConsole from "effect/testing/TestConsole";
import { Command } from "effect/cli";

import {
  makePersistedServerRuntimeState,
  persistServerRuntimeState,
} from "../serverRuntimeState.ts";
import * as ForkTimeline from "./forkThreadTimeline.ts";
import {
  threadCommand,
  ThreadToolSessionConnector,
  type ThreadTools,
  waitForRun,
} from "./thread.ts";

const threadId = ThreadId.make("thread-large");
const parentThreadId = ThreadId.make("thread-parent");
const projectId = ProjectId.make("project-1");

const providerInstanceId = ProviderInstanceId.make("codex");

const derivedRunId = (id: ThreadId, ordinal: number) =>
  RunId.make(`run:thread:${id}:ordinal:${ordinal}`);

const isoAtSeconds = (seconds: number) =>
  DateTime.formatIso(DateTime.makeUnsafe(Date.UTC(2026, 0, 1, 0, 0, seconds)));

interface MockItem {
  readonly position: number;
  readonly visibility?: "local" | "inherited" | "synthetic";
  readonly sourceThreadId?: ThreadId;
  readonly itemId: TurnItemId;
  readonly runId: RunId | null;
  readonly type: string;
  readonly status?: "running" | "completed" | "failed" | "cancelled";
  readonly text: string | null;
  readonly updatedAt: string;
}

interface MockTimelineServer {
  readonly tools: ThreadTools;
  readonly sessionCall: (
    tool: string,
    args: Readonly<Record<string, unknown>>,
  ) => Effect.Effect<{ readonly structuredContent: unknown }>;
  readonly reads: Array<Readonly<Record<string, unknown>>>;
}

const makeTimelineServer = (input: {
  readonly items: ReadonlyArray<MockItem>;
  readonly runs: ReadonlyArray<OrchestratorMcpThreadRun>;
  readonly status?: "completed" | "failed" | "cancelled" | "interrupted" | "rolled_back" | "idle";
  readonly pageSize?: number;
  readonly omitEarlierPosition?: boolean;
}): MockTimelineServer => {
  const reads: Array<Readonly<Record<string, unknown>>> = [];
  const pageCap = input.pageSize ?? 20;
  const latestRun = input.runs.at(-1) ?? null;

  const toTimelineItem = (
    raw: MockItem,
    maxChars: number,
    textOffset: number,
  ): OrchestratorMcpThreadTimelineItem => {
    const full = raw.text;
    const slice = full === null ? null : full.slice(textOffset, textOffset + maxChars);
    const truncated = full !== null && textOffset + maxChars < full.length;
    return {
      position: raw.position,
      visibility: raw.visibility ?? "local",
      sourceThreadId: raw.sourceThreadId ?? threadId,
      itemId: raw.itemId,
      runId: raw.runId,
      messageId: null,
      createdBy: raw.type === "user_message" ? "user" : "agent",
      creationSource: "web",
      type: raw.type,
      status: raw.status ?? "completed",
      title: null,
      text: slice,
      textTruncated: truncated,
      nextTextOffset: truncated ? textOffset + maxChars : null,
      updatedAt: raw.updatedAt,
    };
  };

  const buildResult = (
    args: Readonly<Record<string, unknown>>,
  ): OrchestratorMcpThreadReadResult => {
    reads.push(args);
    const view = args.view === "activity" ? "activity" : "messages";
    const maxChars = typeof args.maxCharsPerItem === "number" ? args.maxCharsPerItem : 20_000;
    const limit = Math.min(typeof args.limit === "number" ? args.limit : 100, pageCap);
    const runLimit = typeof args.runLimit === "number" ? args.runLimit : 1;
    const textOffset = typeof args.textOffset === "number" ? args.textOffset : 0;
    const recentRuns = input.runs.toReversed().slice(0, runLimit);
    const thread = {
      threadId,
      projectId,
      title: "Large thread",
      createdBy: "user" as const,
      creationSource: "web" as const,
      status: input.status ?? latestRun?.status ?? "idle",
      latestRunId: latestRun?.runId ?? null,
      activeRunId: null,
      providerInstanceId,
      model: "test",
      runtimeMode: "full-access" as const,
      interactionMode: "default" as const,
      linkedPullRequest: null,
      titleRegeneration: null,
      branch: null,
      worktreePath: null,
      parentThreadId: null,
      relationshipToParent: null,
      runCount: input.runs.length,
      itemCount: input.items.length,
      pendingRequestCount: 0,
      archived: false,
      settled: false,
      settledAt: null,
      snoozed: false,
      snoozedUntil: null,
      createdAt: isoAtSeconds(0),
      updatedAt: isoAtSeconds(input.items.length),
    };

    if (typeof args.itemId === "string") {
      const found = input.items.find((candidate) => candidate.itemId === args.itemId);
      const items = found === undefined ? [] : [toTimelineItem(found, maxChars, textOffset)];
      return {
        thread,
        recentRuns,
        items,
        nextPosition: items.at(-1)?.position ?? null,
        hasMore: false,
      };
    }

    const inView = input.items.filter(
      (item) =>
        view === "activity" ||
        item.type === "user_message" ||
        item.type === "assistant_message" ||
        item.type === "proposed_plan",
    );

    if (input.omitEarlierPosition || typeof args.afterPosition === "number") {
      const after = typeof args.afterPosition === "number" ? args.afterPosition : -1;
      const matching = inView.filter((item) => item.position > after);
      const selected = matching.slice(0, limit);
      const items = selected.map((item) => toTimelineItem(item, maxChars, 0));
      return {
        thread,
        recentRuns,
        items,
        nextPosition: items.at(-1)?.position ?? null,
        hasMore: matching.length > selected.length,
      };
    }

    const before =
      typeof args.beforePosition === "number" ? args.beforePosition : Number.POSITIVE_INFINITY;
    const matching = inView.filter((item) => item.position < before);
    const start = Math.max(0, matching.length - limit);
    const selected = matching.slice(start);
    const items = selected.map((item) => toTimelineItem(item, maxChars, 0));
    const hasEarlier = start > 0;
    const hasMore = (inView.at(-1)?.position ?? -1) >= before;
    return {
      thread,
      recentRuns,
      items,
      nextPosition: items.at(-1)?.position ?? null,
      hasMore,
      ...(hasEarlier && items[0] !== undefined ? { earlierPosition: items[0].position } : {}),
    };
  };

  const sessionCall: MockTimelineServer["sessionCall"] = (tool, args) =>
    tool === "t3_thread_read"
      ? Effect.succeed({ structuredContent: buildResult(args) })
      : Effect.die(`unexpected ${tool} call`);

  const call = ((tool: string, args: Readonly<Record<string, unknown>>) =>
    tool === "t3_thread_read"
      ? Effect.succeed(buildResult(args))
      : Effect.die(`unexpected ${tool} call`)) as ThreadTools["call"];

  return { tools: { call }, sessionCall, reads };
};

const makeRun = (
  ordinal: number,
  status: OrchestratorMcpThreadRun["status"],
  requestedAtSec: number,
  runId = derivedRunId(threadId, ordinal),
): OrchestratorMcpThreadRun => ({
  runId,
  ordinal,
  status,
  providerInstanceId,
  model: "test",
  requestedAt: isoAtSeconds(requestedAtSec),
  startedAt: isoAtSeconds(requestedAtSec),
  completedAt: isoAtSeconds(requestedAtSec + 5),
});

const readFullTextHelper = (
  tools: ThreadTools,
  targetThreadId: ThreadId,
  item: OrchestratorMcpThreadTimelineItem,
) =>
  Effect.gen(function* () {
    let text = item.text ?? "";
    let nextTextOffset = item.textTruncated ? (item.nextTextOffset ?? null) : null;
    while (nextTextOffset !== null) {
      const page = yield* tools.call(
        "t3_thread_read",
        {
          threadId: targetThreadId,
          itemId: item.itemId,
          textOffset: nextTextOffset,
          runLimit: 1,
          maxCharsPerItem: 20_000,
        },
        OrchestratorMcpThreadReadResult,
      );
      const chunk = page.items.find((candidate) => candidate.itemId === item.itemId);
      if (chunk === undefined) break;
      text += chunk.text ?? "";
      nextTextOffset = chunk.textTruncated ? (chunk.nextTextOffset ?? null) : null;
    }
    return text;
  });

const buildLargeHistory = (runCount: number, itemsPerRun: number) => {
  const runs: Array<OrchestratorMcpThreadRun> = [];
  const items: Array<MockItem> = [];
  let position = 0;
  for (let ordinal = 1; ordinal <= runCount; ordinal++) {
    const startSec = ordinal * 100;
    const runId = derivedRunId(threadId, ordinal);
    runs.push(makeRun(ordinal, "completed", startSec, runId));
    items.push({
      position,
      itemId: TurnItemId.make(`item-${position}`),
      runId,
      type: "user_message",
      text: `Prompt ${ordinal}`,
      updatedAt: isoAtSeconds(startSec),
    });
    position++;
    for (let step = 0; step < itemsPerRun - 2; step++) {
      items.push({
        position,
        itemId: TurnItemId.make(`item-${position}`),
        runId,
        type: "tool_call",
        text: "x".repeat(4_000),
        updatedAt: isoAtSeconds(startSec + step + 1),
      });
      position++;
    }
    items.push({
      position,
      itemId: TurnItemId.make(`item-${position}`),
      runId,
      type: "assistant_message",
      text: `Reply ${ordinal}`,
      updatedAt: isoAtSeconds(startSec + itemsPerRun),
    });
    position++;
  }
  return { runs, items };
};

it.effect(
  "thread show finds the latest failed run's truncated error near the end in O(1) reads",
  () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-thread-show-failed-" });
      yield* persistServerRuntimeState({
        path: path.join(baseDir, "userdata", "server-runtime.json"),
        state: yield* makePersistedServerRuntimeState({
          config: { host: "127.0.0.1", devUrl: undefined },
          port: 3_773,
        }),
      });

      const { runs, items } = buildLargeHistory(50, 20);
      const failedOrdinal = 51;
      const failedRunId = derivedRunId(threadId, failedOrdinal);
      const failedStart = failedOrdinal * 100;
      const fullError = `Failure header: ${"detail-".repeat(200)}end`;
      runs.push(makeRun(failedOrdinal, "failed", failedStart, failedRunId));
      items.push(
        {
          position: items.length,
          itemId: TurnItemId.make(`item-${items.length}`),
          runId: failedRunId,
          type: "user_message",
          text: "Run final step",
          updatedAt: isoAtSeconds(failedStart),
        },
        {
          position: items.length + 1,
          itemId: TurnItemId.make(`item-${items.length + 1}`),
          runId: failedRunId,
          type: "error",
          status: "failed",
          text: fullError,
          updatedAt: isoAtSeconds(failedStart + 2),
        },
      );

      const server = makeTimelineServer({ items, runs, status: "failed", pageSize: 15 });
      yield* Command.runWith(threadCommand, { version: "0.0.0" })([
        "show",
        threadId,
        "--messages",
        "2",
        "--json",
        "--base-dir",
        baseDir,
      ]).pipe(
        Effect.provideService(ThreadToolSessionConnector, () =>
          Effect.succeed({ call: server.sessionCall }),
        ),
      );

      const printed = JSON.parse(String((yield* TestConsole.logLines).at(-1))) as {
        readonly error: string | null;
      };
      assert.strictEqual(printed.error, fullError);

      const activityReads = server.reads.filter((args) => args.view === "activity");
      assert.lengthOf(activityReads, 1);
      assert.isUndefined(activityReads[0]?.afterPosition);
      assert.isAtMost(Number(activityReads[0]?.maxCharsPerItem), 500);
      const itemTextReads = server.reads.filter((args) => typeof args.itemId === "string");
      assert.lengthOf(itemTextReads, 1);
    }).pipe(
      Effect.scoped,
      Effect.provide(
        Layer.mergeAll(
          NodeServices.layer,
          NodeCrypto.layer,
          NetService.layer,
          ConfigProvider.layer(ConfigProvider.fromEnv({ env: { T3CODE_PORT: "3773" } })),
        ),
      ),
    ),
);

it.effect("stops immediately for an error-less cancelled run without scanning older runs", () =>
  Effect.gen(function* () {
    const { runs, items } = buildLargeHistory(50, 20);
    const cancelledOrdinal = 51;
    const cancelledRunId = derivedRunId(threadId, cancelledOrdinal);
    const cancelledStart = cancelledOrdinal * 100;
    runs.push(makeRun(cancelledOrdinal, "cancelled", cancelledStart, cancelledRunId));
    items.push({
      position: items.length,
      itemId: TurnItemId.make(`item-${items.length}`),
      runId: cancelledRunId,
      type: "tool_call",
      text: "in flight",
      updatedAt: isoAtSeconds(cancelledStart + 1),
    });

    const server = makeTimelineServer({ items, runs, status: "cancelled", pageSize: 15 });
    const result = yield* ForkTimeline.runResultText(
      server.tools,
      threadId,
      cancelledRunId,
      "error",
      readFullTextHelper,
    );

    assert.isNull(result);
    assert.lengthOf(server.reads, 1);
  }),
);

it.effect("stops within two pages when older runs share the same timestamp", () =>
  Effect.gen(function* () {
    const { runs, items } = buildLargeHistory(40, 20);
    const sameTime = isoAtSeconds(1_000);
    const flatItems = items.map((item) => ({ ...item, updatedAt: sameTime }));
    const interruptedOrdinal = 41;
    const interruptedRunId = derivedRunId(threadId, interruptedOrdinal);
    const flatRuns = [
      ...runs.map((run) => ({ ...run, requestedAt: sameTime })),
      makeRun(interruptedOrdinal, "interrupted", 1_000, interruptedRunId),
    ];
    flatItems.push({
      position: flatItems.length,
      itemId: TurnItemId.make(`item-${flatItems.length}`),
      runId: interruptedRunId,
      type: "tool_call",
      text: "partial work",
      updatedAt: sameTime,
    });

    const server = makeTimelineServer({
      items: flatItems,
      runs: flatRuns,
      status: "interrupted",
      pageSize: 15,
    });
    const result = yield* ForkTimeline.runResultText(
      server.tools,
      threadId,
      interruptedRunId,
      "error",
      readFullTextHelper,
    );

    assert.isNull(result);
    assert.isAtMost(server.reads.length, 2);
  }),
);

it.effect("does not stop early on a stray late item from an earlier run at the page boundary", () =>
  Effect.gen(function* () {
    const { runs, items } = buildLargeHistory(10, 10);
    const priorRunId = derivedRunId(threadId, 10);
    const targetOrdinal = 11;
    const targetRunId = derivedRunId(threadId, targetOrdinal);
    const targetStart = targetOrdinal * 100;
    runs.push(makeRun(targetOrdinal, "failed", targetStart, targetRunId));

    items.push({
      position: items.length,
      itemId: TurnItemId.make(`item-${items.length}`),
      runId: targetRunId,
      type: "error",
      status: "failed",
      text: "target failure",
      updatedAt: isoAtSeconds(targetStart + 1),
    });
    // Late background completion attributed to run 10 lands right on the page boundary.
    items.push({
      position: items.length,
      itemId: TurnItemId.make(`item-${items.length}`),
      runId: priorRunId,
      type: "tool_call",
      text: "late background notice",
      updatedAt: isoAtSeconds(targetStart + 2),
    });
    for (let step = 0; step < 4; step++) {
      items.push({
        position: items.length,
        itemId: TurnItemId.make(`item-${items.length}`),
        runId: targetRunId,
        type: "tool_call",
        text: `cleanup ${step}`,
        updatedAt: isoAtSeconds(targetStart + 3 + step),
      });
    }

    const server = makeTimelineServer({ items, runs, status: "failed", pageSize: 5 });
    const result = yield* ForkTimeline.runResultText(
      server.tools,
      threadId,
      targetRunId,
      "error",
      readFullTextHelper,
    );

    assert.strictEqual(result, "target failure");
    assert.lengthOf(server.reads, 2);
  }),
);

it.effect("treats inherited history from a higher-ordinal parent run as strictly older", () =>
  Effect.gen(function* () {
    const items: Array<MockItem> = [];
    for (let index = 0; index < 300; index++) {
      items.push({
        position: index,
        visibility: "inherited",
        sourceThreadId: parentThreadId,
        itemId: TurnItemId.make(`parent-${index}`),
        runId: derivedRunId(parentThreadId, 50),
        type: "tool_call",
        text: "parent history",
        updatedAt: isoAtSeconds(index),
      });
    }
    const childRunId = derivedRunId(threadId, 1);
    const runs = [makeRun(1, "cancelled", 500, childRunId)];
    items.push({
      position: items.length,
      visibility: "local",
      sourceThreadId: threadId,
      itemId: TurnItemId.make("child-0"),
      runId: childRunId,
      type: "user_message",
      text: "child prompt",
      updatedAt: isoAtSeconds(500),
    });

    const server = makeTimelineServer({ items, runs, status: "cancelled", pageSize: 15 });
    const result = yield* ForkTimeline.runResultText(
      server.tools,
      threadId,
      childRunId,
      "error",
      readFullTextHelper,
    );

    assert.isNull(result);
    assert.lengthOf(server.reads, 1);
  }),
);

it.effect("handles empty threads and legacy runIds without ordinal suffixes safely", () =>
  Effect.gen(function* () {
    const emptyServer = makeTimelineServer({ items: [], runs: [] });
    const emptyResult = yield* ForkTimeline.runResultText(
      emptyServer.tools,
      threadId,
      RunId.make("legacy-run"),
      "error",
      readFullTextHelper,
    );
    assert.isNull(emptyResult);
    assert.lengthOf(emptyServer.reads, 1);

    const legacyItems: Array<MockItem> = [];
    for (let index = 0; index < 80; index++) {
      legacyItems.push({
        position: index,
        itemId: TurnItemId.make(`old-${index}`),
        runId: RunId.make(`legacy-old-${Math.floor(index / 10)}`),
        type: "tool_call",
        text: "old",
        updatedAt: isoAtSeconds(index),
      });
    }
    const targetLegacy = RunId.make("legacy-target");
    legacyItems.push({
      position: legacyItems.length,
      itemId: TurnItemId.make("target-step"),
      runId: targetLegacy,
      type: "tool_call",
      text: "no error",
      updatedAt: isoAtSeconds(100),
    });

    // Omit recentRuns to exercise the un-anchored legacy fallback path.
    const legacyServer = makeTimelineServer({ items: legacyItems, runs: [], pageSize: 10 });
    const legacyResult = yield* ForkTimeline.runResultText(
      legacyServer.tools,
      threadId,
      targetLegacy,
      "error",
      readFullTextHelper,
    );
    assert.isNull(legacyResult);
    assert.isAtMost(legacyServer.reads.length, 2);
  }),
);

it.effect(
  "skips withdrawn assistant drafts and returns undefined on forward-only legacy peers",
  () =>
    Effect.gen(function* () {
      const targetRunId = derivedRunId(threadId, 2);
      const runs = [makeRun(1, "completed", 10), makeRun(2, "completed", 50, targetRunId)];
      const items: Array<MockItem> = [
        {
          position: 0,
          itemId: TurnItemId.make("msg-1"),
          runId: targetRunId,
          type: "assistant_message",
          status: "completed",
          text: "Final answer",
          updatedAt: isoAtSeconds(51),
        },
        {
          position: 1,
          itemId: TurnItemId.make("msg-2"),
          runId: targetRunId,
          type: "assistant_message",
          status: "cancelled",
          text: "",
          updatedAt: isoAtSeconds(52),
        },
      ];
      const server = makeTimelineServer({ items, runs, status: "completed", pageSize: 10 });
      const reply = yield* ForkTimeline.runResultText(
        server.tools,
        threadId,
        targetRunId,
        "assistant_message",
        readFullTextHelper,
      );
      assert.strictEqual(reply, "Final answer");

      const forwardOnlyServer = makeTimelineServer({
        items: buildLargeHistory(10, 5).items,
        runs: buildLargeHistory(10, 5).runs,
        pageSize: 5,
        omitEarlierPosition: true,
      });
      const fallback = yield* ForkTimeline.runResultText(
        forwardOnlyServer.tools,
        threadId,
        derivedRunId(threadId, 10),
        "assistant_message",
        readFullTextHelper,
      );
      assert.isUndefined(fallback);
    }),
);

it.effect("runsAfterSent scans newest-first and still catches queued user messages", () =>
  Effect.gen(function* () {
    const { runs, items } = buildLargeHistory(50, 10);
    const own = runs.at(-1)!;
    const wakeOrdinal = 51;
    const wakeRun = makeRun(wakeOrdinal, "completed", wakeOrdinal * 100);
    const allRuns = [...runs, wakeRun];
    items.push({
      position: items.length,
      itemId: TurnItemId.make(`item-${items.length}`),
      runId: wakeRun.runId,
      type: "assistant_message",
      text: "Wake reply without user message",
      updatedAt: isoAtSeconds(wakeOrdinal * 100 + 2),
    });

    const wakeServer = makeTimelineServer({ items, runs: allRuns, pageSize: 15 });
    const sent = yield* ForkTimeline.runsAfterSent(
      wakeServer.tools,
      threadId,
      own,
      [wakeRun],
      allRuns.slice(-50),
    );
    assert.isFalse(sent);
    assert.lengthOf(wakeServer.reads, 1);

    // Queued user message for run 51 recorded before run 50's assistant reply.
    const queuedItems: Array<MockItem> = [
      ...items.slice(0, -2),
      {
        position: items.length - 2,
        itemId: TurnItemId.make("queued-user"),
        runId: wakeRun.runId,
        type: "user_message",
        text: "Another request",
        updatedAt: isoAtSeconds(50 * 100 + 5),
      },
      {
        position: items.length - 1,
        itemId: TurnItemId.make("own-reply"),
        runId: own.runId,
        type: "assistant_message",
        text: "Own reply",
        updatedAt: isoAtSeconds(50 * 100 + 8),
      },
      {
        position: items.length,
        itemId: TurnItemId.make("later-reply"),
        runId: wakeRun.runId,
        type: "assistant_message",
        text: "Later reply",
        updatedAt: isoAtSeconds(51 * 100 + 2),
      },
    ];
    const queuedServer = makeTimelineServer({ items: queuedItems, runs: allRuns, pageSize: 2 });
    const queuedSent = yield* ForkTimeline.runsAfterSent(
      queuedServer.tools,
      threadId,
      own,
      [wakeRun],
      allRuns.slice(-50),
    );
    assert.isTrue(queuedSent);
    assert.isAtMost(queuedServer.reads.length, 2);

    // End-to-end through waitForRun's seam in thread.ts on a large wake thread.
    let waitCalls = 0;
    const waitServer = makeTimelineServer({ items, runs: allRuns, pageSize: 15 });
    const waitTools: ThreadTools = {
      call: ((tool: string, args: Readonly<Record<string, unknown>>, schema: unknown) => {
        if (tool === "t3_thread_wait") {
          waitCalls++;
          return Effect.succeed(
            waitCalls === 1
              ? { threadId, runId: own.runId, status: "completed", timedOut: false }
              : {
                  threadId,
                  runId: own.runId,
                  status: "completed",
                  timedOut: false,
                  resultRun: { runId: wakeRun.runId, status: "completed" },
                },
          );
        }
        return waitServer.tools.call(tool, args, schema as never);
      }) as ThreadTools["call"],
    };
    const outcome = yield* waitForRun(waitTools, threadId, own.runId, true);
    assert.deepStrictEqual(outcome, {
      type: "ended",
      runId: wakeRun.runId,
      status: "completed",
    });
    assert.lengthOf(waitServer.reads, 2);
  }),
);
