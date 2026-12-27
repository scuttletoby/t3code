/**
 * Fork (issue 880): the armed PR sweep's last report, for `wait_list`. Held in memory only: a
 * restart lists nothing until its first sweep (at most one interval). Scope `thread` lists the
 * pull requests that wake the caller; `project` every one of the caller's project; the longest not
 * green first, each with its age.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { WaitListResult } from "@t3tools/contracts/waitFor";
import * as DateTime from "effect/DateTime";

import type { ArmedRow, SweepReport } from "./armedSweep.ts";

let latest: SweepReport | null = null;

const isoOf = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));
const sinceOf = (row: ArmedRow) => row.notGreenSince ?? Number.MAX_SAFE_INTEGER;

/** The sweep's newest report; null while the sweep is off. */
export function publishArmedReport(report: SweepReport | null): void {
  latest = report;
}

export function armedRowsFor(request: {
  readonly threadId: ThreadId;
  readonly projectId: ProjectId;
  readonly scope?: "thread" | "project" | undefined;
}): WaitListResult["armedSweep"] {
  if (latest === null) return undefined;
  const { sweptAt } = latest;
  const rows = latest.pullRequests.filter((row) =>
    request.scope === "project"
      ? row.projectId === request.projectId
      : row.threadId === request.threadId,
  );
  return {
    mode: latest.mode,
    sweptAt: isoOf(latest.sweptAt),
    // A repository left out of an otherwise good sweep is said in the same field as an error.
    ...(latest.error === undefined && latest.warning === undefined
      ? {}
      : { error: [latest.error, latest.warning].filter((text) => text !== undefined).join("; ") }),
    pullRequests: rows
      .toSorted((a, b) => sinceOf(a) - sinceOf(b))
      .map(
        ({ projectId: _projectId, writer: _writer, wokenAt: _wokenAt, notGreenSince, ...row }) => ({
          ...row,
          notGreenSince: notGreenSince === null ? null : isoOf(notGreenSince),
          notGreenMinutes:
            notGreenSince === null
              ? null
              : Math.max(0, Math.floor((sweptAt - notGreenSince) / 60_000)),
        }),
      ),
  };
}

/**
 * Issue 880 S4: one answerer per blocked or conflicting head: its live writer thread (the sweep
 * wakes it), else the slot filler's rebase writer. A head the route handed to the filler is never
 * woken. Memory only: a restart forgets the handed heads.
 */
export type BlockAnswer =
  | { readonly by: "writer"; readonly threadId: string; readonly why: string }
  | { readonly by: "pending"; readonly why: string }
  | { readonly by: "filler"; readonly why: string };

/** A woken writer whose head has not moved by then is taken over by the slot filler. */
export const TAKEOVER_MINUTES = 30;
/** The slot filler steps a repository while it asked the route this recently. */
const FILLER_FRESH_MS = 30 * 60_000;
const KEEP_MS = 24 * 60 * 60_000;
const KEEP_MAX = 2_000;

const stepsAsked = new Map<string, number>();
const firstSeen = new Map<string, number>();
const handed = new Map<string, number>();

const headOf = (repository: string, number: number, head: string) =>
  `${repository.toLowerCase()}#${number}@${head.toLowerCase()}`;

const remember = (map: Map<string, number>, key: string, nowMs: number) => {
  if (!map.has(key)) map.set(key, nowMs);
  if (map.size > KEEP_MAX) {
    for (const [old, at] of map) if (nowMs - at > KEEP_MS) map.delete(old);
  }
  return map.get(key)!;
};

/** The slot filler asked the steps route for this repository. */
export function noteStepsAsked(repository: string, nowMs: number): void {
  stepsAsked.set(repository.toLowerCase(), nowMs);
}

/**
 * The sweep: this blocked or conflicting head is the slot filler's, so it wakes nobody for it. The
 * route handed it to the filler, or no linking thread is live and a filler steps the repository.
 */
export function fillerAnswers(
  pull: { readonly repository: string; readonly number: number; readonly head: string },
  writer: boolean,
  nowMs: number,
): boolean {
  if (handed.has(headOf(pull.repository, pull.number, pull.head))) return true;
  const asked = stepsAsked.get(pull.repository.toLowerCase());
  return !writer && asked !== undefined && nowMs - asked < FILLER_FRESH_MS;
}

export interface BlockInput {
  readonly repository: string;
  readonly number: number;
  readonly head: string;
  /** The sweep follows it: auto-merge on, or the blocked label. */
  readonly followed: boolean;
}

/** Pure: the answer from the sweep's report, and when the route first saw this head need one. */
export function judgeBlockAnswer(
  input: BlockInput,
  context: {
    readonly report: SweepReport | null;
    readonly sweepOn: boolean;
    readonly firstSeenMs: number;
    readonly nowMs: number;
  },
): BlockAnswer {
  const { report } = context;
  if (!input.followed) {
    return {
      by: "filler",
      why: "the armed sweep does not follow it (auto-merge off, no blocked label)",
    };
  }
  if (!context.sweepOn) return { by: "filler", why: "the armed sweep is not on" };
  if (report === null || report.mode !== "on") {
    return { by: "pending", why: "the armed sweep has not swept since T3 started" };
  }
  const name = `${input.repository}#${input.number}`.toLowerCase();
  const head = input.head.toLowerCase();
  const row = report.pullRequests.find(
    (entry) =>
      entry.pullRequest.toLowerCase() === name &&
      head.startsWith(entry.head.toLowerCase()) &&
      (entry.state === "blocked" || entry.state === "conflict"),
  );
  if (row === undefined) {
    return report.sweptAt < context.firstSeenMs
      ? { by: "pending", why: "the armed sweep has not judged this head yet" }
      : { by: "filler", why: "the armed sweep wakes no writer thread for this head" };
  }
  if (!row.writer || row.threadId === null || (row.wake !== "sent" && row.wake !== "retry")) {
    return { by: "filler", why: "no thread that links it is live to answer it" };
  }
  if (row.wokenAt !== null && context.nowMs - row.wokenAt >= TAKEOVER_MINUTES * 60_000) {
    return {
      by: "filler",
      why: `its writer thread ${row.threadId} was woken ${TAKEOVER_MINUTES}+ minutes ago and the head has not moved`,
    };
  }
  return {
    by: "writer",
    threadId: row.threadId,
    why: `its writer thread ${row.threadId} answers it (woken by the armed sweep); the slot filler takes over after ${TAKEOVER_MINUTES} minutes at this head`,
  };
}

/** The route's answer for one head: judged from the latest report; a head given to the filler stays its. */
export function blockAnswer(input: BlockInput, sweepOn: boolean, nowMs: number): BlockAnswer {
  const key = headOf(input.repository, input.number, input.head);
  if (handed.has(key)) return { by: "filler", why: "handed to the slot filler at this head" };
  const answer = judgeBlockAnswer(input, {
    report: latest,
    sweepOn,
    firstSeenMs: remember(firstSeen, key, nowMs),
    nowMs,
  });
  if (answer.by === "filler") remember(handed, key, nowMs);
  return answer;
}
