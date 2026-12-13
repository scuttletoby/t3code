/**
 * Fork (work panel, fork issue 1136): the one RPC the thread side panel's work panel reads from a
 * server. Each part carries its own `state`: `unknown` with a reason when the server has no answer
 * for it, never a guessed count. Every field a later part adds is optional, so an older or newer
 * server still decodes. Nothing here is stored: the server's shared cache lives in memory.
 */
import * as Rpc from "effect/rpc/Rpc";
import * as Schema from "effect/Schema";

import { EnvironmentAuthorizationError } from "./auth.ts";
import { NonNegativeInt, PositiveInt, ThreadId, TrimmedNonEmptyString } from "./baseSchemas.ts";
import { ForkSupervisorDryRun } from "./forkSupervisor.ts";

/** The method name. Not in upstream's `WS_METHODS`: it is the fork's own. */
export const FORK_WORK_PANEL_METHOD = "fork.workPanel" as const;

/**
 * With `threadId`, the server reads that thread's family (its root, forks and sub-agents) for CI
 * only; without it, only the machine's capacity. Two reads, so a slow slot gate never holds back
 * the CI answer.
 */
export const ForkWorkPanelInput = Schema.Struct({ threadId: Schema.optionalKey(ThreadId) });
export type ForkWorkPanelInput = typeof ForkWorkPanelInput.Type;

export const ForkWorkPanelPartState = Schema.Literals(["answered", "unknown"]);
export type ForkWorkPanelPartState = typeof ForkWorkPanelPartState.Type;

/**
 * One repository's queue line: workflow runs queued and running across its workflows, counted
 * over the latest runs GitHub lists (`scanned`), and the oldest queued run.
 */
export const ForkRepoQueue = Schema.Struct({
  host: TrimmedNonEmptyString,
  repository: TrimmedNonEmptyString,
  state: ForkWorkPanelPartState,
  /** Why there are no counts, or why the counts shown are from an older read. */
  reason: Schema.optionalKey(Schema.String),
  /** When GitHub answered the read the counts come from (ms since the epoch). */
  readAt: Schema.optionalKey(NonNegativeInt),
  queued: Schema.optionalKey(NonNegativeInt),
  running: Schema.optionalKey(NonNegativeInt),
  /** When the oldest queued run was created (ms); `null`: none is queued. */
  oldestQueuedAt: Schema.optionalKey(Schema.NullOr(NonNegativeInt)),
  oldestQueuedUrl: Schema.optionalKey(Schema.NullOr(Schema.String)),
  /** How many of the latest runs the counts cover. */
  scanned: Schema.optionalKey(NonNegativeInt),
  /** The earliest time the server asks GitHub again (ms): later after a low budget or a refusal. */
  nextReadAt: Schema.optionalKey(NonNegativeInt),
});
export type ForkRepoQueue = typeof ForkRepoQueue.Type;

/**
 * One linked pull request's runs on its head, from the same shared repository read (no call of
 * its own): the latest run of each workflow, by state.
 */
export const ForkPullRequestRuns = Schema.Struct({
  host: TrimmedNonEmptyString,
  repository: TrimmedNonEmptyString,
  number: PositiveInt,
  queued: NonNegativeInt,
  running: NonNegativeInt,
  failed: NonNegativeInt,
  passed: NonNegativeInt,
  /** When its oldest queued run was created (ms); `null`: none is queued. */
  oldestQueuedAt: Schema.NullOr(NonNegativeInt),
  /** The run to open: the oldest queued, else a running, else a failed, else the latest one. */
  url: Schema.NullOr(Schema.String),
});
export type ForkPullRequestRuns = typeof ForkPullRequestRuns.Type;

/** One capacity number of a machine: `used` of `total` (`null`: no limit), and where it is from. */
export const ForkCapacityPart = Schema.Struct({
  state: ForkWorkPanelPartState,
  reason: Schema.optionalKey(Schema.String),
  used: Schema.optionalKey(NonNegativeInt),
  total: Schema.optionalKey(Schema.NullOr(NonNegativeInt)),
  /** Where the numbers come from, in words. */
  source: Schema.String,
});
export type ForkCapacityPart = typeof ForkCapacityPart.Type;

/** The slot gate's last ask of the host kit (memory only, since the server started). */
export const ForkHostKitAnswer = Schema.Struct({
  /** When (the server's clock, ms). */
  at: NonNegativeInt,
  /** The capacity kind it asked for (`agent-writer`, `agent-light`, ...). */
  kind: Schema.String,
  /** `unavailable`: no answer (a timeout, a broken answer): the gate's own rule decided. */
  answer: Schema.Literals(["free", "busy", "unavailable"]),
  /** Busy: the kit's own reason; unavailable: why there was no answer. */
  reason: Schema.optionalKey(Schema.String),
});
export type ForkHostKitAnswer = typeof ForkHostKitAnswer.Type;

