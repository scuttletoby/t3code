import { type RunId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  OrchestratorMcpThreadReadResult,
  type OrchestratorMcpThreadRun,
  type OrchestratorMcpThreadTimelineItem,
} from "@t3tools/contracts/orchestratorMcp";
import * as Effect from "effect/Effect";

import type { ThreadTools } from "./thread.ts";

const SCAN_PAGE_LIMIT = 100;
const SCAN_ITEM_MAX_CHARS = 500;
const RUN_ORDINAL_LIMIT = 50;
const RUN_ORDINAL_PATTERN = /^(.+):ordinal:([1-9]\d*)$/;

type ItemRelation = "target" | "current_or_newer" | "older" | "other";

const isWithdrawnReply = (item: OrchestratorMcpThreadTimelineItem) =>
  item.type === "assistant_message" && item.status === "cancelled" && item.text === "";

const parseRunIdWithOrdinal = (
  runId: RunId,
): { readonly prefix: string; readonly ordinal: number } | null => {
  const match = RUN_ORDINAL_PATTERN.exec(runId);
  if (match === null) return null;
  const ordinal = Number(match[2]);
  return Number.isSafeInteger(ordinal) ? { prefix: match[1]!, ordinal } : null;
};

const firstOrdinalPrefix = (runs: ReadonlyArray<OrchestratorMcpThreadRun>): string | null => {
  for (const run of runs) {
    const parsed = parseRunIdWithOrdinal(run.runId);
    if (parsed !== null) return parsed.prefix;
  }
  return null;
};

const parseTimeMs = (iso: string | null | undefined): number | null => {
  if (typeof iso !== "string") return null;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
};

const earliestRequestedAtMs = (runs: ReadonlyArray<OrchestratorMcpThreadRun>): number | null => {
  let earliest: number | null = null;
  for (const run of runs) {
    const ms = parseTimeMs(run.requestedAt);
    if (ms !== null && (earliest === null || ms < earliest)) earliest = ms;
  }
  return earliest;
};

interface ScanAnchor {
  readonly targetRunIds: ReadonlySet<RunId>;
  readonly cutoffOrdinal: number | null;
  readonly ordinalPrefix: string | null;
  readonly recentOrdinals: ReadonlyMap<RunId, number>;
  readonly targetIsLocal: boolean;
  readonly cutoffRequestedAtMs: number | null;
}

const classifyItem = (
  item: OrchestratorMcpThreadTimelineItem,
  anchor: ScanAnchor,
): ItemRelation => {
  if (item.runId !== null && anchor.targetRunIds.has(item.runId)) return "target";
  if (item.visibility === "inherited") {
    const sharesPrefix =
      !anchor.targetIsLocal &&
      anchor.ordinalPrefix !== null &&
      item.runId !== null &&
      parseRunIdWithOrdinal(item.runId)?.prefix === anchor.ordinalPrefix;
    if (!sharesPrefix) return "older";
  }
  let itemOrdinal: number | null = null;
  if (item.runId !== null) {
    const fromRecent = anchor.recentOrdinals.get(item.runId);
    if (fromRecent !== undefined) {
      itemOrdinal = fromRecent;
    } else if (anchor.ordinalPrefix !== null) {
      const parsed = parseRunIdWithOrdinal(item.runId);
      if (parsed !== null && parsed.prefix === anchor.ordinalPrefix) {
        itemOrdinal = parsed.ordinal;
      }
    }
  }
  if (anchor.cutoffOrdinal !== null && itemOrdinal !== null) {
    return itemOrdinal < anchor.cutoffOrdinal ? "older" : "current_or_newer";
  }
  if (anchor.cutoffRequestedAtMs !== null) {
    const updatedAtMs = parseTimeMs(item.updatedAt);
    if (
      updatedAtMs !== null &&
      updatedAtMs < anchor.cutoffRequestedAtMs &&
      (item.runId === null || (anchor.cutoffOrdinal !== null && itemOrdinal === null))
    ) {
      return "older";
    }
  }
  return "other";
};

const shouldStopAfterPage = (
  items: ReadonlyArray<OrchestratorMcpThreadTimelineItem>,
  anchor: ScanAnchor,
  seenTargetRun: boolean,
): { readonly stop: boolean; readonly seenTargetRun: boolean } => {
  let pageHasTarget = false;
  let pageHasCurrentOrNewer = false;
  let pageHasOlder = false;
  let pageHasOtherRun = false;
  let oldestKind: ItemRelation | undefined;
  for (let index = 0; index < items.length; index++) {
    const item = items[index]!;
    const relation = classifyItem(item, anchor);
    if (index === 0) oldestKind = relation;
    if (relation === "target") {
      pageHasTarget = true;
      pageHasCurrentOrNewer = true;
    } else if (relation === "current_or_newer") {
      pageHasCurrentOrNewer = true;
    } else if (relation === "older") {
      pageHasOlder = true;
    }
    if (item.runId !== null && !anchor.targetRunIds.has(item.runId)) {
      pageHasOtherRun = true;
    }
  }
  const nowSeenTarget = seenTargetRun || pageHasTarget;
  if (pageHasOlder && !pageHasCurrentOrNewer) {
    return { stop: true, seenTargetRun: nowSeenTarget };
  }
  const oldest = items[0];
  if (oldest !== undefined && oldestKind === "older" && anchor.cutoffRequestedAtMs !== null) {
    const oldestUpdatedAtMs = parseTimeMs(oldest.updatedAt);
    if (oldestUpdatedAtMs !== null && oldestUpdatedAtMs < anchor.cutoffRequestedAtMs) {
      return { stop: true, seenTargetRun: nowSeenTarget };
    }
  }
  if (anchor.cutoffOrdinal === null && nowSeenTarget && !pageHasTarget && pageHasOtherRun) {
    return { stop: true, seenTargetRun: nowSeenTarget };
  }
  return { stop: false, seenTargetRun: nowSeenTarget };
};

