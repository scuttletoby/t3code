// oxlint-disable effecttsgo/node-builtin-import -- Exercise SIGKILL against a child CLI and a loopback HTTP listener.
import * as NodeChildProcess from "node:child_process";
import * as NodeHttp from "node:http";
// oxlint-enable effecttsgo/node-builtin-import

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
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as ConfigProvider from "effect/ConfigProvider";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as SqlClient from "effect/sql/SqlClient";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import * as TestConsole from "effect/testing/TestConsole";
import { Command } from "effect/cli";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import { SessionStore } from "../auth/SessionStore.ts";
import * as ServerConfig from "../config.ts";
import { AcpMcpBridgeError, type McpToolSession } from "../mcp/AcpMcpStdioBridge.ts";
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

const cliFixture = Effect.fn("test.thread.cli")(function* (port = 3773) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const baseDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-thread-session-" });
  const services = yield* Layer.build(
    EnvironmentAuth.layerRuntime.pipe(Layer.provide(ServerConfig.layerTest(baseDir, baseDir))),
  );
  const auth = Context.get(services, EnvironmentAuth.EnvironmentAuth);
  const store = Context.get(services, SessionStore);
  yield* persistServerRuntimeState({
    path: path.join(baseDir, "userdata", "server-runtime.json"),
    state: yield* makePersistedServerRuntimeState({
      config: { host: "127.0.0.1", devUrl: undefined },
      port,
    }),
  });
  const command = (...args: string[]) =>
    Command.runWith(threadCommand, { version: "0.0.0" })([
      ...args,
      "--json",
      "--base-dir",
      baseDir,
    ]);
  const show = command("show", threadId);
  const server = makeTimelineServer({ items: [], runs: [] });
  const tokens: string[] = [];
  const connect = (call: McpToolSession["call"] = server.sessionCall) =>
    Effect.provideService(ThreadToolSessionConnector, ({ authorization }) => {
      const token = authorization.slice("Bearer ".length);
      tokens.push(token);
      return Effect.succeed({
        call: (tool, args) =>
          store.verify(token).pipe(
            Effect.orDie,
            Effect.andThen(() => call(tool, args)),
          ),
      });
    });
  const sendAndWait = (wait: Effect.Effect<boolean, AcpMcpBridgeError>) => {
    const runId = derivedRunId(threadId, 1);
    return command("send", threadId, "hello", "--wait").pipe(
      connect((tool, args) =>
        Effect.gen(function* () {
          if (tool === "t3_pending_request") return { structuredContent: { requestIds: [] } };
          if (tool === "t3_thread_send")
            return {
              structuredContent: {
                threadId,
                messageId: "message-1",
                runId,
                status: "running",
                delivery: "started",
              },
            };
          if (tool !== "t3_thread_wait") return yield* server.sessionCall(tool, args);
          const timedOut = args.runId === undefined || (yield* wait);
          return {
            structuredContent: {
              threadId,
              runId,
              status: timedOut ? "running" : "completed",
              timedOut,
            },
          };
        }),
      ),
    );
  };
  return {
    baseDir,
    sendAndWait,
    auth,
    store,
    show,
    command,
    connect,
    tokens,
    server,
    sql: Context.get(services, SqlClient.SqlClient),
  };
});