/** The host kit the slot gate asks (dynamic slots D8, `fork-kit/heavy`'s `heavy facts`). */
export const ForkHostKit = Schema.Struct({
  /**
   * `absent`: not installed, or not looked for (only Linux has it); `present`: found and safe to
   * run; `unsafe`: found, but a part of its path someone else could change, so it is never run.
   */
  kit: Schema.Literals(["absent", "present", "unsafe"]),
  /** Where the server looks for it; `null` where it looks for none. */
  path: Schema.NullOr(Schema.String),
  /** `unsafe`: why. */
  problem: Schema.optionalKey(Schema.String),
  /** The gate asks the kit now: found, and agent slots in `enforce` mode. */
  asks: Schema.Boolean,
  last: Schema.NullOr(ForkHostKitAnswer),
  /** After no answer: not asked again before this time (the server's clock, ms). */
  retryAt: Schema.optionalKey(NonNegativeInt),
});
export type ForkHostKit = typeof ForkHostKit.Type;

/** The machine's capacity, from the same facts placement reads (`t3_environment_read`). */
export const ForkMachineCapacity = Schema.Struct({
  /** Agent sessions running or holding a slot, of those the slot gate allows. */
  agents: ForkCapacityPart,
  /** Memory in use of the machine's total, in MB. */
  memoryMb: ForkCapacityPart,
  /** The free memory the slot gate keeps, in MB; `null`: none set. */
  memoryFloorMb: Schema.optionalKey(Schema.NullOr(NonNegativeInt)),
  /** When the facts were read (ms); absent when no source gave a time. */
  factsAt: Schema.optionalKey(NonNegativeInt),
  /** Absent from a server that predates the host kit's line. */
  hostKit: Schema.optionalKey(ForkHostKit),
});
export type ForkMachineCapacity = typeof ForkMachineCapacity.Type;

/**
 * One queued item of this machine's slot filler (fork-kit/slot-filler) that has not started, and
 * why it waits (fork issue 1533): the filler's own current line for it, `null` when it has none
 * (it starts on the next run).
 */
export const ForkSlotQueueItem = Schema.Struct({
  /** The item's file name without `.json`. */
  id: TrimmedNonEmptyString,
  /** `queue`: a one-off item; `backlog`: a standing item that repeats. */
  source: Schema.Literals(["queue", "backlog"]),
  /** The thread its child reports to, on this machine; `null`: the filler's config names none. */
  parentThreadId: Schema.NullOr(ThreadId),
  why: Schema.NullOr(Schema.String),
});
export type ForkSlotQueueItem = typeof ForkSlotQueueItem.Type;

/** The slot filler's queue on this machine, as its state files say now. */
export const ForkSlotQueue = Schema.Struct({
  /** When the filler last changed its waiting lines (ms); `null`: it wrote none yet. */
  notesAt: Schema.NullOr(NonNegativeInt),
  items: Schema.Array(ForkSlotQueueItem),
  /** Queued items left out past the list's cap. */
  more: NonNegativeInt,
  /** Set when a read cap left files unread (too many, or too big): what was left out. */
  note: Schema.optionalKey(Schema.String),
});
export type ForkSlotQueue = typeof ForkSlotQueue.Type;

/**
 * One project's gardener on this machine (fork-kit/gardener, fork issue 1548): its last run as its
 * own state file says, for the gardener row under the orchestrator. Read from the machine file's
 * `gardener` section and `<stateDir>/<name>/state.json`; nothing here comes from the fork.
 */
export const ForkGardenerRun = Schema.Struct({
  /** The gardener's project name (`projects[].name`). */
  name: TrimmedNonEmptyString,
  /** The thread the config's `thread` names (the gardener thread); `null`: none. */
  threadId: Schema.NullOr(ThreadId),
  /** When the last run finished (ms); `null`: no run yet. */
  lastRunAt: Schema.NullOr(NonNegativeInt),
  /** `null` while it has not run yet. */
  result: Schema.NullOr(Schema.Literals(["ok", "findings", "failed"])),
  /** The last run's finding count. */
  findings: NonNegativeInt,
  /** Why the result is `failed`; `null` otherwise. */
  why: Schema.NullOr(Schema.String),
  /** The report issue's web address; `null`: none written yet, or no report repository. */
  reportUrl: Schema.NullOr(Schema.String),
});
export type ForkGardenerRun = typeof ForkGardenerRun.Type;

export const ForkWorkPanelAnswer = Schema.Struct({
  /** The server's clock when it answered (ms), for the ages the panel shows. */
  answeredAt: NonNegativeInt,
  repoQueues: Schema.Array(ForkRepoQueue),
  /** Only pull requests whose repository read answered and whose head has runs in it. */
  pullRequests: Schema.Array(ForkPullRequestRuns),
  /** Absent from a server that predates the capacity bar: the panel says unknown. */
  capacity: Schema.optionalKey(ForkMachineCapacity),
  /** With the capacity read only; absent where no slot filler runs (or an older server). */
  slotQueue: Schema.optionalKey(ForkSlotQueue),
  /** With the capacity read only; absent where no gardener is set up (or an older server). */
  gardeners: Schema.optionalKey(Schema.Array(ForkGardenerRun)),
  /** With the capacity read only: the supervisor's dry run here (fork issue 1627); absent while off. */
  supervisor: Schema.optionalKey(ForkSupervisorDryRun),
});
export type ForkWorkPanelAnswer = typeof ForkWorkPanelAnswer.Type;

/** Spread into upstream's `WsRpcGroup` (one seam line in rpc.ts). */
export const WsForkWorkPanelRpc = Rpc.make(FORK_WORK_PANEL_METHOD, {
  payload: ForkWorkPanelInput,
  success: ForkWorkPanelAnswer,
  error: EnvironmentAuthorizationError,
});