const nextBeforePosition = (
  page: OrchestratorMcpThreadReadResult,
  previousBefore: number | undefined,
): number | null => {
  const earlier = page.earlierPosition ?? null;
  if (earlier === null || earlier <= 0) return null;
  if (previousBefore !== undefined && earlier >= previousBefore) return null;
  return earlier;
};

/**
 * Newest-first lookup for a run's last assistant message or error. Returns
 * `undefined` only when a peer omits `earlierPosition` on a multi-page first
 * read so the caller can fall back to forward scanning.
 */
export const runResultText = Effect.fn("cli.forkThreadTimeline.runResultText")(function* <E, R>(
  tools: ThreadTools,
  threadId: ThreadId,
  runId: RunId,
  type: "assistant_message" | "error",
  readFullText: (
    tools: ThreadTools,
    threadId: ThreadId,
    item: OrchestratorMcpThreadTimelineItem,
  ) => Effect.Effect<string, E, R>,
) {
  const view = type === "assistant_message" ? "messages" : "activity";
  let beforePosition: number | undefined;
  let anchor: ScanAnchor | undefined;
  let seenTargetRun = false;
  while (true) {
    const page: OrchestratorMcpThreadReadResult = yield* tools.call(
      "t3_thread_read",
      {
        threadId,
        view,
        limit: SCAN_PAGE_LIMIT,
        maxCharsPerItem: SCAN_ITEM_MAX_CHARS,
        runLimit: beforePosition === undefined ? RUN_ORDINAL_LIMIT : 1,
        ...(beforePosition === undefined ? {} : { beforePosition }),
      },
      OrchestratorMcpThreadReadResult,
    );
    if (beforePosition === undefined && page.earlierPosition == null && page.hasMore) {
      return undefined;
    }
    if (anchor === undefined) {
      const recentRuns = page.recentRuns ?? [];
      const recentOrdinals = new Map(recentRuns.map((run) => [run.runId, run.ordinal]));
      const targetRun = recentRuns.find((run) => run.runId === runId);
      const parsedTarget = parseRunIdWithOrdinal(runId);
      anchor = {
        targetRunIds: new Set([runId]),
        cutoffOrdinal: targetRun?.ordinal ?? parsedTarget?.ordinal ?? null,
        ordinalPrefix: parsedTarget?.prefix ?? firstOrdinalPrefix(recentRuns),
        recentOrdinals,
        targetIsLocal: targetRun !== undefined,
        cutoffRequestedAtMs: parseTimeMs(targetRun?.requestedAt),
      };
    }
    for (let index = page.items.length - 1; index >= 0; index--) {
      const candidate = page.items[index]!;
      if (candidate.runId === runId && candidate.type === type && !isWithdrawnReply(candidate)) {
        return yield* readFullText(tools, threadId, candidate);
      }
    }
    const nextBefore = nextBeforePosition(page, beforePosition);
    if (nextBefore === null) return null;
    const decision = shouldStopAfterPage(page.items, anchor, seenTargetRun);
    if (decision.stop) return null;
    seenTargetRun = decision.seenTargetRun;
    beforePosition = nextBefore;
  }
});

/**
 * Newest-first check for whether any run in `later` holds a user message.
 * Stops only once items are strictly older than `own`, because a queued user
 * message for a later run can appear before `own`'s reply.
 */
export const runsAfterSent = Effect.fn("cli.forkThreadTimeline.runsAfterSent")(function* (
  tools: ThreadTools,
  threadId: ThreadId,
  own: OrchestratorMcpThreadRun,
  later: ReadonlyArray<OrchestratorMcpThreadRun>,
  recentRuns: ReadonlyArray<OrchestratorMcpThreadRun>,
) {
  const laterRunIds = new Set(later.map((run) => run.runId));
  const anchor: ScanAnchor = {
    targetRunIds: laterRunIds,
    cutoffOrdinal: own.ordinal,
    ordinalPrefix: parseRunIdWithOrdinal(own.runId)?.prefix ?? firstOrdinalPrefix(recentRuns),
    recentOrdinals: new Map(recentRuns.map((run) => [run.runId, run.ordinal])),
    targetIsLocal: true,
    cutoffRequestedAtMs: earliestRequestedAtMs([own, ...later]),
  };
  let beforePosition: number | undefined;
  let seenTargetRun = false;
  while (true) {
    const page: OrchestratorMcpThreadReadResult = yield* tools.call(
      "t3_thread_read",
      {
        threadId,
        view: "messages",
        limit: SCAN_PAGE_LIMIT,
        maxCharsPerItem: SCAN_ITEM_MAX_CHARS,
        runLimit: 1,
        ...(beforePosition === undefined ? {} : { beforePosition }),
      },
      OrchestratorMcpThreadReadResult,
    );
    if (beforePosition === undefined && page.earlierPosition == null && page.hasMore) {
      return undefined;
    }
    for (let index = page.items.length - 1; index >= 0; index--) {
      const candidate = page.items[index]!;
      if (
        candidate.type === "user_message" &&
        candidate.runId !== null &&
        laterRunIds.has(candidate.runId)
      ) {
        return true;
      }
    }
    const nextBefore = nextBeforePosition(page, beforePosition);
    if (nextBefore === null) return false;
    const decision = shouldStopAfterPage(page.items, anchor, seenTargetRun);
    if (decision.stop) return false;
    seenTargetRun = decision.seenTargetRun;
    beforePosition = nextBefore;
  }
});
