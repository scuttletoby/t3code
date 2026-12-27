/**
 * Fork (issue 2849): a thread that reads itself gets one line in place of the handoff message its
 * session started from. A read of that `itemId` stays whole: a compacted session has lost the text.
 */
import type { RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as McpInvocationContext from "../../mcp/McpInvocationContext.ts";
import * as ThreadManagementService from "../../orchestration-v2/ThreadManagementService.ts";
import { parseHandoffMessageId } from "./handoffFacts.ts";

type Threads = ThreadManagementService.ThreadManagementService["Service"];
type Page = Effect.Success<ReturnType<Threads["getTimelinePage"]>>;
type Row = Page["items"][number];

const isHandoffOf = (threadId: ThreadId, row: Row) =>
  row.sourceThreadId === threadId &&
  row.item.type === "user_message" &&
  parseHandoffMessageId(threadId, row.item.messageId) !== null;

const withoutText = (row: Row): Row =>
  row.item.type !== "user_message"
    ? row
    : {
        ...row,
        item: {
          ...row.item,
          text: `[The handoff message this session started from (${row.item.text.length} characters): it is in your context already. Read this itemId to get it again.]`,
        },
      };

/** `threads`, whose pages leave out the calling session's own handoff message. */
export const withoutOwnHandoff = (threads: Threads): Threads => ({
  ...threads,
  getTimelinePage: Effect.fn("OwnHandoffRead.getTimelinePage")(function* (threadId, options) {
    const page = yield* threads.getTimelinePage(threadId, options);
    if (options.itemId !== undefined) return page;
    const scope = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
    if (Option.isNone(scope) || scope.value.thread?.threadId !== threadId) return page;
    const runIds = page.items.flatMap((row) =>
      isHandoffOf(threadId, row) && row.item.runId !== null ? [row.item.runId] : [],
    );
    if (runIds.length === 0) return page;
    // An older handoff, or one from before a /clear, is not in this session: it stays whole. So
    // does every one when the runs cannot be read.
    const own = yield* threads.getThreadRecords(threadId, ["runs"], { runIds }).pipe(
      Effect.map(({ thread, runs }) =>
        thread.activeProviderThreadId === null
          ? []
          : runs.flatMap((run) =>
              run.providerThreadId === thread.activeProviderThreadId ? [run.id] : [],
            ),
      ),
      Effect.orElseSucceed((): ReadonlyArray<RunId> => []),
    );
    return {
      ...page,
      items: page.items.map((row) =>
        isHandoffOf(threadId, row) && row.item.runId !== null && own.includes(row.item.runId)
          ? withoutText(row)
          : row,
      ),
    };
  }),
});

export const layer = Layer.effect(
  ThreadManagementService.ThreadManagementService,
  Effect.map(ThreadManagementService.ThreadManagementService, withoutOwnHandoff),
);