it.layer(
  Layer.mergeAll(
    NodeServices.layer,
    NodeCrypto.layer,
    NetService.layer,
    ConfigProvider.layer(ConfigProvider.fromEnv({ env: { T3CODE_PORT: "3773" } })),
  ),
)("thread CLI sessions", (it) => {
  it.effect("revokes the read-only session after a successful show", () =>
    Effect.gen(function* () {
      const { show, connect, store, tokens, server } = yield* cliFixture();
      yield* show.pipe(
        connect((tool, args) =>
          Effect.gen(function* () {
            const session = yield* store.verify(tokens[0]!).pipe(Effect.orDie);
            assert.deepEqual(session.scopes, ["orchestration:read"]);
            return yield* server.sessionCall(tool, args);
          }),
        ),
      );
      assert.equal((yield* Effect.flip(store.verify(tokens[0]!)))._tag, "SessionTokenRevokedError");
    }),
  );

  it.effect("revokes after an error without retrying a send", () =>
    Effect.gen(function* () {
      const { command, connect, store, tokens } = yield* cliFixture();
      let sends = 0;
      yield* command("send", threadId, "hello").pipe(
        connect((tool) => {
          if (tool === "t3_pending_request")
            return Effect.succeed({ structuredContent: { requestIds: [] } });
          assert.equal(tool, "t3_thread_send");
          sends++;
          return Effect.fail(new AcpMcpBridgeError({ message: "connection lost" }));
        }),
        Effect.flip,
      );
      assert.equal(sends, 1);
      assert.equal((yield* Effect.flip(store.verify(tokens[0]!)))._tag, "SessionTokenRevokedError");
    }),
  );

  it.effect("leaves a concurrent command and a pre-existing 30-day CLI session alone", () =>
    Effect.gen(function* () {
      const { auth, show, connect, store, tokens, server } = yield* cliFixture();
      const old = yield* auth.issueMcpClientSession({
        label: "t3 thread cli",
        access: "full-access",
        peerLink: false,
        client: { deviceType: "bot" },
      });
      const started = yield* Deferred.make<void>();
      const resume = yield* Deferred.make<void>();
      const first = yield* show.pipe(
        connect((tool, args) =>
          Effect.gen(function* () {
            yield* Deferred.succeed(started, undefined);
            yield* Deferred.await(resume);
            return yield* server.sessionCall(tool, args);
          }),
        ),
        Effect.forkChild,
      );
      yield* Deferred.await(started);
      yield* show.pipe(connect());
      yield* store.verify(tokens[0]!);
      assert.equal((yield* Effect.flip(store.verify(tokens[1]!)))._tag, "SessionTokenRevokedError");
      yield* Deferred.succeed(resume, undefined);
      yield* Fiber.join(first);
      yield* TestClock.adjust("29 days");
      yield* store.verify(old.token);
    }),
  );

  it.effect("warns on stderr and keeps successful JSON output when revocation fails", () =>
    Effect.gen(function* () {
      const { show, connect, store, tokens, sql } = yield* cliFixture();
      yield* sql`CREATE TRIGGER refuse_revoke BEFORE UPDATE OF revoked_at ON auth_sessions
        BEGIN SELECT RAISE(FAIL, 'test failure'); END`;
      yield* show.pipe(connect());
      assert.match(String((yield* TestConsole.errorLines).at(-1)), /could not revoke/);
      assert.deepEqual(JSON.parse(String((yield* TestConsole.logLines).at(-1))).messages, []);
      yield* TestClock.adjust("5 minutes");
      assert.equal((yield* Effect.flip(store.verify(tokens[0]!)))._tag, "SessionTokenExpiredError");
      // A sign-in the database refuses names the database's own reason.
      yield* sql`CREATE TRIGGER refuse_sign_in BEFORE INSERT ON auth_sessions
        BEGIN SELECT RAISE(FAIL, 'database is locked'); END`;
      yield* show.pipe(connect(), Effect.flip);
      assert.match(String((yield* TestConsole.errorLines).at(-1)), /database is locked/);
    }),
  );

  it.effect("send --wait keeps working beyond the first lifetime", () =>
    Effect.gen(function* () {
      const { sendAndWait, tokens, auth } = yield* cliFixture();
      let slices = 0;
      yield* sendAndWait(
        Effect.gen(function* () {
          yield* TestClock.adjust("15 seconds");
          return ++slices < 22;
        }),
      );
      assert.isAbove(tokens.length, 1);
      assert.equal(slices, 22);
      assert.isEmpty(yield* auth.listSessions());
    }),
  );

  it.effect("keeps an admitted response alive beyond its token lifetime", () =>
    Effect.gen(function* () {
      const { show, connect, store, tokens, server } = yield* cliFixture();
      yield* show.pipe(
        connect((tool, args) =>
          Effect.gen(function* () {
            if (server.reads.length === 0) {
              const { sessionId } = yield* store.verify(tokens[0]!).pipe(Effect.orDie);
              // The test clock advances timers, but the SQLite worker commits asynchronously.
              const cliStore = Option.getOrThrow(yield* Effect.serviceOption(SessionStore));
              const extended = yield* cliStore.streamChanges.pipe(
                Stream.runHead,
                Effect.forkChild({ startImmediately: true }),
              );
              yield* TestClock.adjust("3 minutes");
              yield* Fiber.join(extended);
              yield* TestClock.adjust("3 minutes");
              yield* store.verifyActive(sessionId).pipe(Effect.orDie);
            }
            return yield* server.sessionCall(tool, args);
          }),
        ),
      );
    }),
  );

  it.effect("retries a failed replacement once and releases both sessions", () =>
    Effect.gen(function* () {
      const { show, auth, server } = yield* cliFixture();
      let attempts = 0;
      yield* show.pipe(
        Effect.provideService(ThreadToolSessionConnector, () => {
          attempts++;
          if (attempts === 2)
            return Effect.fail(new AcpMcpBridgeError({ message: "temporary failure" }));
          return Effect.succeed({
            call: (tool, args) =>
              Effect.gen(function* () {
                if (attempts === 1) yield* TestClock.adjust("3 minutes");
                return yield* server.sessionCall(tool, args);
              }),
          });
        }),
      );
      assert.equal(attempts, 3);
      assert.isEmpty(yield* auth.listSessions());
    }),
  );

  it.effect("resumes a wait after sleep with no successful heartbeat", () =>
    Effect.gen(function* () {
      const { sendAndWait, sql, tokens } = yield* cliFixture();
      yield* sql`CREATE TRIGGER missed_tick BEFORE UPDATE OF expires_at ON auth_sessions
        BEGIN SELECT RAISE(FAIL, 'sleep'); END`;
      yield* sendAndWait(TestClock.adjust("10 minutes").pipe(Effect.as(false)));
      assert.lengthOf(tokens, 2);
    }),
  );

  it.effect("resumes the same wait after the server drops its HTTP session", () =>
    Effect.gen(function* () {
      const { sendAndWait, tokens } = yield* cliFixture();
      yield* sendAndWait(
        Effect.suspend(() =>
          tokens.length === 1
            ? Effect.fail(new AcpMcpBridgeError({ message: "server restarted" }))
            : Effect.succeed(false),
        ),
      );
      assert.lengthOf(tokens, 2);
    }),
  );

  it.effect("SIGKILL leaves a bearer that the store refuses five minutes later", () =>
    Effect.gen(function* () {
      const server = yield* Effect.acquireRelease(
        Effect.callback<NodeHttp.Server>((resume) => {
          const listener = NodeHttp.createServer();
          listener.listen(0, "127.0.0.1", () => resume(Effect.succeed(listener)));
        }),
        (listener) =>
          Effect.sync(() => {
            listener.closeAllConnections();
            listener.close();
          }),
      );
      const address = server.address();
      if (!address || typeof address === "string") return yield* Effect.die("Expected TCP");
      const { baseDir, store } = yield* cliFixture(address.port);
      const path = yield* Path.Path;
      const token = yield* Effect.callback<string>((resume) => {
        const child = NodeChildProcess.spawn(
          process.execPath,
          [
            "src/bin.ts",
            "thread",
            "send",
            threadId,
            "hello",
            "--wait",
            "--base-dir",
            baseDir,
            "--json",
          ],
          { cwd: path.resolve(import.meta.dirname, "../.."), stdio: "ignore" },
        );
        child.once("error", (error) => resume(Effect.die(error)));
        let bearer: string | undefined;
        server.once("request", (request) => {
          bearer = request.headers.authorization?.slice(7);
          child.kill("SIGKILL");
        });
        child.once("exit", (code, signal) =>
          resume(
            signal === "SIGKILL" && bearer
              ? Effect.succeed(bearer)
              : Effect.die(new Error(`CLI exited unexpectedly (${code}, ${signal})`)),
          ),
        );
        return Effect.sync(() => {
          child.kill("SIGKILL");
        });
      });
      yield* TestClock.setTime(yield* TestClock.withLive(Clock.currentTimeMillis));
      assert.equal((yield* store.verify(token)).runtimeModeCeiling, "full-access");
      yield* TestClock.adjust("5 minutes");
      assert.equal((yield* Effect.flip(store.verify(token)))._tag, "SessionTokenExpiredError");
    }),
  );
});
