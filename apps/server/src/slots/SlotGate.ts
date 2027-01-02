/**
 * Fork: the agent slot gate on `delegate_task` and every route that starts an agent. `fixed` reads
 * only the settings; `observe` runs the capacity rule beside it; `enforce` (default) lets it decide.
 * Memory only; held slots come from the wait store (`attachReservations`), and the agent costs
 * learned from finished runs from `agent-peaks.json` (`AgentPeaksFile`, dynamic slots D5).
 */
import {
  DEFAULT_SERVER_SETTINGS,
  type OrchestrationV2ThreadShellSnapshot,
  type ProviderInstanceId,
  type ServerSettings as ServerSettingsValue,
  type ThreadId,
} from "@t3tools/contracts";
import type {
  SlotKitObservation,
  SlotRuleObservation,
  SlotRuleStatus,
  WaitToolFailure,
} from "@t3tools/contracts/waitFor";
import {
  accountOnlyThreads,
  agentSlotsMode,
  countedStarting,
  effectiveSlotLimits,
  limitsCount,
  liveReservations,
  liveStarting,
  onePerThread,
  pendingWakes,
  runningAgents,
  slotDecision,
  slotRefusalText,
  visibleRunThreadIds,
  type CapacityAsk,
  type CapacityRefusal,
  type RunningAgent,
  type SlotDecision,
  type SlotLimits,
  type SlotReservation,
  type StartingEntry,
} from "@t3tools/shared/agentSlots";
import { AgentScope } from "@t3tools/shared/AgentScope";
import { CAPACITY_RULE } from "@t3tools/shared/capacityRule";
import {
  agentCostMb,
  ENFORCE_START,
  enforceCeilings,
  enforceDecision,
  enforceStep,
  learnedAgentMb,
  recordAgentPeak,
  shortAgentRunCounts,
  slotRuleObservation,
  unreadFixed,
  UNREAD_AGENT_CEILING,
  AGENT_SETTLE_MS,
  enforceCosts,
  WRITER_KIND,
  type AgentPeaks,
  type EnforceState,
  type EnforceTier,
  type KitAgentCosts,
} from "@t3tools/shared/slotObserve";
import * as DateTime from "effect/DateTime";
import * as Cause from "effect/Cause";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Queue from "effect/Queue";
import * as Ref from "effect/Ref";
import * as Schedule from "effect/Schedule";
import * as Semaphore from "effect/Semaphore";

import * as SpentAccountHold from "../fork/spentAccountHold.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ActiveRunShells from "./ActiveRunShells.ts";
import * as AgentPeaksFile from "./AgentPeaksFile.ts";
import type { KitBooking } from "./kitBookings.ts";
import * as KitFacts from "./KitFacts.ts";
import { type EnforceAnswer, type EnforceAsk, makeSlotObserver } from "./SlotObserver.ts";

/** `enforce`: how often the gate reads the machine between asks. */
const ENFORCE_SAMPLE_INTERVAL = Duration.seconds(30);
/** How long a stop waits for the learned agent costs to reach the disk (a hung disk: no longer). */
const PEAKS_SAVE_ON_STOP_TIMEOUT = Duration.seconds(2);

/**
 * Now on the monotonic clock (ms, arbitrary origin): run ages and spans subtract two of these, so a
 * wall-clock step (a VM or laptop resume, an NTP step) never ages a run.
 */
const monotonicMs = Effect.map(Clock.monotonicTimeNanos, (nanos) => Number(nanos / 1_000_000n));

/**
 * Settings that cannot be read: the gate keeps the fixed limit of agents on this machine (the
 * capacity rule's fixed ceiling, `fixed` mode), never no limit.
 */
const UNREAD_SETTINGS: ServerSettingsValue = {
  ...DEFAULT_SERVER_SETTINGS,
  agentSlots: {
    ...DEFAULT_SERVER_SETTINGS.agentSlots,
    enabled: true,
    mode: "fixed",
    maxPerMachine: UNREAD_AGENT_CEILING,
    maxPerAccount: {},
    minFreeMemoryMb: 0,
  },
};

/** Names one `starting` entry; `release` or `started` with it. */
export type SlotToken = number;

export type SlotAcquire =
  /**
   * `token` is `null` when the gate is off or has no limit (nothing to release), unless the
   * capacity rule beside it keeps the start itself (`observe` mode).
   */
  | { readonly type: "allow"; readonly token: SlotToken | null }
  /** `message` is the text for an agent that asked (`slots_full`); `refusal` says why, for other routes. */
  | { readonly type: "refuse"; readonly message: string; readonly refusal: SlotRefusal };

/** Why `acquire` refused. */
export type SlotRefusal =
  /**
   * A limit is reached. `batch`: the call asked for more than one start (`alsoNeeds`); `free` of
   * the `needed` slots are free. `waitsOn`: a slot wait can be registered.
   */
  | {
      readonly type: "full";
      readonly decision: Extract<SlotDecision, { readonly type: "refuse" }>;
      readonly waitsOn: boolean;
      readonly batch?: { readonly needed: number; readonly free: number } | undefined;
    }
  /** The running agents could not be counted. */
  | { readonly type: "unread"; readonly problem: CountReadProblem }
  /** Its account is out of usage, or its turn after the reset has not come (`layer` only). */
  | SpentAccountHold.AccountWait;

/** Slots held by delivered slot waits, as the wait store keeps them (`reservedUntil`). */
export interface StoredReservations {
  /**
   * The live ones; read only while waits are on. Fails when the store (or the settings) cannot be
   * read: that is never an empty store.
   */
  readonly read: Effect.Effect<ReadonlyArray<SlotReservation>, WaitToolFailure>;
  /** The gate let the holder start an agent: clear the wait's `reservedUntil` (a write). */
  readonly used: (key: string) => Effect.Effect<void>;
}

/**
 * The live held slots, one read. `whole: false`: the wait store could not be read, so `held` is the
 * gate's memory only (a lower count, never a good read).
 */
interface HeldRead {
  readonly held: ReadonlyArray<SlotReservation>;
  readonly whole: boolean;
  /** Keys of holds whose wait was delivered (the store's): their thread was woken already. */
  readonly woken: ReadonlySet<string>;
}

/** One slot wait asking for a slot; `key` is its wait id. */
export interface SlotRequest {
  readonly key: string;
  readonly threadId: ThreadId;
  readonly account?: ProviderInstanceId | undefined;
  /**
   * The thread asks from its own run and is answered at once (a slot wait met when registered):
   * it needs no wake-up, so its hold counts no wake-up still to start (`pendingWakes`).
   */
  readonly awake?: boolean | undefined;
  /** When the wait was made: its place in the gate's one line (`SlotPlace`); else now. */
  readonly sinceMs?: number | undefined;
}

export type SlotGrant =
  /** Slots are off or have no limit: nothing to wait for, nothing held. */
  | { readonly type: "off" }
  /**
   * Free: held for the thread until `untilMs` (memory only). A thread holds at most one slot: a
   * slot it already held moves to this request once the grant is kept (`keep`), never added to.
   */
  | { readonly type: "granted"; readonly untilMs: number }
  /** A queued wake would spend its hold behind the current turn. Ask again once idle. */
  | { readonly type: "busy" }
  /** An earlier request of the same thread was granted in this call: asked again next time. */
  | { readonly type: "sameThread" }
  | { readonly type: "full"; readonly decision: Extract<SlotDecision, { readonly type: "refuse" }> }
  /** The running agents or the held slots cannot be counted now: never "free". */
  | { readonly type: "unread"; readonly message: string };

/** What `wait_list` shows while slots are on (agents running, starting or held). */
export interface SlotUsage {
  readonly machine: { readonly used: number; readonly max: number | null };
  readonly accounts: ReadonlyArray<{
    readonly id: ProviderInstanceId;
    readonly used: number;
    readonly max: number | null;
  }>;
  readonly freeMemoryMb: number | null;
}

/**
 * A start that asks again while refused (a wake-up, a scheduled run, a webhook delivery): its place
 * in the gate's one line, kept from its first ask, so a freed slot goes to the oldest waiter. It
 * leaves when allowed, by `leave`, or after `staleAfter` without asking (default `LINE_STALE`).
 */
export interface SlotPlace {
  readonly key: string;
  readonly staleAfter?: Duration.Input | undefined;
  /** How long a free slot is kept for it while it does not ask (default `LINE_HOLD`). */
  readonly holdFor?: Duration.Input | undefined;
  /** A longer offer only after a retry shows this caller comes back for its slot. */
  readonly retryHoldFor?: Duration.Input | undefined;
  /** A refused external wake needs a writer until the sender retries or its place lapses. */
  readonly reserveMemory?: boolean | undefined;
  /** The asker moves off a spent account itself: it is not held for usage (fork/spentAccountHold.ts). */
  readonly ownAccountRule?: boolean | undefined;
  /** When it became due (a scheduled run's due time, a stored delivery's): its age; else now. */
  readonly sinceMs?: number | undefined;
}

/** A waiter that has not asked again for this long has left the line (6 asks of 5 s). */
const LINE_STALE = Duration.seconds(30);
/**
 * A waiter a free slot is kept for holds it this long without asking again (3 asks of 5 s); then
 * the waiters behind it go first until it asks again. It keeps its place. A waiter that asks
 * seldom (a pull request watch: every 2 min) or that died so leaves no slot idle for long.
 */
export const LINE_HOLD = Duration.seconds(15);

/**
 * The stale and hold times of a waiter that asks once every `everyMs`: it misses up to two asks
 * before it leaves the line, and a slot kept for it lasts until its next ask (one it may just
 * miss too). Never shorter than the defaults.
 */
export const askedEvery = (everyMs: number) => ({
  staleMs: Math.max(Duration.toMillis(LINE_STALE), 3 * everyMs),
  holdMs: Math.max(Duration.toMillis(LINE_HOLD), 2 * everyMs),
});
/**
 * After the host kit gives no answer (dynamic slots D8), the gate does not ask it again for this
 * long: the gate's own rule decides alone meanwhile. A kit that hangs would otherwise cost every
 * start its full timeout, one after another under the gate's lock (heavy's own NOT OK hold works
 * the same way). The window starts when the failed ask ends.
 */
export const KIT_RETRY_AFTER = Duration.seconds(30);
/**
 * How long a kit `busy` answer may be reused in `acquire` for an ask at least as large, so a
 * burst of starts while the kit is busy does not spawn `heavy facts --fresh` once per caller under
 * the gate's lock. Never used to allow or on the first ask of a sweep. It starts when the answer is in: a
 * slow kit on a loaded machine is when the burst needs it most.
 */
export const KIT_BUSY_HOLD = Duration.seconds(1);
/**
 * Fork: the kit's learned agent costs and tier (`kitReading`) are asked again at most this often. A
 * filler on another machine reads them each pass; they change only when an agent run ends.
 */
export const KIT_COSTS_FRESH = Duration.seconds(60);
/**
 * Fork: the gate's own rule prices an agent kind at the kit's learned cost while the last reading
 * that gave it is at most this old; older (reads that stopped coming, a clock that went back): the
 * gate's own learned cost, as with no kit. While reads fail, the last good tier is kept as long.
 */
export const KIT_COSTS_MAX_AGE = Duration.minutes(5);
/** Starts noted in `fixed` mode before a sample reads the running agents to drop the ended ones. */
const NOTED_STARTS_MAX = 100;
const UNREAD_KIT: KitFacts.KitReading = { costs: {}, tier: "unknown" };

export interface SlotAcquireInput {
  readonly callerThreadId: ThreadId | null;
  readonly targetInstanceId: ProviderInstanceId;
  /**
   * More starts the caller makes right after this one (their instances, one entry each): allowed
   * only when all of them would be too. Only this start is taken; the others take their own later.
   */
  readonly alsoNeeds?: ReadonlyArray<ProviderInstanceId> | undefined;
  /**
   * A message into this existing thread. Shown with a run, it only queues: allowed, and counted
   * only while the thread shows no run (its run ended first; `queuedInto`). Idle, it is a start.
   * Unread, it refuses only where a count limit applies.
   */
  readonly intoThreadId?: ThreadId | undefined;
  /** The model the start runs on, when it is not the one of `intoThreadId` (a new thread's). */
  readonly model?: string | undefined;
  /**
   * A wake keeps the caller's hold. It counts against memory alongside the wake,
   * without charging a second fixed slot for the caller.
   */
  readonly keepsHeld?: boolean | undefined;
  /**
   * Its place in the line, for a start that asks again while refused. Without one the start asks
   * from the back of the line: it never takes a slot a waiter in line is owed.
   */
  readonly place?: SlotPlace | undefined;
  /** The capacity kind of the agent it starts (`kindOfRole`); absent: a writer. */
  readonly kind?: string | undefined;
}

/**
 * True only in upstream's replay tests, whose graph brings the gate along: no slot limit applies to
 * a wake there and no 30 s reading runs, as their clock jumps over years.
 */
export const Replay = Context.Reference<boolean>("t3/slots/SlotGate/Replay", {
  defaultValue: () => false,
});

export class SlotGate extends Context.Service<
  SlotGate,
  {
    /**
     * Allow or refuse one new agent on `targetInstanceId`. An allowed call counts as running at
     * once, so concurrent callers never get more slots than are free. `callerThreadId` is the
     * thread that starts it (its own run is not counted, and its held slot is used up), or `null`
     * for a start no thread asks for (a scheduled run, the owner's client, a linked machine).
     */
    readonly acquire: (input: SlotAcquireInput) => Effect.Effect<SlotAcquire>;
    /** The dispatch named the child: its entry ends as soon as the child shows a run. */
    readonly started: (token: SlotToken | null, childThreadId: ThreadId) => Effect.Effect<void>;
    /**
     * The dispatch ended (call it from a finalizer): free at once without a started child or with
     * `unused` (rejected, nothing queued); else counted for the start grace while it shows no run
     * (a queued `intoThreadId` message too). Calling it again does nothing more.
     */
    readonly release: (
      token: SlotToken | null,
      options?: { readonly unused?: boolean },
    ) => Effect.Effect<void>;
    /** The wait service gives the gate the slots its store holds (once, when it starts). */
    readonly attachReservations: (stored: StoredReservations) => Effect.Effect<void>;
    /**
     * Slot waits ask for slots, oldest first: each one granted is held for its thread at once, so
     * the next request (and every other thread's delegation) counts it.
     */
    readonly grant: (
      requests: ReadonlyArray<SlotRequest>,
    ) => Effect.Effect<ReadonlyArray<SlotGrant>>;
    /**
     * Grants that were written: a slot their thread held before is used up now (memory, and
     * cleared in the store). Until then a re-ask only hides it, so a stop half-way keeps it.
     */
    readonly keep: (keys: ReadonlyArray<string>) => Effect.Effect<void>;
    /**
     * Grants that were not kept (the wait was cancelled, or its write failed) hold nothing; a slot
     * the thread held before counts again.
     */
    readonly drop: (keys: ReadonlyArray<string>) => Effect.Effect<void>;
    /**
     * When a granted slot wait's in-memory hold ends (epoch ms), or `null` when it expired, was
     * used, was dropped, or was lost on restart. Used by wait delivery so a late wake never claims
     * a slot is still held.
     */
    readonly heldUntil: (key: string) => Effect.Effect<number | null>;
    /** Waiters that no longer need a slot (gone, answered, stopped) leave the line now. */
    readonly leave: (keys: ReadonlyArray<string>) => Effect.Effect<void>;
    /**
     * Every slot wait still waiting, by key (the wait service's whole list, at each sweep): any
     * other slot wait in the line ended (met, cancelled, handed over) and leaves it.
     */
    readonly slotWaitsWaiting: (keys: ReadonlyArray<string>) => Effect.Effect<void>;
    /** The line's keys, oldest first (waiters that went stale are left out). */
    readonly line: Effect.Effect<ReadonlyArray<string>>;
    /** How many places memory keeps, stale ones not dropped yet too (dropped at every ask). */
    readonly lineKept: Effect.Effect<number>;
    /**
     * For `wait_list`: null while slots are off, or when the running agents or the held slots
     * cannot be read.
     */
    readonly usage: Effect.Effect<SlotUsage | null>;
    /** For `wait_list`: the capacity rule beside the gate (`observe`) or deciding (`enforce`). */
    readonly observed: Effect.Effect<SlotRuleStatus | null>;
    /**
     * Fork: the host kit's learned cost per start of each agent kind and its tier (`heavy facts`),
     * as last read; no costs and tier `unknown` before its first answer. Never waits on the kit: a
     * read older than `KIT_COSTS_FRESH`, or one that failed, wakes a read in the background, which
     * the next call gets. A failed read replaces nothing good for `KIT_COSTS_MAX_AGE`.
     */
    readonly kitReading: Effect.Effect<KitFacts.KitReading>;
  }
>()("t3/slots/SlotGate") {}

/**
 * The longest the count read may take; after it the read counts as failed (a delegation that needs
 * the count is refused). A normal read takes well under 1 s, even with about 1M stored runs.
 */
export const COUNT_READ_TIMEOUT = Duration.seconds(5);

/** Why the running agents could not be counted: the read failed (or crashed), or took too long. */
export type CountReadProblem = "error" | "timeout";

/**
 * A delegation that needs the count while it cannot be read is refused, never let through on the
 * memory floor alone. Sent with the gate's other refusals (`slots_full`).
 */
export const countUnreadRefusalText = (problem: CountReadProblem): string =>
  "No agent was started: the slot gate could not read the thread list " +
  (problem === "timeout"
    ? `(the read took longer than ${Duration.toSeconds(COUNT_READ_TIMEOUT)} seconds)`
    : "(the read failed with an error)") +
  ", so it cannot count the running agents. Try again in a moment, or do the work yourself.";

/** One count read: the running agents and the threads that show a run, or why it failed. */
type CountRead =
  | {
      readonly type: "read";
      readonly running: ReadonlyArray<RunningAgent>;
      readonly visible: ReadonlySet<string>;
    }
  | { readonly type: "unread"; readonly problem: CountReadProblem };

/** One waiter in the line. `instanceId` null: a slot wait with no account (the machine only). */
interface LineEntry {
  readonly key: string;
  /** A route's wake-up, or a slot wait (granted only on a whole read of the held slots). */
  readonly kind: "wake" | "slotWait";
  readonly threadId: string;
  /** The account of its last ask: a thread moved to another account is modelled on that one. */
  instanceId: string | null;
  /** The capacity kind of its last ask (a slot wait's: none, a writer). */
  askKind: string | undefined;
  readonly sinceMs: number;
  /** Joins at the same time keep their order. */
  readonly order: number;
  lastAskMs: number;
  staleMs: number;
  /** How long a free slot is kept for it while it does not ask (`LINE_HOLD`). */
  holdMs: number;
  /** Since when a free slot is kept for it, untouched by its own ask since; `null`: none is. */
  offeredAtMs: number | null;
  /** True only for a slot wait registered from an already-running thread (`awake: true`). */
  awake: boolean;
  /** When the host kit last refused this waiter (`null`: not refused by the kit). */
  kitRefusedAtMs: number | null;
  memoryReserved: boolean;
}

/** Whether a slot wait is idle and will start its own wake-up run beside the agent it starts. */
const needsIdleWake = (
  threadId: string,
  awake: boolean,
  visible: ReadonlySet<string>,
  kept: ReadonlyArray<StartingEntry>,
): boolean =>
  !awake &&
  !visible.has(threadId) &&
  !kept.some((entry) => entry.childThreadId === threadId || entry.queuedInto === threadId);

/**
 * Adds `extraWriters` wake-up writers to `limits.capacity` alone (never inflating fixed count
 * limits): shared by `grantLocked` and `lineAhead` so both test idle slot waits identically.
 */
const withExtraCapacityWriters = (
  limits: SlotLimits,
  extraWriters: number,
  nowMs: number,
): SlotLimits => {
  const ownCapacity = limits.capacity;
  if (ownCapacity === undefined || extraWriters <= 0) return limits;
  const extras = Array.from({ length: extraWriters }, (_, index) => ({
    token: -2_000 - index,
    instanceId: "",
    atMs: nowMs,
  }));
  return {
    ...limits,
    capacity: (ask) => ownCapacity({ ...ask, starting: [...ask.starting, ...extras] }),
  };
};

/**
 * A promised start was let through once and counted against every start since, so free memory that
 * only moved a little between two readings does not refuse it. `spareMb`: free with all but this
 * start paid; below zero something that did not ask took more, and it waits.
 */
const keepsPromise = (spareMb: number | null | undefined) =>
  spareMb !== null && spareMb !== undefined && spareMb >= 0;

/** How long a started wake-up stays booked: its processes show in the kit's reading within it. */
const WAKE_SEEN_AFTER = Duration.seconds(15);

const encodeBookings = (bookings: ReadonlyArray<KitBooking>) =>
  bookings.map(({ holder, mb, untilMs }) => `${mb} ${untilMs} ${holder}`).join("\n");
const NO_BOOKINGS = encodeBookings([]);

const kindOf = (input: SlotAcquireInput) => (input.kind === undefined ? {} : { kind: input.kind });

const staleMsOf = (place: SlotPlace) =>
  Duration.toMillis(Duration.fromInputUnsafe(place.staleAfter ?? LINE_STALE));
const holdMsOf = (place: SlotPlace, retry: boolean) =>
  Duration.toMillis(
    Duration.fromInputUnsafe(
      (retry ? place.retryHoldFor : undefined) ?? place.holdFor ?? LINE_HOLD,
    ),
  );

/**
 * A count refusal says how many of its `used` are waiters in line ahead of it (`inLine`), as
 * `wait_list` shows only what runs, starts or is held.
 */
const withLine = (
  refused: Extract<SlotDecision, { readonly type: "refuse" }>,
  ahead: ReadonlyArray<StartingEntry>,
): Extract<SlotDecision, { readonly type: "refuse" }> => {
  const inLine =
    refused.rule === "machine"
      ? ahead.length
      : refused.rule === "account"
        ? ahead.filter((entry) => entry.instanceId === refused.instanceId).length
        : 0;
  return inLine === 0 ? refused : { ...refused, inLine };
};

const make = Effect.gen(function* () {
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const activeRunShells = yield* ActiveRunShells.ActiveRunShells;
  const hostResources = yield* HostResources.HostResources;
  const semaphore = yield* Semaphore.make(1);
  const entries = yield* Ref.make<ReadonlyArray<StartingEntry>>([]);
  const nextToken = yield* Ref.make<SlotToken>(1);
  /** Slots granted to slot waits (memory only; lost on a restart, which costs one more wait). */
  const held = yield* Ref.make<ReadonlyArray<SlotReservation>>([]);
  /** Keys used up, until their end: the store's copy stops counting even if clearing it failed. */
  const usedKeys = new Map<string, number>();
  /**
   * A re-ask's grant not kept yet, by its key: the thread's earlier holds, hidden (they count only
   * against their own account, see `hiddenHeld`) but not used up, so a grant that is dropped gives
   * them back.
   */
  const replacing = new Map<string, ReadonlyArray<SlotReservation>>();
  const hiddenKeys = () =>
    new Set([...replacing.values()].flatMap((olds) => olds.map((old) => old.key)));
  let stored: StoredReservations | null = null;
  /** Holds granted to a thread that asked from its own run (`awake`), by key, until their end. */
  const awakeKeys = new Map<string, number>();
  /**
   * Threads started while the wait store could not be read: the next good read uses their stored
   * holds up and clears this. A counted grant needs a good read (or waits off, which clears this),
   * so none comes in between; an uncounted one may, and counts against nothing.
   */
  const unreadStarts = new Set<string>();
  /**
   * Stored holds that a good read used up for `unreadStarts`, not yet cleared in the store. Cleared
   * outside the semaphore by the next acquire, grant or usage (`clearUsedLater`), as `acquire`
   * clears its own; a key leaves only after its write was tried, so a call cut off half-way leaves
   * it for the next one (clearing twice changes nothing). Lost on a restart, like `unreadStarts`.
   */
  const usedLater = new Set<string>();
  /** Why the store last could not be read; warned once until the reason changes or a read works. */
  let storeProblem: string | null = null;
  /**
   * The one line of starts that wait for a slot, by key: every route's waiter (`SlotPlace`) and
   * every slot wait (`grant`), oldest first. Memory only: after a restart each waiter joins again
   * at its next ask (a slot wait at its own age).
   */
  const line = new Map<string, LineEntry>();
  let lineOrder = 0;

  /** Joins the line, or keeps the place it has (asked again). */
  const joinLine = (entry: {
    readonly key: string;
    readonly kind: LineEntry["kind"];
    readonly threadId: string;
    readonly instanceId: string | null;
    readonly askKind?: string | undefined;
    readonly awake?: boolean | undefined;
    readonly sinceMs: number;
    readonly nowMs: number;
    readonly staleMs: number;
    readonly holdMs: number;
  }): LineEntry => {
    const seen = line.get(entry.key);
    if (seen !== undefined) {
      seen.lastAskMs = entry.nowMs;
      seen.instanceId = entry.instanceId;
      seen.askKind = entry.askKind;
      seen.awake = entry.awake === true;
      seen.staleMs = entry.staleMs;
      seen.holdMs = entry.holdMs;
      // It came back: a slot kept for it is its own ask's now, and the kit is asked again.
      seen.offeredAtMs = null;
      seen.kitRefusedAtMs = null;
      return seen;
    }
    const joined: LineEntry = {
      key: entry.key,
      kind: entry.kind,
      threadId: entry.threadId,
      instanceId: entry.instanceId,
      askKind: entry.askKind,
      sinceMs: entry.sinceMs,
      order: lineOrder++,
      lastAskMs: entry.nowMs,
      staleMs: entry.staleMs,
      holdMs: entry.holdMs,
      offeredAtMs: null,
      awake: entry.awake === true,
      kitRefusedAtMs: null,
      memoryReserved: false,
    };
    line.set(entry.key, joined);
    return joined;
  };

  const isStale = (entry: LineEntry, nowMs: number) => nowMs - entry.lastAskMs > entry.staleMs;
  /** A waiter that stopped asking has left the line: dropped at every ask, whatever the limits. */
  const pruneLine = (nowMs: number) => {
    for (const [key, entry] of line) if (isStale(entry, nowMs)) line.delete(key);
  };
  /** The live line, oldest first. */
  const lineInOrder = (nowMs: number) => {
    pruneLine(nowMs);
    return [...line.values()].sort(
      (left, right) => left.sinceMs - right.sinceMs || left.order - right.order,
    );
  };
  /** The waiters ahead of `threadId`'s oldest place (one thread, one place in line). */
  const beforeThread = (ordered: ReadonlyArray<LineEntry>, threadId: string) => {
    const first = ordered.findIndex((entry) => entry.threadId === threadId);
    return first < 0 ? ordered : ordered.slice(0, first);
  };

  /**
   * The waiters ahead of a start, oldest first, as starts: each that would get a slot now keeps it
   * from those behind; one that would not (its account full) holds none. Left out: the asker's own
   * thread, a thread that shows a run (it only queues), one counted already (held, or named), and
   * one a slot was kept for longer than its hold without it asking (`LINE_HOLD`).
   */
  const lineAhead = (input: {
    /** What the asker itself starts (`startsMb`). */
    readonly askMb: number;
    readonly ahead: ReadonlyArray<LineEntry>;
    readonly threadId: string | null;
    readonly limits: SlotLimits;
    readonly running: ReadonlyArray<RunningAgent>;
    readonly visible: ReadonlySet<string>;
    readonly kept: ReadonlyArray<StartingEntry>;
    readonly held: HeldRead;
    readonly accountOnly: (threadId: string) => ReadonlyArray<SlotReservation>;
    readonly freeMemoryBytes: number | null;
    readonly nowMs: number;
  }): { readonly taken: ReadonlyArray<StartingEntry>; readonly extraWakes: number } => {
    const counted = new Set<string>([
      ...input.held.held.map((reservation) => reservation.threadId),
      ...input.kept.flatMap((entry) =>
        [entry.childThreadId, entry.queuedInto].filter((id) => id !== undefined),
      ),
    ]);
    if (input.threadId !== null) counted.add(input.threadId);
    const taken: Array<StartingEntry> = [];
    let extraWakes = 0;
    for (const entry of input.ahead) {
      // A handoff can run between retries. Neither it nor a new job under this receiver
      // delivers the external message. Keep just its writer in both memory checks.
      const reserved = entry.memoryReserved && input.limits.enforce === true;
      if (counted.has(entry.threadId) || input.visible.has(entry.threadId)) {
        if (reserved) extraWakes += 1;
        continue;
      }
      // A slot wait is granted only when the held slots read whole: until then it takes none.
      if (entry.kind === "slotWait" && !input.held.whole) continue;
      const idleWait =
        entry.kind === "slotWait" &&
        needsIdleWake(entry.threadId, entry.awake, input.visible, input.kept);
      // The host kit refused it and it has not asked again: only a smaller ask, which the kit may
      // still admit, passes it. One as large waits behind it. Leave `offeredAtMs` alone so smaller
      // asks neither reset an active hold nor revive an expired one.
      if (
        input.limits.enforce === true &&
        !reserved &&
        entry.kitRefusedAtMs !== null &&
        input.askMb < startsMb(entry.askKind, idleWait ? 1 : 0, input.nowMs)
      ) {
        continue;
      }
      // A slot kept for it that it did not come back for: the next waiter goes (till it asks).
      if (!reserved && entry.offeredAtMs !== null && input.nowMs - entry.offeredAtMs > entry.holdMs)
        continue;
      counted.add(entry.threadId);
      const others = onePerThread(
        input.held.held.filter((reservation) => reservation.threadId !== entry.threadId),
      );
      const baseLimits =
        entry.instanceId === null ? { ...input.limits, account: () => null } : input.limits;
      const entryLimits = withExtraCapacityWriters(
        baseLimits,
        extraWakes + (idleWait ? 1 : 0),
        input.nowMs,
      );
      const decision = slotDecision({
        limits: entryLimits,
        running: input.running.filter((agent) => agent.threadId !== entry.threadId),
        starting: [
          ...input.kept,
          ...pendingWakes(others, input.visible, input.kept, input.held.woken),
          ...taken,
        ],
        reservations: others,
        accountOnly: input.accountOnly(entry.threadId),
        targetInstanceId: entry.instanceId ?? "",
        freeMemoryBytes: input.freeMemoryBytes,
        kind: entry.askKind,
      });
      if (decision.type === "allow") {
        taken.push({
          token: -10_000 - taken.length,
          instanceId: entry.instanceId ?? "",
          atMs: input.nowMs,
          childThreadId: entry.threadId,
          ...(entry.askKind === undefined ? {} : { kind: entry.askKind }),
        });
        if (idleWait && input.limits.capacity !== undefined) extraWakes += 1;
        entry.offeredAtMs ??= input.nowMs;
      } else {
        if (reserved && (decision.rule === "capacity" || decision.rule === "memory"))
          extraWakes += 1;
        entry.offeredAtMs = null;
      }
    }
    return { taken, extraWakes };
  };

  /**
   * The one count read in flight, joined by every caller that needs the count while it runs.
   * `startedAtMs`: an answer later than COUNT_READ_TIMEOUT after it is no count. `stopped`: stopped
   * at a caller's timeout. Cleared when the read ends, any way, so an ended read refuses no one.
   */
  let inFlight: {
    readonly fiber: Fiber.Fiber<OrchestrationV2ThreadShellSnapshot, unknown>;
    readonly startedAtMs: number;
    stopped: boolean;
  } | null = null;
  /** Check and set of the marker as one step: a scheduler yield in between starts no second read. */
  const startLock = yield* Semaphore.make(1);

  /** The read in flight, or a new one; no interruption in between, so one is never lost. */
  const sharedRead = startLock.withPermits(1)(
    Effect.suspend(() => {
      if (inFlight !== null) return Effect.succeed(inFlight);
      return Effect.gen(function* () {
        const startedAtMs = yield* Clock.currentTimeMillis;
        const fiber = yield* Effect.forkDetach(activeRunShells.read);
        const flight = { fiber, startedAtMs, stopped: false };
        inFlight = flight;
        // Called at once if the read already ended.
        fiber.addObserver(() => {
          if (inFlight === flight) inFlight = null;
        });
        return flight;
      });
    }),
  );

  /**
   * Threads with an active run, or why they cannot be read in time (an empty list is a good read).
   * The read's fiber starts interruptible, so the timeout stops it even in an uninterruptible
   * acquire. A caller cut off while it waits leaves the read to the others; the mask keeps it from
   * being cut off between the fork and the marker (a read the next caller could not see).
   */
  /**
   * The problem last logged while the count stays unreadable, so a count unreadable for hours logs
   * once (and once more when its problem changes or it reads again), not on every read.
   */
  let unreadLogged: "timeout" | "error" | "crash" | null = null;
  const logUnread = (problem: "timeout" | "error" | "crash", log: Effect.Effect<void>) =>
    Effect.suspend(() => {
      if (unreadLogged === problem) return Effect.void;
      unreadLogged = problem;
      return log;
    });
  const logReadAgain = Effect.suspend(() => {
    if (unreadLogged === null) return Effect.void;
    unreadLogged = null;
    return Effect.logInfo("agent slots: running agents can be counted again");
  });

  const readCount: Effect.Effect<CountRead> = Effect.uninterruptibleMask((restore) =>
    Effect.gen(function* () {
      const flight = yield* sharedRead;
      const exit = yield* restore(
        Fiber.await(flight.fiber).pipe(Effect.timeout(COUNT_READ_TIMEOUT)),
      ).pipe(
        Effect.catch(() =>
          Effect.sync(() => {
            flight.stopped = true;
            flight.fiber.interruptUnsafe();
            return null;
          }),
        ),
      );
      // An answer later than the limit after the read started (joined from a read whose starter
      // was cut off) is as old as a timed-out one: never a count.
      const late =
        exit !== null &&
        Exit.isSuccess(exit) &&
        (yield* Clock.currentTimeMillis) - flight.startedAtMs >
          Duration.toMillis(COUNT_READ_TIMEOUT);
      if (exit === null || late) {
        yield* logUnread(
          "timeout",
          Effect.logWarning("agent slots: running agents could not be counted", {
            problem: "timeout",
          }),
        );
        return { type: "unread", problem: "timeout" } satisfies CountRead;
      }
      if (Exit.isSuccess(exit)) {
        yield* logReadAgain;
        const threads = [...exit.value.threads, ...exit.value.archivedThreads];
        return {
          type: "read",
          running: runningAgents(threads, null),
          visible: visibleRunThreadIds(threads),
        } satisfies CountRead;
      }
      // A read that ended by an interruption is a failed read too, never the caller's interruption:
      // "timeout" when a caller stopped it at the timeout, "error" when it interrupted itself.
      const problem: CountReadProblem =
        Cause.hasInterruptsOnly(exit.cause) && flight.stopped ? "timeout" : "error";
      // A bug in the count read (a defect, not a failure) is a failed read too.
      yield* Cause.hasDies(exit.cause)
        ? logUnread(
            "crash",
            Effect.logWarning("agent slots: counting running agents crashed", {
              cause: exit.cause,
            }),
          )
        : logUnread(
            problem,
            Effect.logWarning("agent slots: running agents could not be counted", {
              problem,
              cause: exit.cause,
            }),
          );
      return { type: "unread", problem } satisfies CountRead;
    }),
  );

  /** The count, or `undefined` when it cannot be read (slot waits and `wait_list`: never "free"). */
  const readRunning = readCount.pipe(
    Effect.map((read) => (read.type === "read" ? read : undefined)),
  );

  const observer = yield* makeSlotObserver(readRunning);

  /**
   * `enforce`: the rule's state, memory only, stepped by every reading (the timer's and each
   * decision's). A restart starts at `ENFORCE_START`: "elevated" until calm readings, and in the
   * fallback (fixed ceilings), so nothing is kept that a stop half-way could leave wrong.
   */
  let ruleState: EnforceState = ENFORCE_START;
  /** The last tier read (`full` lifts the ceilings); `basic` until one is. */
  let tier: EnforceTier = "basic";
  /** Readings failed long enough that agents are counted against the fixed limit: warned once. */
  let unreadWarned = false;
  let enforced: { readonly last: SlotRuleObservation | null; readonly decided: number } = {
    last: null,
    decided: 0,
  };
  /** The kinds of children the gate started, while they run or start; any other agent: a writer. */
  const kinds = new Map<string, string>();
  /**
   * Where each kept kind is told to the child's agent scope (`markKind`), so its unit name carries
   * it and the host kit learns each kind from the same runs (dynamic slots D5). None: nothing told.
   */
  const agentScope = Option.getOrUndefined(yield* Effect.serviceOption(AgentScope));
  const markKind = (threadId: string, kind: string | undefined) =>
    agentScope?.markKind?.(threadId, kind) ?? Effect.void;
  /**
   * The highest memory demand read of each of those children while it runs (MB, by thread), and
   * when its demand was first and last read (`monotonicMs`).
   */
  const runPeaks = new Map<
    string,
    { readonly mb: number; readonly firstMs: number; readonly lastMs: number }
  >();
  /**
   * When each active run started (monotonic; memory only) and whether its own scope was ever read.
   * The age counts only where the scope's own is not known (a shared scope, no scopes).
   */
  const runStarts = new Map<
    string,
    {
      runId: string | undefined;
      readonly kind: string;
      readonly startedAtMs: number;
      /** The gate let it start; false: it ran already when this server began (or none did). */
      readonly gateStarted: boolean;
      measured: boolean;
    }
  >();
  /** Monotonic allow time by start token, moved to `pendingStartMono` when its thread is named. */
  const tokenStartMono = new Map<number, number>();
  /** Monotonic allow time for a gate-started thread not yet seen in `runStarts`. */
  const pendingStartMono = new Map<string, number>();

  const noteRunning = (
    running: ReadonlyArray<{ readonly threadId: string; readonly runId?: string }> | undefined,
    demand: ReadonlyMap<string, number | null> | undefined,
    readMs: number,
  ) => {
    if (running === undefined) return;
    for (const agent of running) {
      const measured = (demand?.get(agent.threadId) ?? null) !== null;
      const prev = runStarts.get(agent.threadId);
      const gateAt = pendingStartMono.get(agent.threadId);
      if (gateAt !== undefined) pendingStartMono.delete(agent.threadId);
      if (
        prev === undefined ||
        gateAt !== undefined ||
        (agent.runId !== undefined && prev.runId !== undefined && prev.runId !== agent.runId)
      ) {
        runStarts.set(agent.threadId, {
          runId: agent.runId,
          kind: knownKind(kinds.get(agent.threadId)),
          startedAtMs: gateAt ?? readMs,
          gateStarted: gateAt !== undefined,
          measured,
        });
      } else {
        if (prev.runId === undefined && agent.runId !== undefined) prev.runId = agent.runId;
        if (measured) prev.measured = true;
      }
    }
  };

  /**
   * `AGENT_SETTLE_MS` not over: by the age of its own scope, or (when this gate started its present
   * run) on the monotonic clock since it started (covers a reused scope and a forward clock jump).
   * Without a scope age, falls back to when its run was first seen.
   */
  const isStarting = (
    threadId: string,
    read: { readonly startedAtMs: ReadonlyMap<string, number | null> } | null,
    readMs: number,
    nowMs: number,
  ): boolean => {
    const start = runStarts.get(threadId);
    if (start?.gateStarted === true && readMs - start.startedAtMs < AGENT_SETTLE_MS) return true;
    const madeAtMs = read?.startedAtMs.get(threadId) ?? null;
    if (madeAtMs !== null) return nowMs - madeAtMs < AGENT_SETTLE_MS;
    return start === undefined || readMs - start.startedAtMs < AGENT_SETTLE_MS;
  };

  /**
   * The running agents the kit cannot see, for its `--pending`: started by this gate, still
   * `starting`, with no scope of their own read yet. One whose scope was read is in the kit's own reading (asked `fresh`), so it is never
   * counted in both. On macOS the kit sees every agent by its processes.
   */
  const pendingRunningForKit = (
    running: ReadonlyArray<{ readonly threadId: string }>,
    readMs: number,
    nowMs: number,
  ): ReadonlyArray<{ readonly kind: string }> =>
    kitTierHeld(nowMs) === "macos"
      ? []
      : running.flatMap(({ threadId }) => {
          const start = runStarts.get(threadId);
          const unseen = start !== undefined && start.gateStarted && !start.measured;
          return unseen && isStarting(threadId, null, readMs, nowMs) ? [{ kind: start.kind }] : [];
        });
  /**
   * The peaks of their finished runs, by kind: the agent costs are learned from them (dynamic slots
   * D5). Kept in `agent-peaks.json` when the gate has the file (the server's `layer`; a test gate
   * over `layerOver` without it keeps them in memory only), so a restart goes on from them.
   */
  const peaksFile = yield* Effect.serviceOption(AgentPeaksFile.AgentPeaksFile);
  let agentPeaks: AgentPeaks = Option.isSome(peaksFile)
    ? yield* peaksFile.value.load(CAPACITY_RULE)
    : {};
  /**
   * The host kit (dynamic slots D8; the server's `layer` has it, a test gate over `layerOver` only when it
   * gives one): in `enforce`, a start the gate's own rule lets through also needs the kit's free.
   */
  const kit = Option.getOrUndefined(yield* Effect.serviceOption(KitFacts.KitFacts));
  /** The kit gave no answer at its last ask (warned once until it answers again). */
  let kitUnavailable = false;
  /** While the kit gives no answer: not asked again before this time (`KIT_RETRY_AFTER`). */
  let kitRetryAtMs = 0;
  /**
   * Last kit `busy` refusal (monotonic time + total asked MB), reused in `acquire` for at most
   * `KIT_BUSY_HOLD` for an ask at least as large; cleared on `free`, `unavailable`, or leaving
   * `enforce` mode.
   */
  let kitBusy: {
    readonly atMonoMs: number;
    readonly mb: number;
    readonly detail: string;
    readonly said: SlotKitObservation;
  } | null = null;

  /**
   * A decision only wakes the writer, a fiber of its own that writes the newest peaks (the whole
   * history) one write at a time, so a slow or hung disk never delays an admission. A stop writes
   * what is still new within `PEAKS_SAVE_ON_STOP_TIMEOUT`; a crash leaves the file runs behind.
   */
  const wakeWriter = yield* Queue.sliding<void>(1);
  if (Option.isSome(peaksFile)) {
    const file = peaksFile.value;
    const writing = yield* Semaphore.make(1);
    /** The peaks on disk (or read from it): the newest are written only when they differ. */
    let written = agentPeaks;
    /** A failed write leaves `written` behind: the next wake (a 30 s sample at the latest) or the stop tries again. */
    const writeNewest = Effect.suspend(() => {
      const peaks = agentPeaks;
      return peaks === written
        ? Effect.void
        : file.save(peaks).pipe(
            Effect.tap((kept) =>
              Effect.sync(() => {
                if (kept) written = peaks;
              }),
            ),
          );
    }).pipe(writing.withPermits(1));
    yield* Queue.take(wakeWriter).pipe(
      Effect.andThen(writeNewest),
      Effect.forever,
      Effect.forkScoped,
    );
    // Added after the writer, so it runs first at a stop: the writer's write ends, then this one.
    yield* Effect.addFinalizer(() =>
      writeNewest.pipe(
        Effect.timeout(PEAKS_SAVE_ON_STOP_TIMEOUT),
        Effect.catchCause((cause) =>
          Effect.logWarning(
            "agent slots: the newest learned agent costs could not be kept on disk before the stop",
            { cause },
          ),
        ),
      ),
    );
  }

  /** The last tier the kit named, and when; null: none yet. */
  let kitTier: { readonly atMs: number; readonly tier: string } | null = null;
  /** The last cost the kit gave each kind, and when: one kind's cut answer keeps its earlier cost. */
  let kitCostsGiven: Readonly<Record<string, { readonly atMs: number; readonly mb: number }>> = {};
  /** What the kit measured all agents to grow together, and when; null: its last answer had none. */
  let kitGrowth: {
    readonly atMs: number;
    readonly points: Pick<KitFacts.KitReading, "agentGrowth" | "startGrowth">;
  } | null = null;
  /** When a read last counted as an answer (asked again after `KIT_COSTS_FRESH`); null: ask at once. */
  let kitReadAtMs: number | null = null;
  /** Whether the last read named no tier. */
  let kitMissed = false;
  /** Whether `atMs` is at most `KIT_COSTS_MAX_AGE` before `nowMs` (no: a clock that went back). */
  const kitHolds = (atMs: number, nowMs: number) =>
    nowMs >= atMs && nowMs - atMs <= Duration.toMillis(KIT_COSTS_MAX_AGE);
  const kitFresh = (nowMs: number) =>
    kitReadAtMs !== null &&
    nowMs >= kitReadAtMs &&
    nowMs - kitReadAtMs < Duration.toMillis(KIT_COSTS_FRESH);
  const kitCostsHeld = (nowMs: number): KitFacts.KitReading["costs"] =>
    Object.fromEntries(
      Object.entries(kitCostsGiven).flatMap(([kind, { atMs, mb }]) =>
        kitHolds(atMs, nowMs) ? [[kind, mb] as const] : [],
      ),
    );
  /**
   * An old tier with no failed read after it is still given: nobody asked for a while, and
   * `unknown` would refuse the first ask after every quiet time.
   */
  const kitTierHeld = (nowMs: number) =>
    kitTier !== null && (!kitMissed || kitHolds(kitTier.atMs, nowMs))
      ? kitTier.tier
      : UNREAD_KIT.tier;
  /** It, for the gate's own rule, as long as a learned cost holds; none: today's rule. */
  const kitGrowthHeld = (nowMs: number): Pick<KitFacts.KitReading, "agentGrowth" | "startGrowth"> =>
    kitGrowth !== null && kitHolds(kitGrowth.atMs, nowMs) ? kitGrowth.points : {};
  const keepKitReading = (reading: KitFacts.KitReading, nowMs: number) => {
    kitMissed = reading.tier === UNREAD_KIT.tier;
    if (!kitMissed) kitTier = { atMs: nowMs, tier: reading.tier };
    // Any answer without it ends it (the mode was set back); a failed read leaves it.
    if (reading.agentGrowth !== undefined) {
      const { agentGrowth, startGrowth } = reading;
      const points = { agentGrowth, ...(startGrowth === undefined ? {} : { startGrowth }) };
      kitGrowth = { atMs: nowMs, points };
    } else if (!kitMissed || Object.keys(reading.costs).length > 0) kitGrowth = null;
    kitCostsGiven = {
      // `none` is an answer: the kit is gone, and its costs with it.
      ...(reading.tier === "none" ? {} : kitCostsGiven),
      ...Object.fromEntries(
        Object.entries(reading.costs).map(([kind, mb]) => [kind, { atMs: nowMs, mb }] as const),
      ),
    };
    // A kit too old to name a tier has answered when it gives costs.
    const answered =
      !kitMissed ||
      (kitTierHeld(nowMs) === UNREAD_KIT.tier && Object.keys(reading.costs).length > 0);
    kitReadAtMs = answered ? nowMs : null;
  };
  const wakeKitReading = yield* Queue.sliding<void>(1);
  if (kit !== undefined) {
    const agentKinds = Object.keys(CAPACITY_RULE.kinds).filter(
      (kind) => CAPACITY_RULE.kinds[kind]?.group === "agent",
    );
    // One read at a time; wakes while it runs fold into one, and a fresh answer is not read again.
    const readKitReading = Effect.gen(function* () {
      if (kitFresh(yield* Clock.currentTimeMillis)) return;
      const reading = yield* kit
        .reading(agentKinds)
        .pipe(Effect.catchCause(() => Effect.succeed(UNREAD_KIT)));
      keepKitReading(reading, yield* Clock.currentTimeMillis);
    });
    yield* Queue.take(wakeKitReading).pipe(
      Effect.andThen(readKitReading),
      Effect.forever,
      Effect.forkScoped,
    );
  }

  /**
   * Held slots as the host has them: memory the kit keeps from every other start, so heavy's
   * queue cannot take what a slot wait promised. By thread, until when; `wakeUntilMs`: its wake-up's
   * too. A hold not in it is known to this gate alone and goes to the kit as a pending start.
   */
  let booked: ReadonlyMap<string, { readonly untilMs: number; readonly wakeUntilMs: number }> =
    new Map();
  /** The bookings last written (`null`: none yet, or the last write failed). */
  let bookedText: string | null = null;
  /**
   * The wake-up a hold was granted with, by thread: `null` until it starts, then until when it is
   * booked, for the seconds before the kit sees its processes.
   */
  const bookedWakes = new Map<string, number | null>();
  const isBooked = (threadId: string, nowMs: number) =>
    (booked.get(threadId)?.untilMs ?? 0) > nowMs;
  const isWakeBooked = (threadId: string | undefined, nowMs: number) =>
    threadId !== undefined && (booked.get(threadId)?.wakeUntilMs ?? 0) > nowMs;

  /**
   * Makes the host's bookings those of `holds` (none outside `enforce`): a writer each until the
   * hold ends, and one for a wake-up still to come. Whether they are there now. Writes only a
   * change. Under the semaphore.
   */
  const syncBookings = Effect.fn("SlotGate.syncBookings")(function* (
    holds: ReadonlyArray<SlotReservation>,
    nowMs: number,
  ) {
    const live = onePerThread(holds).filter((hold) => hold.untilMs > nowMs);
    const next = new Map(
      live.map((hold) => {
        const wake = bookedWakes.get(hold.threadId);
        const wakeUntilMs =
          wake === undefined ? 0 : wake === null ? hold.untilMs : Math.min(wake, hold.untilMs);
        return [hold.threadId as string, { untilMs: hold.untilMs, wakeUntilMs }] as const;
      }),
    );
    for (const threadId of bookedWakes.keys()) {
      if (!next.has(threadId)) bookedWakes.delete(threadId);
    }
    if (kit?.book === undefined) return false;
    const mb = startMb(WRITER_KIND, nowMs);
    const bookings = [...next].flatMap(([holder, { untilMs, wakeUntilMs }]): Array<KitBooking> => [
      { holder, mb, untilMs },
      ...(wakeUntilMs > nowMs ? [{ holder, mb, untilMs: wakeUntilMs }] : []),
    ]);
    const text = encodeBookings(bookings);
    if (text === bookedText) return true;
    const written = yield* kit.book(bookings);
    booked = written ? next : new Map();
    bookedText = written ? text : null;
    return written;
  });

  /**
   * The kit's learned agent costs for a decision at `nowMs`, never waiting for the kit: each kind's
   * last one while at most `KIT_COSTS_MAX_AGE` old, else none (the gate's own cost). A reading older
   * than `KIT_COSTS_FRESH` or failed wakes a new one in the background, which a later decision gets.
   */
  const kitCostsAt = Effect.fn("SlotGate.kitCostsAt")(function* (nowMs: number) {
    if (kit === undefined) return undefined;
    if (!kitFresh(nowMs)) yield* Queue.offer(wakeKitReading, undefined);
    return kitCostsHeld(nowMs) satisfies KitAgentCosts;
  });

  /**
   * A child the gate started is no longer running or starting: its run's peak teaches its kind. A
   * run whose readings span less than `ENFORCE_SAMPLE_INTERVAL` (a failed start) counts only when it
   * used more than its kind's cost, so failed starts never lower it. A span, not a count: every ask reads all running
   * children, so asks a moment apart (a retrying slot filler) read a failed start twice.
   */
  const runEnded = Effect.fn("SlotGate.runEnded")(function* (threadId: string, kind: string) {
    const run = runPeaks.get(threadId);
    runPeaks.delete(threadId);
    if (run === undefined || CAPACITY_RULE.kinds[kind]?.group !== "agent") return;
    const peakMb = run.mb;
    // The run ends now: a learned cost counts the runs of the last 24 hours only.
    const nowMs = yield* Clock.currentTimeMillis;
    const beforeMb = learnedAgentMb(CAPACITY_RULE, agentPeaks, kind, nowMs);
    const lasted = run.lastMs - run.firstMs >= Duration.toMillis(ENFORCE_SAMPLE_INTERVAL);
    if (!lasted && !shortAgentRunCounts(CAPACITY_RULE, agentPeaks, kind, peakMb, nowMs)) return;
    agentPeaks = recordAgentPeak(agentPeaks, kind, peakMb, nowMs);
    if (Option.isSome(peaksFile)) yield* Queue.offer(wakeWriter, undefined);
    const afterMb = learnedAgentMb(CAPACITY_RULE, agentPeaks, kind, nowMs);
    if (afterMb !== beforeMb) {
      yield* Effect.logInfo("agent slots: an agent kind's cost learned from its last runs", {
        kind,
        peakMb,
        runs: agentPeaks[kind]?.length ?? 0,
        beforeMb,
        afterMb,
      });
    }
  });

  /**
   * Started children neither named by a start entry nor shown running (`visible`) have ended: each
   * run's peak teaches its kind. After every decision's and every 30 s sample's reading, so an end is
   * seen within a sample (a child resumed before a decision would merge two runs). Under the semaphore.
   */
  const endFinishedRuns = Effect.fn("SlotGate.endFinishedRuns")(function* (
    visible: ReadonlySet<string>,
  ) {
    const currentEntries = yield* Ref.get(entries);
    const named = new Set(currentEntries.flatMap((entry) => entry.childThreadId ?? []));
    const liveTokens = new Set(currentEntries.map((entry) => entry.token));
    for (const [threadId, kind] of kinds) {
      if (named.has(threadId) || visible.has(threadId)) continue;
      kinds.delete(threadId);
      yield* markKind(threadId, undefined);
      yield* runEnded(threadId, kind);
    }
    for (const threadId of runStarts.keys()) {
      if (!named.has(threadId) && !visible.has(threadId)) runStarts.delete(threadId);
    }
    for (const threadId of pendingStartMono.keys()) {
      if (!named.has(threadId) && !visible.has(threadId)) pendingStartMono.delete(threadId);
    }
    for (const token of tokenStartMono.keys()) {
      if (!liveTokens.has(token)) tokenStartMono.delete(token);
    }
  });

  /**
   * One reading of the machine, the running agents' memory and the OOM counters (within
   * `OBSERVE_READ_TIMEOUT`; unread: `null`), and when it was taken (`monotonicMs`).
   */
  const readFor = Effect.fn("SlotGate.readFor")(function* (
    running: ReadonlyArray<{ readonly threadId: string }> | undefined,
  ) {
    const readMs = yield* monotonicMs;
    const reading = yield* observer.enforceReading(
      (running ?? []).map((agent) => agent.threadId),
      Object.keys(ruleState.fallback.agentKills),
    );
    return { read: reading.facts, readings: reading.readings, readMs };
  });

  /** `readFor`'s reading stepped into the rule state. Under the semaphore. */
  const stepOn = Effect.fn("SlotGate.stepOn")(function* (
    { read, readMs }: Effect.Success<ReturnType<typeof readFor>>,
    nowMs: number,
  ) {
    if (read !== null) {
      tier = read.tier;
      for (const [threadId, demandMb] of read.demand) {
        if (demandMb === null || !kinds.has(threadId)) continue;
        const run = runPeaks.get(threadId);
        runPeaks.set(threadId, {
          mb: Math.max(run?.mb ?? 0, demandMb),
          firstMs: run?.firstMs ?? readMs,
          lastMs: readMs,
        });
      }
    }
    const step = enforceStep(CAPACITY_RULE, ruleState, {
      facts: read?.facts ?? null,
      oomKills: read === null ? "unreadable" : read.oomKills,
      agentKills: read?.agentKills ?? null,
      besideOoms: read?.besideOoms ?? null,
      nowMs,
    });
    ruleState = step.state;
    const raises = ruleState.fallback.raises;
    if (step.event === "trip") {
      yield* Effect.logWarning(
        "agent slots: an OOM kill or swap filling up; fixed ceilings again until calm",
        { raises },
      );
    } else if (step.event === "recover") {
      yield* Effect.logInfo("agent slots: calm again; the derived ceilings apply", { raises });
    } else if (step.event === "lower") {
      yield* Effect.logInfo("agent slots: calm for a while; agent costs lowered a step", {
        raises,
      });
    }
    if (unreadFixed(ruleState, nowMs) && !unreadWarned) {
      unreadWarned = true;
      yield* Effect.logWarning(
        "agent slots: the memory readings fail; agents are counted against the fixed limit until they read again",
        { limit: UNREAD_AGENT_CEILING },
      );
    } else if (ruleState.unreadSinceMs === null) {
      unreadWarned = false;
    }
    return { read, step, readMs };
  });

  /** A reading taken and stepped into the rule state. Under the semaphore. */
  const readAndStep = (
    running: ReadonlyArray<{ readonly threadId: string; readonly runId?: string }> | undefined,
    nowMs: number,
    early: ReadonlyArray<string> = [],
  ) =>
    Effect.flatMap(
      readFor([...(running ?? []), ...early.map((threadId) => ({ threadId }))]),
      (reading) =>
        Effect.tap(stepOn(reading, nowMs), ({ read, readMs }) =>
          Effect.sync(() => {
            noteRunning(running, read?.demand, readMs);
          }),
        ),
    );

  /**
   * `enforce`: `limits` with the capacity rule, on a reading taken now. Every agent counted owes its
   * cost less what it uses now: a start, held slot or waiter ahead owes all of it (the owed term).
   * `recorded` is for the decision itself (it shows as the last one in `wait_list`); `modelled`
   * for the waiters ahead and a batch's later starts, which decide nothing.
   */
  const withCapacity = Effect.fn("SlotGate.withCapacity")(function* (
    limits: SlotLimits,
    read: { readonly running: ReadonlyArray<RunningAgent>; readonly visible: ReadonlySet<string> },
    nowMs: number,
  ) {
    // A started child whose run does not show yet may have its scope already: the kit reads it then.
    const shown = new Set(read.running.map((agent) => agent.threadId));
    const early = (yield* Ref.get(entries)).flatMap(({ childThreadId }) =>
      childThreadId === undefined || shown.has(childThreadId) ? [] : [childThreadId],
    );
    const { read: facts, step, readMs } = yield* readAndStep(read.running, nowMs, early);
    yield* endFinishedRuns(read.visible);
    const state = ruleState;
    const peaks = agentPeaks;
    const kitCosts = yield* kitCostsAt(nowMs);
    const at = DateTime.formatIso(DateTime.makeUnsafe(nowMs));
    const capacity =
      (record: boolean, promised = false) =>
      (ask: CapacityAsk): CapacityRefusal | null => {
        // `enforce` counts every running agent on this machine (including the caller), matching
        // `SlotObserver`, because a running caller still occupies memory and a slot while acting.
        const running = read.running.map((agent) => {
          const kind = kinds.get(agent.threadId) ?? WRITER_KIND;
          const demandMb = facts?.demand.get(agent.threadId) ?? null;
          return {
            kind,
            demandMb,
            starting: isStarting(agent.threadId, facts, readMs, nowMs),
          };
        });
        const starting = [
          ...ask.starting.map((entry) => entry.kind ?? WRITER_KIND),
          // A held slot is for a slot wait, which names no kind: it owes a writer's cost.
          ...Array.from({ length: ask.reservations }, () => WRITER_KIND),
        ];
        const decision = enforceDecision(CAPACITY_RULE, {
          facts: facts?.facts ?? null,
          tier,
          running,
          starting,
          ask: ask.kind ?? WRITER_KIND,
          state,
          previous: step.previous,
          settledBefore: step.settledBefore,
          strictBefore: step.strictBefore,
          nowMs,
          peaks,
          ...(kitCosts === undefined ? {} : { kitCosts }),
          ...kitGrowthHeld(nowMs),
        });
        const counted = running.length + starting.length;
        const kept =
          promised &&
          decision.reason === "budget" &&
          decision.level === "ok" &&
          keepsPromise(decision.freeMb);
        if (record) {
          enforced = {
            decided: enforced.decided + 1,
            last: slotRuleObservation({
              at,
              today: decision.admit || kept ? "allow" : "refuse",
              decision,
              pieces: counted,
              readings: facts === null ? "failed" : "ok",
            }),
          };
        }
        if (decision.admit || kept) return null;
        switch (decision.reason) {
          case "budget":
            return {
              reason: "budget",
              used: Math.max(0, Math.floor(decision.freeMb ?? 0)),
              max: decision.costMb,
            };
          case "ceiling":
            return {
              reason: "ceiling",
              used: counted,
              // Unread: the count-only limit (`enforceDecision`); else the ceiling of this reading.
              max:
                decision.marginMb === null
                  ? UNREAD_AGENT_CEILING
                  : enforceCeilings(CAPACITY_RULE, facts?.facts.cpuCores, state.fallback.on, tier)
                      .agent,
            };
          case "unreadable":
            return { reason: "unreadable", used: counted, max: CAPACITY_RULE.floors.agent };
          default:
            // "elevated" before the level was ever "ok": the wait after a start, not pressure seen.
            return {
              reason:
                decision.reason === "elevated" && !step.settledBefore
                  ? "starting"
                  : decision.reason,
              used: counted,
              max: counted,
            };
        }
      };
    return {
      recorded: { ...limits, capacity: capacity(true) },
      /** For a start that was promised its memory (`keepsPromise`). */
      promised: { ...limits, capacity: capacity(true, true) },
      modelled: { ...limits, capacity: capacity(false) },
      // Ask for the same starts the local rule just priced. The kit already sees scopes
      // on its fresh read. Its per-kind "fits" projection does not include pending work.
      hostRefusal: Effect.fn("SlotGate.hostRefusal")(function* (
        input: Pick<SlotAcquireInput, "targetInstanceId" | "kind">,
        starting: ReadonlyArray<StartingEntry>,
        writers: number,
        reuseBusy: boolean,
        /** `holder`: whose booking is this start's own; `promised`: it was let through already. */
        own: { readonly holder?: string | null; readonly promised?: boolean } = {},
      ) {
        if (kit === undefined) return null;
        const bookedFor =
          typeof own.holder === "string" && isBooked(own.holder, nowMs) ? own.holder : undefined;
        // A wake-up booked on the host is charged there; the holder's own ask leaves that out.
        const unbooked = (threadId: string | undefined) =>
          threadId === bookedFor || !isWakeBooked(threadId, nowMs);
        const { refused } = yield* kitRoom(
          kit,
          input,
          [
            ...starting.filter(
              (entry) =>
                entry.childThreadId === undefined ||
                ((facts?.demand.get(entry.childThreadId) ?? null) === null &&
                  unbooked(entry.childThreadId)),
            ),
            ...pendingRunningForKit(
              read.running.filter((agent) => unbooked(agent.threadId)),
              readMs,
              nowMs,
            ),
          ],
          writers,
          // A busy answer to another start counted this one's booking against it.
          { reuseBusy: reuseBusy && bookedFor === undefined, recordBusy: true, bookedFor },
        );
        if (refused && own.promised === true && keepsPromise(refused.spareMb)) return null;
        if (refused && enforced.last) {
          enforced = {
            ...enforced,
            last: {
              ...enforced.last,
              today: "refuse",
              rule: "refuse",
              reason: "kit",
              kit: refused.said,
            },
          };
        }
        return refused?.refusal ?? null;
      }),
    };
  });

  /** Ended entries go for good: a child seen with a run counts as running from now on. */
  const keepStarting = (
    visible: ReadonlySet<string> | undefined,
    nowMs: number,
    limits: SlotLimits,
  ) =>
    Ref.updateAndGet(entries, (current) =>
      liveStarting(current, visible ?? new Set(), nowMs, limits.startGraceMs),
    );

  /**
   * Every live held slot (memory and wait store, one per wait); none while waits are off. A store
   * that cannot be read gives `whole: false` (memory only). Taken now; the store's part is read when
   * the returned effect runs, without the used and hidden keys of now (the rule reads it later).
   */
  const heldAt = Effect.fn("SlotGate.heldAt")(function* (waitsOn: boolean, nowMs: number) {
    for (const [key, untilMs] of usedKeys) if (untilMs <= nowMs) usedKeys.delete(key);
    for (const [key, untilMs] of awakeKeys) if (untilMs <= nowMs) awakeKeys.delete(key);
    // A grant never kept nor dropped (a cut-off call) hides the old holds only until they end.
    for (const [key, olds] of replacing) {
      if (olds.every((old) => old.untilMs <= nowMs)) replacing.delete(key);
    }
    const memory = yield* Ref.updateAndGet(held, (current) => liveReservations(current, nowMs));
    if (!waitsOn) {
      // Stored holds do not count while waits are off; a start then never uses them up either.
      unreadStarts.clear();
      storeProblem = null;
      return Effect.succeed<HeldRead>({ held: [], whole: true, woken: new Set() });
    }
    const skipped = new Set([...usedKeys.keys(), ...hiddenKeys()]);
    const source = stored;
    const live = (reservations: ReadonlyArray<SlotReservation>) =>
      liveReservations(reservations, nowMs).filter((reservation) => !skipped.has(reservation.key));
    return (source === null ? Effect.succeed([]) : source.read).pipe(
      Effect.map((fromStore): HeldRead => {
        // A start allowed while the store was unread uses its thread's stored holds up now.
        for (const reservation of fromStore) {
          if (!unreadStarts.has(reservation.threadId)) continue;
          usedKeys.set(reservation.key, reservation.untilMs);
          usedLater.add(reservation.key);
          skipped.add(reservation.key);
        }
        unreadStarts.clear();
        storeProblem = null;
        return {
          held: live([...memory, ...fromStore]),
          whole: true,
          woken: new Set([...awakeKeys.keys(), ...fromStore.map((reservation) => reservation.key)]),
        };
      }),
      Effect.catch((cause) => {
        // Unread: every hold in memory counts its wake-up as still to start (fewer starts, never more).
        const unread = Effect.succeed<HeldRead>({
          held: live(memory),
          whole: false,
          woken: new Set(awakeKeys.keys()),
        });
        // Every decision and observation reads the store: one warning per reason, not per read.
        if (cause.message === storeProblem) return unread;
        storeProblem = cause.message;
        return Effect.logWarning("agent slots: the slots held in the wait store cannot be read", {
          cause,
        }).pipe(Effect.andThen(unread));
      }),
    );
  });

  const liveHeld = (waitsOn: boolean, nowMs: number) => Effect.flatten(heldAt(waitsOn, nowMs));

  /**
   * The live holds that re-asks not kept yet hide, of threads other than `threadId`. They still
   * count against their own account (never the machine, where the new hold counts), so a slot
   * that a dropped re-ask gives back is never booked twice. None while waits are off.
   */
  const hiddenHeld = (waitsOn: boolean, nowMs: number, threadId: string) =>
    waitsOn
      ? liveReservations([...replacing.values()].flat(), nowMs).filter(
          (old) => old.threadId !== threadId && !usedKeys.has(old.key),
        )
      : [];

  const freeMemoryBytes = (limits: SlotLimits) =>
    limits.minFreeMemoryBytes === null
      ? Effect.succeed(null)
      : hostResources.read.pipe(Effect.map((sample) => sample.availableMemoryBytes));

  let settingsUnread = false;
  /**
   * The settings. Unreadable: `UNREAD_SETTINGS` (the fixed limit of 10 agents), never the gate off;
   * warned once, and told when they read again. Always `Some`.
   */
  const readSettings = serverSettings.getSettings.pipe(
    Effect.tap(() => {
      if (!settingsUnread) return Effect.void;
      settingsUnread = false;
      return Effect.logInfo("agent slots: the settings can be read again");
    }),
    Effect.catch((cause) => {
      if (settingsUnread) return Effect.succeed(UNREAD_SETTINGS);
      settingsUnread = true;
      return Effect.logWarning(
        "agent slots: the settings cannot be read; the fixed limit of agents applies until they can",
        { limit: UNREAD_AGENT_CEILING, cause },
      ).pipe(Effect.as(UNREAD_SETTINGS));
    }),
    Effect.asSome,
  );

  /** `observe` mode; unreadable settings are `fixed` (nothing is read for the rule then). */
  const observing = readSettings.pipe(
    Effect.map((settings) =>
      Option.isSome(settings) && agentSlotsMode(settings.value.agentSlots) === "observe"
        ? Option.some({
            startGraceMs: settings.value.agentSlots.startGraceSeconds * 1000,
            // Off or without a limit, the gate keeps no records of new starts.
            gateRecords: effectiveSlotLimits(settings.value.agentSlots) !== null,
            waitsOn: settings.value.waitFor.enabled,
          })
        : Option.none(),
    ),
  );

  /**
   * Runs a decision and, in `observe` mode, hands today's answers to the rule beside it with the
   * records as they were before the decision changed them. Forked there: never changed, never
   * delayed (the wait store's held slots are read by the rule, off this path). Inside the
   * semaphore, so observations come in decision order.
   */
  const observeBeside = Effect.fn("SlotGate.observeBeside")(function* <A, E, R>(
    decision: Effect.Effect<A, E, R>,
    answers: (result: A) => ReadonlyArray<"allow" | "refuse">,
    /**
     * `acquire` only. An allow the gate keeps no record of (`untracked`) gets a token of the
     * rule's own, so `started` and `release` reach the rule's record of that start.
     */
    caller?: {
      readonly threadId: string | undefined;
      readonly instanceId: ProviderInstanceId;
      /** The start's capacity kind (`kindOfRole`); absent: a writer. */
      readonly kind: string | undefined;
      readonly untracked: (result: A) => boolean;
      readonly withToken: (result: A, token: SlotToken) => A;
    },
  ) {
    const observe = yield* observing;
    if (Option.isNone(observe)) {
      // A decision outside observe mode may grant a hold the rule's notes must never take.
      yield* observer.outside;
      return yield* decision;
    }
    const { startGraceMs, gateRecords, waitsOn } = observe.value;
    const atMs = yield* Clock.currentTimeMillis;
    const starting = yield* Ref.get(entries);
    const heldBefore = yield* heldAt(waitsOn, atMs);
    const result = yield* decision;
    // Only a start the gate did not record: never a token of the gate's own (settings changed
    // between the two reads).
    const ownToken =
      !gateRecords && caller !== undefined && caller.untracked(result)
        ? yield* Ref.getAndUpdate(nextToken, (value) => value + 1)
        : null;
    yield* observer.observe({
      enforce: enforceBeside(caller?.instanceId),
      today: answers(result),
      atMs,
      kind: caller?.kind,
      starting,
      held: Effect.map(heldBefore, (read) => (read.whole ? read.held : undefined)),
      callerThreadId: caller?.threadId,
      startGraceMs,
      gateRecords,
      ownStart:
        ownToken === null || caller === undefined
          ? undefined
          : {
              token: ownToken,
              instanceId: caller.instanceId,
              atMs,
              ...(caller.kind === undefined ? {} : { kind: caller.kind }),
            },
    });
    return ownToken === null || caller === undefined ? result : caller.withToken(result, ownToken);
  });

  /** Used up: they stop counting (memory ones go; stored ones are skipped until their end). */
  const useUpAll = Effect.fn("SlotGate.useUpAll")(function* (
    reservations: ReadonlyArray<SlotReservation>,
  ) {
    if (reservations.length === 0) return [];
    for (const reservation of reservations) usedKeys.set(reservation.key, reservation.untilMs);
    const keys = new Set(reservations.map((reservation) => reservation.key));
    yield* Ref.update(held, (current) => current.filter((entry) => !keys.has(entry.key)));
    return [...keys];
  });

  /** The holds of `threadId` that a re-ask not kept yet hides; their entries go. */
  const takeHidden = (threadId: string) => {
    const taken: Array<SlotReservation> = [];
    for (const [key, olds] of replacing) {
      if (!olds.some((old) => old.threadId === threadId)) continue;
      taken.push(...olds);
      replacing.delete(key);
    }
    return taken;
  };

  /**
   * Every slot held for `threadId` (hidden ones too) is used up. Returns their keys, for the store
   * to clear. Under the semaphore.
   */
  const useUp = (reservations: ReadonlyArray<SlotReservation>, threadId: string) =>
    useUpAll([
      ...reservations.filter((reservation) => reservation.threadId === threadId),
      ...takeHidden(threadId),
    ]);

  /** Clears used or replaced held slots in the store, outside the semaphore (see `acquire`). */
  const clearStored = (keys: ReadonlyArray<string>) =>
    stored === null || keys.length === 0
      ? Effect.void
      : Effect.forEach(keys, stored.used, { discard: true }).pipe(
          Effect.catchCause((cause) =>
            Effect.logWarning("agent slots: a used slot could not be cleared in the wait store", {
              cause,
            }),
          ),
        );

  /**
   * Clears the stored holds a later good read used up (`usedLater`), outside the semaphore. Each
   * key leaves the set once its write was tried (a failed write is logged; its copy ends by itself).
   * With no store attached nothing is written and the keys still leave: such a hold would count
   * again after a restart until it ends, the safe direction (fewer starts, never more).
   */
  const clearUsedLater = Effect.suspend(() => {
    const keys = [...usedLater];
    return clearStored(keys).pipe(
      Effect.andThen(
        Effect.sync(() => {
          for (const key of keys) usedLater.delete(key);
        }),
      ),
    );
  });

  /** A decision and the caller's held slots it used up (typed whole, for `observeBeside`). */
  const asDecided = (outcome: SlotAcquire, used: ReadonlyArray<string>) => ({ outcome, used });

  /** Held slots the host does not keep itself: they go to the kit as pending writers. */
  const unbookedHolds = (holds: ReadonlyArray<SlotReservation>, nowMs: number) =>
    holds.filter((hold) => !isBooked(hold.threadId, nowMs)).length;
  /** `pendingWakes` the host does not keep either. */
  const unbookedWakes = (
    holds: ReadonlyArray<SlotReservation>,
    visible: ReadonlySet<string>,
    kept: ReadonlyArray<StartingEntry>,
    woken: ReadonlySet<string>,
    nowMs: number,
  ) =>
    pendingWakes(
      holds.filter((hold) => !isWakeBooked(hold.threadId, nowMs)),
      visible,
      kept,
      woken,
    );

  /** The kind a start counts as: its own when the rule knows it, else a writer. */
  const knownKind = (kind: string | undefined) =>
    kind !== undefined && Object.hasOwn(CAPACITY_RULE.kinds, kind) ? kind : WRITER_KIND;

  /** What one start of `kind` costs in the gate's own rule: learned, then raised after OOM kills. */
  const startMb = (kind: string, nowMs: number) => {
    const { raises } = ruleState.fallback;
    const kitCosts = kitCostsHeld(nowMs);
    const raised = enforceCosts(CAPACITY_RULE, raises, agentPeaks, nowMs, kitCosts);
    const mb = Object.hasOwn(raised, kind)
      ? raised[kind]!.mb
      : agentCostMb(CAPACITY_RULE, agentPeaks, kind, nowMs, kitCosts);
    const { maxPercent } = CAPACITY_RULE.learnedBounds;
    return Math.min(mb, Math.floor((CAPACITY_RULE.kinds[kind]!.startMb * maxPercent) / 100));
  };
  /** An ask's size: its own start and the writers it brings with it (a wake-up, a batch's rest). */
  const startsMb = (kind: string | undefined, writers: number, nowMs: number) =>
    startMb(knownKind(kind), nowMs) + writers * startMb(WRITER_KIND, nowMs);

  /**
   * The kit's refusal of a start the gate's own rule allowed, or null. The ask names by kind what
   * the kit cannot see yet (starts with no run, held slots, the rest of a batch: `KitFacts.askKit`).
   * No answer: no limit (the gate's own rule decided), warned once, not asked for `KIT_RETRY_AFTER`.
   */
  const kitRoom = Effect.fn("SlotGate.kitRoom")(function* (
    kitFacts: KitFacts.KitFacts["Service"],
    input: Pick<SlotAcquireInput, "kind" | "targetInstanceId">,
    starting: ReadonlyArray<Pick<StartingEntry, "kind">>,
    writers: number,
    options?: {
      readonly reuseBusy?: boolean;
      readonly recordBusy?: boolean;
      readonly bookedFor?: string | undefined;
    },
  ) {
    const kind = knownKind(input.kind);
    const nowMs = yield* Clock.currentTimeMillis;
    const noLimit = { refused: null };
    if (kitUnavailable && nowMs < kitRetryAtMs) {
      kitBusy = null;
      return noLimit;
    }
    yield* kitCostsAt(nowMs);
    const costMb = (of: string) => startMb(of, nowMs);
    // Each pending start once, by kind; a held slot and a batch's later start are writers.
    const counts = new Map<string, number>();
    for (const entry of starting) {
      counts.set(knownKind(entry.kind), (counts.get(knownKind(entry.kind)) ?? 0) + 1);
    }
    if (writers > 0) counts.set(WRITER_KIND, (counts.get(WRITER_KIND) ?? 0) + writers);
    const pending = [...counts].map(([of, count]) => ({ kind: of, count, mb: costMb(of) }));
    const mb = pending.reduce((sum, entry) => sum + entry.count * entry.mb, costMb(kind));
    const askMonoMs = yield* monotonicMs;
    if (options?.reuseBusy === true && kitBusy !== null) {
      if (askMonoMs - kitBusy.atMonoMs >= Duration.toMillis(KIT_BUSY_HOLD)) {
        kitBusy = null;
      } else if (mb >= kitBusy.mb) {
        return {
          refused: {
            refusal: kitRefusalOf(input.targetInstanceId, mb, kitBusy.detail),
            said: kitBusy.said,
            spareMb: undefined,
          },
        };
      }
    }
    const bookedFor = options?.bookedFor;
    const answer = yield* kitFacts.ask({
      kind,
      mb: costMb(kind),
      pending,
      ...(bookedFor === undefined ? {} : { bookedFor }),
    });
    if (answer.type === "unavailable") {
      kitBusy = null;
      kitRetryAtMs = (yield* Clock.currentTimeMillis) + Duration.toMillis(KIT_RETRY_AFTER);
      if (!kitUnavailable) {
        kitUnavailable = true;
        yield* Effect.logWarning(
          "agent slots: the host kit's heavy facts gives no answer; the gate's own rule decides until it does",
          { reason: answer.reason },
        );
      }
      return noLimit;
    }
    if (kitUnavailable) {
      kitUnavailable = false;
      yield* Effect.logInfo("agent slots: the host kit's heavy facts answers again");
    }
    if (answer.type === "absent" || answer.type === "free") {
      kitBusy = null;
      return noLimit;
    }
    const said = answer.said ?? { detail: answer.reason };
    if (options?.recordBusy === true) {
      kitBusy = { atMonoMs: yield* monotonicMs, mb, detail: answer.reason, said };
    }
    return {
      refused: {
        refusal: kitRefusalOf(input.targetInstanceId, mb, answer.reason),
        said,
        spareMb: answer.spareMb,
      },
    };
  });
  const kitRefusalOf = (instanceId: ProviderInstanceId, mb: number, detail: string) =>
    ({
      type: "refuse",
      rule: "capacity",
      used: mb,
      max: mb,
      instanceId,
      capacity: "kit",
      detail,
    }) satisfies Extract<SlotDecision, { readonly type: "refuse" }>;

  /**
   * `observe`: what `enforce` adds to today's typed limits, on the rule's pieces: its rule on the
   * same state (level, fallback, OOM kills, learned costs), stepped under the semaphore, then the
   * host kit for a start both let through.
   */
  const enforceBeside =
    (targetInstanceId: ProviderInstanceId | undefined) =>
    (ask: EnforceAsk): Effect.Effect<EnforceAnswer> =>
      // Read first, outside the semaphore: an observation never holds a decision for a reading.
      Effect.flatMap(readFor(ask.running.map((threadId) => ({ threadId }))), (reading) =>
        Effect.gen(function* () {
          const nowMs = yield* Clock.currentTimeMillis;
          const { read, step, readMs } = yield* stepOn(reading, nowMs);
          const readings = reading.readings;
          const runningIds = ask.running.map((threadId) => ({ threadId }));
          noteRunning(runningIds, read?.demand, readMs);
          yield* endFinishedRuns(ask.visible);
          const state = ruleState;
          const running = ask.running.map((threadId) => {
            const demandMb = read?.demand.get(threadId) ?? null;
            return {
              kind: kinds.get(threadId) ?? WRITER_KIND,
              demandMb,
              starting: isStarting(threadId, read, readMs, nowMs),
            };
          });
          const pendingRunning = pendingRunningForKit(runningIds, readMs, nowMs);
          const kind = ask.kind ?? WRITER_KIND;
          const starting = ask.starting.map((entry) => entry ?? WRITER_KIND);
          const kitCosts = yield* kitCostsAt(nowMs);
          const decisions = ask.today.map((today) => {
            const decision = enforceDecision(CAPACITY_RULE, {
              facts: read?.facts ?? null,
              tier,
              running,
              starting: [...starting],
              ask: kind,
              state,
              previous: step.previous,
              settledBefore: step.settledBefore,
              strictBefore: step.strictBefore,
              nowMs,
              peaks: agentPeaks,
              ...(kitCosts === undefined ? {} : { kitCosts }),
              ...kitGrowthHeld(nowMs),
            });
            if (today === "allow") starting.push(kind);
            return decision;
          });
          return { decisions, readings, pendingRunning };
        }).pipe(semaphore.withPermits(1)),
      ).pipe(
        Effect.flatMap(({ decisions, readings, pendingRunning }) =>
          Effect.gen(function* () {
            const first = decisions[0];
            const kitBusy =
              kit !== undefined &&
              targetInstanceId !== undefined &&
              first?.admit === true &&
              ask.today[0] === "allow"
                ? ((yield* kitRoom(
                    kit,
                    { kind: ask.kind, targetInstanceId },
                    [
                      ...ask.starting.map((entry) => (entry === undefined ? {} : { kind: entry })),
                      ...pendingRunning,
                    ],
                    ask.today.length - 1,
                  )).refused?.said ?? null)
                : null;
            return {
              answers: decisions.map((decision, index) => ({
                decision,
                kit: index === 0 ? kitBusy : null,
              })),
              readings,
            };
          }),
        ),
      );

  /**
   * The decision, under the semaphore, and the caller's held slot it used up (if any). The
   * caller's own held slots never count against it; they are not a pass past a limit either.
   */
  const decide = Effect.fn("SlotGate.decide")(
    function* (input: SlotAcquireInput) {
      const settings = yield* readSettings;
      const limits = Option.isNone(settings)
        ? null
        : effectiveSlotLimits(settings.value.agentSlots);
      const place = input.place;
      if (limits?.enforce !== true) kitBusy = null;
      if (Option.isNone(settings) || limits === null) {
        if (place !== undefined) line.delete(place.key);
        return asDecided({ type: "allow", token: null }, []);
      }
      const waitsOn = settings.value.waitFor.enabled;
      const nowMs = yield* Clock.currentTimeMillis;
      const counted = limitsCount(limits, input.targetInstanceId);
      const into = input.intoThreadId;
      const askingThread = into ?? input.callerThreadId;
      pruneLine(nowMs);
      // A waiter keeps its place from its first ask, refused or not. One for a thread not made yet
      // (a scheduled run's new thread) is that start's own, by its key.
      const own =
        place === undefined
          ? undefined
          : joinLine({
              key: place.key,
              kind: "wake",
              threadId: askingThread ?? place.key,
              instanceId: input.targetInstanceId,
              askKind: input.kind,
              sinceMs: place.sinceMs ?? nowMs,
              nowMs,
              staleMs: staleMsOf(place),
              holdMs: holdMsOf(place, line.has(place.key)),
            });
      const allowed = (outcome: SlotAcquire, used: ReadonlyArray<string>) => {
        if (place !== undefined) line.delete(place.key);
        return asDecided(outcome, used);
      };
      const count = counted || into !== undefined ? yield* readCount : undefined;
      // Fails closed: a count it needs but cannot read refuses before anything is
      // recorded, so the refused call starts nothing, uses no held slot and writes nothing.
      if (count?.type === "unread" && counted) {
        return asDecided(
          {
            type: "refuse",
            message: countUnreadRefusalText(count.problem),
            refusal: { type: "unread", problem: count.problem },
          },
          [],
        );
      }
      const shown = count?.type === "read" ? count : undefined;
      // A message into a thread that shows a run only queues: it starts no agent now.
      if (into !== undefined && shown?.visible.has(into) === true) {
        yield* keepStarting(shown.visible, nowMs, limits);
        const token = yield* Ref.getAndUpdate(nextToken, (value) => value + 1);
        yield* Ref.update(entries, (current) => [
          ...current,
          { token, instanceId: input.targetInstanceId, atMs: nowMs, queuedInto: into },
        ]);
        return allowed({ type: "allow", token }, []);
      }
      // The running agents only where a count limit applies (no count means none to check).
      const read = counted ? shown : undefined;
      // `enforce` always counts (a machine limit), so a read that failed refused above.
      const ruledBoth =
        limits.enforce === true && read !== undefined
          ? yield* withCapacity(limits, read, nowMs)
          : {
              recorded: limits,
              promised: limits,
              modelled: limits,
              hostRefusal: () => Effect.succeed(null),
            };
      const ruled = ruledBoth.recorded;
      // Sending into another idle thread (`t3_thread_send`) leaves the running caller active beside
      // the woken target, so the caller counts; delegation / self-wake still leaves itself out.
      const running =
        into !== undefined && into !== input.callerThreadId
          ? read?.running
          : read?.running.filter((agent) => agent.threadId !== input.callerThreadId);
      const visible = shown?.visible ?? new Set<string>();
      const kept = countedStarting(yield* keepStarting(shown?.visible, nowMs, limits), visible);
      // A store that cannot be read: its holds go uncounted (memory only); the caller's stored
      // holds are used up at the next good read.
      const heldRead = yield* liveHeld(waitsOn, nowMs);
      const reservations = heldRead.held;
      // A live hold for this caller honors its 1 start past fixed count limits (e.g. if an ungated
      // user message pushed running agents over maxPerMachine), while still enforcing the memory
      // floor, enforce capacity rule, host kit, and any account limit the hold does not cover.
      const callerHolds = reservations.filter(
        (reservation) => reservation.threadId === input.callerThreadId,
      );
      const ownHolds = input.keepsHeld === true ? [] : callerHolds;
      const keptWriter = input.keepsHeld === true && callerHolds.length > 0 ? 1 : 0;
      // The grant let through the holder's wake-up and its start together: each is judged as
      // promised once, never again from nothing.
      const promisedWake =
        input.keepsHeld === true &&
        callerHolds.length > 0 &&
        input.callerThreadId !== null &&
        bookedWakes.get(input.callerThreadId) === null;
      const ownHeldAccounts = new Set(
        ownHolds.flatMap((reservation) =>
          reservation.account === undefined ? [] : [reservation.account],
        ),
      );
      const heldRules: SlotLimits =
        ownHolds.length === 0
          ? promisedWake
            ? ruledBoth.promised
            : ruled
          : {
              ...ruledBoth.promised,
              machine: null,
              account: (instanceId) =>
                ownHeldAccounts.has(instanceId) ? null : ruled.account(instanceId),
            };
      const others = onePerThread(
        reservations.filter((reservation) => reservation.threadId !== input.callerThreadId),
      );
      // Other held threads not woken yet: each wake-up is a run of its own.
      const wakes = pendingWakes(others, visible, kept, heldRead.woken);
      const memoryBytes = yield* freeMemoryBytes(limits);
      // The waiters ahead of it in the line (all of them for a start without a place) come first.
      const ordered = read === undefined ? [] : lineInOrder(nowMs);
      const ahead =
        read === undefined
          ? { taken: [] as ReadonlyArray<StartingEntry>, extraWakes: 0 }
          : lineAhead({
              askMb: startsMb(input.kind, input.alsoNeeds?.length ?? 0, nowMs),
              // From its thread's oldest place: two places of one thread never block each other.
              ahead: own === undefined ? ordered : beforeThread(ordered, own.threadId),
              threadId: own?.threadId ?? askingThread,
              limits: ruledBoth.modelled,
              running: read.running,
              visible,
              kept,
              held: heldRead,
              accountOnly: (threadId) => hiddenHeld(waitsOn, nowMs, threadId),
              freeMemoryBytes: memoryBytes,
              nowMs,
            });
      const decisionWith = (
        targetInstanceId: ProviderInstanceId,
        starting: ReadonlyArray<StartingEntry>,
        kind?: string,
        rules: SlotLimits = ruled,
        extraWakes = 0,
      ) =>
        slotDecision({
          // Read only when a count limit applies (`counted`), so no count means none to check.
          limits: withExtraCapacityWriters(rules, extraWakes + keptWriter, nowMs),
          running: running ?? [],
          starting,
          reservations: others,
          accountOnly: hiddenHeld(waitsOn, nowMs, input.callerThreadId ?? ""),
          targetInstanceId,
          freeMemoryBytes: memoryBytes,
          kind,
        });
      // A caller spending its own live hold already won its slot ahead of ungranted waiters in line
      // unless its target account still has an unheld account limit.
      const skipAhead = ownHolds.length > 0 && heldRules.account(input.targetInstanceId) === null;
      const firstAhead = skipAhead ? [] : ahead.taken;
      const firstAheadWakes = skipAhead ? 0 : ahead.extraWakes;
      const firstStarting = [...kept, ...wakes, ...firstAhead];
      const decision = decisionWith(
        input.targetInstanceId,
        firstStarting,
        input.kind,
        heldRules,
        firstAheadWakes,
      );
      const alsoNeeds = input.alsoNeeds ?? [];
      const full = (
        refused: Extract<SlotDecision, { readonly type: "refuse" }>,
        free: number,
      ): SlotAcquire => {
        if (
          own &&
          place?.reserveMemory &&
          (refused.rule === "capacity" || refused.rule === "memory")
        ) {
          own.memoryReserved = true;
        }
        const decision = withLine(refused, alsoNeeds.length === 0 ? firstAhead : ahead.taken);
        return {
          type: "refuse",
          message: slotRefusalText(decision, waitsOn),
          refusal: {
            type: "full",
            decision,
            waitsOn,
            ...(alsoNeeds.length === 0 ? {} : { batch: { needed: alsoNeeds.length + 1, free } }),
          },
        };
      };
      if (decision.type === "refuse") return asDecided(full(decision, 0), []);
      // The later starts of the batch, counted as starting one after another (nothing recorded).
      const starting: Array<StartingEntry> = [
        ...kept,
        ...wakes,
        ...ahead.taken,
        { token: -1, instanceId: input.targetInstanceId, atMs: nowMs, ...kindOf(input) },
      ];
      for (const [index, instanceId] of alsoNeeds.entries()) {
        const next = decisionWith(
          instanceId,
          starting,
          undefined,
          ruledBoth.modelled,
          ahead.extraWakes,
        );
        if (next.type === "refuse") return asDecided(full(next, index + 1), []);
        starting.push({ token: -2 - index, instanceId, atMs: nowMs });
      }
      const wakesForKit = unbookedWakes(others, visible, kept, heldRead.woken, nowMs);
      const refused = yield* ruledBoth.hostRefusal(
        input,
        [...kept, ...wakesForKit, ...(alsoNeeds.length === 0 ? firstAhead : ahead.taken)],
        unbookedHolds(others, nowMs) +
          keptWriter +
          alsoNeeds.length +
          (alsoNeeds.length === 0 ? firstAheadWakes : ahead.extraWakes),
        true,
        {
          holder: callerHolds.length > 0 ? input.callerThreadId : null,
          promised: ownHolds.length > 0 || promisedWake,
        },
      );
      if (refused !== null) {
        if (own !== undefined) {
          own.kitRefusedAtMs = nowMs;
          own.offeredAtMs = null;
        }
        return asDecided(full(refused, 0), []);
      }
      const token = yield* Ref.getAndUpdate(nextToken, (value) => value + 1);
      const startMono = yield* monotonicMs;
      tokenStartMono.set(token, startMono);
      if (into !== undefined) {
        pendingStartMono.set(into, startMono);
        if (input.kind !== undefined) kinds.set(into, input.kind);
      }
      // A message into an idle thread names that thread at once, so no other caller counts its
      // wake-up again (`pendingWakes`) before `started` runs.
      yield* Ref.update(entries, (current) => [
        ...current,
        {
          token,
          instanceId: input.targetInstanceId,
          atMs: nowMs,
          ...kindOf(input),
          ...(into === undefined ? {} : { childThreadId: into }),
        },
      ]);
      // The agent it held a slot for starts now: its held slot is used up, with every older copy.
      // A start no thread asks for holds no slot: it uses none up. A woken thread keeps its own.
      const caller = input.keepsHeld === true ? null : input.callerThreadId;
      const used = caller === null ? [] : yield* useUp(reservations, caller);
      if (!heldRead.whole && caller !== null) unreadStarts.add(caller);
      if (promisedWake && input.callerThreadId !== null) {
        bookedWakes.set(input.callerThreadId, nowMs + Duration.toMillis(WAKE_SEEN_AFTER));
      }
      // A store that cannot be read says nothing of its holds: their bookings end by themselves.
      if (limits.enforce === true && heldRead.whole) {
        yield* syncBookings(
          caller === null ? reservations : reservations.filter((hold) => hold.threadId !== caller),
          nowMs,
        );
      }
      return allowed({ type: "allow", token }, used);
    },
    (decided, input) =>
      observeBeside(decided, (result) => [result.outcome.type], {
        threadId: input.callerThreadId ?? undefined,
        instanceId: input.targetInstanceId,
        kind: input.kind,
        untracked: (result) => result.outcome.type === "allow" && result.outcome.token === null,
        withToken: (result, token) => asDecided({ type: "allow", token }, result.used),
      }),
    // One at a time: the next caller sees the entry the last one added.
    semaphore.withPermits(1),
  );

  const acquire = Effect.fn("SlotGate.acquire")(function* (input: SlotAcquireInput) {
    const { outcome, used } = yield* decide(input);
    // Cleared in the store after the decision, outside the semaphore; a failed write only means
    // the stored copy ends by itself (it no longer counts here either way).
    yield* clearStored(used);
    yield* clearUsedLater;
    return outcome;
  });

  const grantLocked = Effect.fn("SlotGate.grantLocked")(
    function* (requests: ReadonlyArray<SlotRequest>) {
      const settings = yield* readSettings;
      const limits = Option.isNone(settings)
        ? null
        : effectiveSlotLimits(settings.value.agentSlots);
      if (limits?.enforce !== true) kitBusy = null;
      if (Option.isNone(settings) || limits === null) {
        return requests.map((): SlotGrant => ({ type: "off" }));
      }
      if (requests.length === 0) return [];
      const nowMs = yield* Clock.currentTimeMillis;
      pruneLine(nowMs);
      const counted = requests.some((request) =>
        limitsCount(
          request.account === undefined ? { ...limits, account: () => null } : limits,
          request.account ?? "",
        ),
      );
      // Read only when a count limit applies to one of them (3.6).
      const read = counted ? yield* readRunning : undefined;
      // A slot wait names no kind: it is held as a writer.
      const ruledBoth =
        limits.enforce === true && read !== undefined
          ? yield* withCapacity(limits, read, nowMs)
          : {
              recorded: limits,
              promised: limits,
              modelled: limits,
              hostRefusal: () => Effect.succeed(null),
            };
      const ruled = ruledBoth.recorded;
      /** A wait without an account waits for the machine limit and the memory floor only. */
      const limitsFor = (request: SlotRequest): SlotLimits =>
        request.account === undefined ? { ...ruled, account: () => null } : ruled;
      const kept = countedStarting(
        yield* keepStarting(read?.visible, nowMs, limits),
        read?.visible ?? new Set(),
      );
      const memoryBytes = yield* freeMemoryBytes(limits);
      const reserveMs = settings.value.agentSlots.reserveSeconds * 1000;
      const heldRead = yield* liveHeld(settings.value.waitFor.enabled, nowMs);
      let reservations = heldRead.held;
      const woken = new Set(heldRead.woken);
      const grants: Array<SlotGrant> = [];
      const grantedThreads = new Set<string>();
      // Every slot wait is in the line at its own age; one the sweep stopped asking for leaves it.
      const sweepMs = settings.value.waitFor.unitSweepSeconds * 1000;
      // Asked at each sweep: a slot kept for it is held over one sweep it may just miss.
      const { staleMs, holdMs } = askedEvery(sweepMs);
      const places = requests.map((request) =>
        joinLine({
          key: request.key,
          kind: "slotWait",
          threadId: request.threadId,
          instanceId: request.account ?? null,
          awake: request.awake === true,
          sinceMs: request.sinceMs ?? nowMs,
          nowMs,
          staleMs,
          holdMs,
        }),
      );
      // Start each sweep fresh. Only a refusal may be shared by later, equal or larger asks.
      let askedHost = false;
      const commitGrant = Effect.fn("SlotGate.commitGrant")(function* (
        request: SlotRequest,
        reservation: SlotReservation,
        olds: ReadonlyArray<SlotReservation>,
      ) {
        if (olds.length > 0) replacing.set(request.key, olds);
        // A slot held for 0 s is not held after this call; the wait is still woken.
        if (reserveMs > 0) yield* Ref.update(held, (current) => [...current, reservation]);
        if (request.awake === true) {
          awakeKeys.set(request.key, reservation.untilMs);
          woken.add(request.key);
        }
        line.delete(request.key);
      });
      // `enforce`: by their place in line, whatever order they came in.
      const inLine = [...requests.entries()];
      if (limits.enforce === true) {
        inLine.sort(([left], [right]) => {
          const [older, younger] = [places[left]!, places[right]!];
          return older.sinceMs - younger.sinceMs || older.order - younger.order;
        });
      }
      for (const [index, request] of inLine) {
        // One wake per thread in a call: its other slot waits ask again next time.
        if (grantedThreads.has(request.threadId)) {
          grants[index] = { type: "sameThread" };
          continue;
        }
        // A direct answer goes to the current run. A swept wait would queue a message
        // behind it and the hold could expire before the next run sees it.
        if (request.awake !== true && reserveMs > 0 && read?.visible.has(request.threadId)) {
          grants[index] = { type: "busy" };
          continue;
        }
        const own = limitsFor(request);
        if ((read === undefined || !heldRead.whole) && limitsCount(own, request.account ?? "")) {
          grants[index] = {
            type: "unread",
            message:
              read === undefined
                ? "The running agents cannot be counted now."
                : "The held slots cannot be counted now.",
          };
          continue;
        }
        const others = onePerThread(
          reservations.filter((reservation) => reservation.threadId !== request.threadId),
        );
        const visible = read?.visible ?? new Set<string>();
        // The waiters ahead of it in the line (route wake-ups and older slot waits) come first.
        const ordered = read === undefined ? [] : lineInOrder(nowMs);
        const place = places[index]!;
        const idleWait = needsIdleWake(request.threadId, request.awake === true, visible, kept);
        const ahead =
          read === undefined || !ordered.includes(place)
            ? { taken: [] as ReadonlyArray<StartingEntry>, extraWakes: 0 }
            : lineAhead({
                askMb: startsMb(undefined, idleWait ? 1 : 0, nowMs),
                ahead: beforeThread(ordered, request.threadId),
                threadId: request.threadId,
                // Each waiter ahead by its own limits (its account's too), not this wait's.
                limits: ruledBoth.modelled,
                running: read.running,
                visible,
                kept,
                held: { ...heldRead, held: reservations, woken },
                accountOnly: (threadId) =>
                  hiddenHeld(settings.value.waitFor.enabled, nowMs, threadId),
                freeMemoryBytes: memoryBytes,
                nowMs,
              });
        // In `enforce` mode, waking an idle waiter starts its own run beside the agent it will
        // start: only grant when the capacity rule fits both (without inflating fixed `maxPerMachine`).
        const extraWriters = ahead.extraWakes + (idleWait ? 1 : 0);
        const grantLimits = withExtraCapacityWriters(own, extraWriters, nowMs);
        const starting = [...kept, ...pendingWakes(others, visible, kept, woken), ...ahead.taken];
        const decision = slotDecision({
          limits: grantLimits,
          running: (read?.running ?? []).filter((agent) => agent.threadId !== request.threadId),
          // Every other held thread not woken yet needs a slot for its wake-up as well as its
          // agent, the ones granted earlier in this call too. Its own wake-up is
          // not counted against fixed count limits, and is included in `grantLimits.capacity` above.
          starting,
          // Its own held slot is not counted: a grant moves it here, so the thread keeps one.
          reservations: others,
          // Read again for each request: a grant earlier in this call may have hidden holds.
          accountOnly: hiddenHeld(settings.value.waitFor.enabled, nowMs, request.threadId),
          targetInstanceId: request.account ?? "",
          freeMemoryBytes: memoryBytes,
        });
        if (decision.type === "refuse") {
          // Refused: a slot it already holds stays as it is.
          grants[index] = { type: "full", decision: withLine(decision, ahead.taken) };
          continue;
        }
        const askHost = (reuseBusy: boolean) =>
          ruledBoth.hostRefusal(
            { targetInstanceId: (request.account ?? "") as ProviderInstanceId },
            [...kept, ...unbookedWakes(others, visible, kept, woken, nowMs), ...ahead.taken],
            unbookedHolds(others, nowMs) + extraWriters,
            reuseBusy,
            { holder: request.threadId },
          );
        const refusedByHost = (refused: Extract<SlotDecision, { readonly type: "refuse" }>) => {
          place.kitRefusedAtMs = nowMs;
          place.offeredAtMs = null;
          grants[index] = { type: "full", decision: withLine(refused, ahead.taken) };
        };
        const refused = yield* askHost(askedHost);
        askedHost = true;
        if (refused !== null) {
          refusedByHost(refused);
          continue;
        }
        // Asking again moves its hold but never extends it: a thread that keeps asking without
        // starting an agent loses the slot at the old end, so an older waiter gets it (R17).
        const heldUntil = reservations
          .filter((reservation) => reservation.threadId === request.threadId)
          .reduce<number | null>(
            (latest, reservation) =>
              latest === null ? reservation.untilMs : Math.max(latest, reservation.untilMs),
            null,
          );
        const untilMs =
          heldUntil === null ? nowMs + reserveMs : Math.min(nowMs + reserveMs, heldUntil);
        const reservation: SlotReservation = {
          key: request.key,
          threadId: request.threadId,
          ...(request.account === undefined ? {} : { account: request.account }),
          untilMs,
        };
        // Counted for the rest of this call even when held 0 s: one free slot, one wake (R17).
        const prevReservations = reservations;
        reservations = [
          ...reservations.filter((entry) => entry.threadId !== request.threadId),
          reservation,
        ];
        const bookedBefore = isBooked(request.threadId, nowMs);
        const wakeBefore = bookedWakes.get(request.threadId);
        if (idleWait) bookedWakes.set(request.threadId, null);
        else if (request.awake === true) bookedWakes.delete(request.threadId);
        // Booked on the host, then asked once more: a job that started between the answer and the
        // booking took the room first, and the wait goes on.
        if (
          limits.enforce === true &&
          reserveMs > 0 &&
          (yield* syncBookings(reservations, nowMs)) &&
          !bookedBefore
        ) {
          const taken = yield* askHost(false);
          if (taken !== null) {
            reservations = prevReservations;
            if (wakeBefore === undefined) bookedWakes.delete(request.threadId);
            else bookedWakes.set(request.threadId, wakeBefore);
            yield* syncBookings(reservations, nowMs);
            refusedByHost(taken);
            continue;
          }
        }
        grantedThreads.add(request.threadId);
        // The slot it held before (memory or store) is replaced by this one once it is kept; until
        // then it is hidden, so a cancelled or unwritten re-ask gives it back.
        const olds = [
          ...prevReservations.filter((entry) => entry.threadId === request.threadId),
          ...takeHidden(request.threadId),
        ];
        yield* commitGrant(request, reservation, olds);
        grants[index] = { type: "granted", untilMs };
      }
      // A hold dropped or ended since the last sweep leaves the host too.
      if (limits.enforce === true && heldRead.whole) yield* syncBookings(reservations, nowMs);
      return grants;
    },
    // Only real answers: "off" has nothing to wait for, "sameThread" asks again next time.
    (granted) =>
      observeBeside(granted, (grants) =>
        grants.flatMap((answer) =>
          answer.type === "granted"
            ? ["allow" as const]
            : answer.type === "full" || answer.type === "unread"
              ? ["refuse" as const]
              : [],
        ),
      ),
    // Under the same semaphore as `acquire`: a delegation never takes a slot being granted.
    semaphore.withPermits(1),
  );

  const grant = Effect.fn("SlotGate.grant")(function* (requests: ReadonlyArray<SlotRequest>) {
    const grants = yield* grantLocked(requests);
    yield* clearUsedLater;
    return grants;
  });

  const keepLocked = Effect.fn("SlotGate.keepLocked")(function* (keys: ReadonlyArray<string>) {
    const replaced: Array<string> = [];
    for (const key of keys) {
      const olds = replacing.get(key);
      if (olds === undefined) continue;
      replacing.delete(key);
      replaced.push(...(yield* useUpAll(olds)));
    }
    return replaced;
  }, semaphore.withPermits(1));

  const usage = Effect.gen(function* () {
    const settings = yield* readSettings;
    if (Option.isNone(settings) || !settings.value.agentSlots.enabled) return null;
    const agentSlots = settings.value.agentSlots;
    const read = yield* readRunning;
    if (read === undefined) return null;
    const nowMs = yield* Clock.currentTimeMillis;
    const limits = effectiveSlotLimits(agentSlots);
    const starting =
      limits === null
        ? []
        : countedStarting(
            liveStarting(yield* Ref.get(entries), read.visible, nowMs, limits.startGraceMs),
            read.visible,
          );
    const heldRead = yield* liveHeld(settings.value.waitFor.enabled, nowMs);
    // Not under the semaphore: a hold this read used up is cleared in the store here.
    yield* clearUsedLater;
    if (!heldRead.whole) return null;
    const reservations = onePerThread(heldRead.held);
    // Wake-ups still to start: on the machine only, as `decide` counts them.
    const wakes = pendingWakes(reservations, read.visible, starting, heldRead.woken).length;
    // Holds hidden by a re-ask not kept yet: on their own account only, as `decide` counts them.
    const hidden = hiddenHeld(settings.value.waitFor.enabled, nowMs, "");
    const accountMax = (id: string) => {
      const max = agentSlots.maxPerAccount[id as ProviderInstanceId];
      return max === undefined || max <= 0 ? null : max;
    };
    const ids = new Set<string>([
      ...Object.keys(agentSlots.maxPerAccount).filter((id) => accountMax(id) !== null),
      ...read.running.map((agent) => agent.instanceId),
      ...starting.map((entry) => entry.instanceId),
      ...[...reservations, ...hidden].flatMap((reservation) =>
        reservation.account === undefined ? [] : [reservation.account],
      ),
    ]);
    const memory = yield* hostResources.read;
    return {
      machine: {
        used: read.running.length + starting.length + reservations.length + wakes,
        max: agentSlots.maxPerMachine > 0 ? agentSlots.maxPerMachine : null,
      },
      accounts: [...ids].sort().map((id) => ({
        id: id as ProviderInstanceId,
        used:
          read.running.filter((agent) => agent.instanceId === id).length +
          starting.filter((entry) => entry.instanceId === id).length +
          reservations.filter((reservation) => reservation.account === id).length +
          accountOnlyThreads(reservations, hidden, id),
        max: accountMax(id),
      })),
      freeMemoryMb: Math.floor(memory.availableMemoryBytes / (1024 * 1024)),
    } satisfies SlotUsage;
  }).pipe(Effect.withSpan("SlotGate.usage"));

  /**
   * `enforce`: a reading every `ENFORCE_SAMPLE_INTERVAL`, asks or not, so a calm machine lifts the
   * start's "elevated" and the fallback, and a kill or filling swap is seen between asks. Under the
   * semaphore, as the decisions' readings are; a failed or crashed one is logged and only waits for
   * the next.
   */
  const sample = Effect.gen(function* () {
    const settings = yield* readSettings;
    const mode = Option.isNone(settings) ? "fixed" : agentSlotsMode(settings.value.agentSlots);
    if (mode !== "enforce") {
      kitBusy = null;
      // Only the capacity rule promises memory.
      if (bookedText !== NO_BOOKINGS) {
        yield* Effect.flatMap(Clock.currentTimeMillis, (nowMs) => syncBookings([], nowMs)).pipe(
          semaphore.withPermits(1),
        );
      }
    }
    if (mode === "fixed") {
      // Nothing reads what was noted of the starts, and no decision drops it: ended ones go here.
      if (kinds.size + tokenStartMono.size + pendingStartMono.size < NOTED_STARTS_MAX) return;
      const limits = Option.isNone(settings)
        ? null
        : effectiveSlotLimits(settings.value.agentSlots);
      const running = yield* readRunning;
      if (limits === null || running === undefined) return;
      yield* Effect.flatMap(Clock.currentTimeMillis, (nowMs) =>
        keepStarting(running.visible, nowMs, limits),
      ).pipe(Effect.andThen(endFinishedRuns(running.visible)), semaphore.withPermits(1));
      return;
    }
    if (mode === "observe") {
      // `observe` too: its rule beside the gate is `enforce`'s, so the level and the fallback step
      // between asks as there. The machine only: the thread list is read at decisions, never on a
      // timer, and the reading is taken outside the semaphore, so it never holds a decision.
      const reading = yield* readFor(undefined);
      const nowMs = yield* Clock.currentTimeMillis;
      yield* stepOn(reading, nowMs).pipe(semaphore.withPermits(1));
      return;
    }
    yield* Effect.gen(function* () {
      const running = yield* readRunning;
      const nowMs = yield* Clock.currentTimeMillis;
      yield* readAndStep(running?.running, nowMs);
      // The first decision after a quiet time then has the kit's costs, not the gate's own.
      yield* kitCostsAt(nowMs);
      // A count read that failed shows no runs: none is taken for ended on it.
      if (running !== undefined) yield* endFinishedRuns(running.visible);
      // A write that failed is tried again (nothing is written when the peaks are on disk).
      if (Option.isSome(peaksFile)) yield* Queue.offer(wakeWriter, undefined);
      // After a restart: the stored holds are booked again and what the last server left goes.
      // Before the wait store is attached its holds are not known, so nothing is taken down.
      if (stored !== null && Option.isSome(settings)) {
        const heldRead = yield* liveHeld(settings.value.waitFor.enabled, nowMs);
        if (heldRead.whole) yield* syncBookings(heldRead.held, nowMs);
      }
    }).pipe(semaphore.withPermits(1));
  }).pipe(
    // A failure or a crash (a defect) of one reading only waits for the next: the timer never ends.
    Effect.catchCause((cause) =>
      Effect.logWarning("agent slots: the 30 s capacity reading failed", { cause }),
    ),
  );
  if (!(yield* Replay))
    yield* sample.pipe(Effect.repeat(Schedule.spaced(ENFORCE_SAMPLE_INTERVAL)), Effect.forkScoped);

  return SlotGate.of({
    acquire,
    grant,
    usage,
    observed: readSettings.pipe(
      Effect.flatMap((settings) =>
        Option.isSome(settings) && agentSlotsMode(settings.value.agentSlots) === "enforce"
          ? Effect.sync((): SlotRuleStatus => ({
              mode: "enforce",
              fallback: ruleState.fallback.on,
              last: enforced.last,
              observed: enforced.decided,
              disagreed: 0,
              skipped: 0,
            }))
          : observing.pipe(
              Effect.flatMap((observe) =>
                Option.isSome(observe) ? observer.status : Effect.succeed(null),
              ),
            ),
      ),
    ),
    kitReading: Effect.gen(function* () {
      if (kit === undefined) return UNREAD_KIT;
      const nowMs = yield* Clock.currentTimeMillis;
      if (!kitFresh(nowMs)) yield* Queue.offer(wakeKitReading, undefined);
      return { costs: kitCostsHeld(nowMs), tier: kitTierHeld(nowMs) };
    }),
    attachReservations: Effect.fn("SlotGate.attachReservations")((source: StoredReservations) =>
      Effect.sync(() => {
        stored = source;
      }),
    ),
    // A replaced slot in the store is cleared like a used one, outside the semaphore.
    keep: Effect.fn("SlotGate.keep")(function* (keys: ReadonlyArray<string>) {
      yield* clearStored(yield* keepLocked(keys));
    }),
    leave: Effect.fn("SlotGate.leave")((keys: ReadonlyArray<string>) =>
      Effect.sync(() => {
        for (const key of keys) line.delete(key);
      }),
    ),
    slotWaitsWaiting: Effect.fn("SlotGate.slotWaitsWaiting")((keys: ReadonlyArray<string>) =>
      Effect.sync(() => {
        const waiting = new Set(keys);
        for (const [key, entry] of line) {
          if (entry.kind === "slotWait" && !waiting.has(key)) line.delete(key);
        }
      }),
    ),
    line: Clock.currentTimeMillis.pipe(
      Effect.map((nowMs) =>
        [...line.values()]
          .filter((entry) => !isStale(entry, nowMs))
          .sort((left, right) => left.sinceMs - right.sinceMs || left.order - right.order)
          .map((entry) => entry.key),
      ),
    ),
    lineKept: Effect.sync(() => line.size),
    drop: Effect.fn("SlotGate.drop")(function* (keys: ReadonlyArray<string>) {
      if (keys.length === 0) return;
      for (const key of keys) {
        replacing.delete(key);
        awakeKeys.delete(key);
      }
      yield* Ref.update(held, (current) => current.filter((entry) => !keys.includes(entry.key)));
    }),
    heldUntil: Effect.fn("SlotGate.heldUntil")(function* (key: string) {
      const nowMs = yield* Clock.currentTimeMillis;
      if (usedKeys.has(key)) return null;
      const current = yield* Ref.get(held);
      const match = current.find((entry) => entry.key === key && entry.untilMs > nowMs);
      return match?.untilMs ?? null;
    }),
    // A token is the gate's or the capacity rule's (`observeBeside`); each ignores the other's.
    started: Effect.fn("SlotGate.started")(function* (
      token: SlotToken | null,
      childThreadId: ThreadId,
    ) {
      if (token === null) return;
      const startMono = tokenStartMono.get(token);
      tokenStartMono.delete(token);
      const mono = startMono ?? (yield* monotonicMs);
      let matched = false;
      yield* Ref.update(entries, (current) =>
        current.map((entry) => {
          // A queued message is tied to its thread already and ends by time only.
          if (entry.token !== token || entry.queuedInto !== undefined) return entry;
          matched = true;
          // Its kind is kept while it runs (`enforce`); one not kept counts as a writer.
          if (entry.kind !== undefined) kinds.set(childThreadId, entry.kind);
          return { ...entry, childThreadId };
        }),
      );
      if (matched) {
        const existing = runStarts.get(childThreadId);
        if (existing !== undefined) {
          runStarts.set(childThreadId, {
            ...existing,
            kind: knownKind(kinds.get(childThreadId)),
            startedAtMs: Math.min(existing.startedAtMs, mono),
            gateStarted: true,
          });
        } else {
          pendingStartMono.set(childThreadId, mono);
        }
      }
      yield* markKind(childThreadId, kinds.get(childThreadId));
      yield* observer.started(token, childThreadId);
    }),
    release: Effect.fn("SlotGate.release")(function* (
      token: SlotToken | null,
      options?: { readonly unused?: boolean },
    ) {
      if (token === null) return;
      const nowMs = yield* Clock.currentTimeMillis;
      yield* Ref.update(entries, (current) =>
        current.flatMap((entry) => {
          if (entry.token !== token) return [entry];
          if (
            options?.unused === true ||
            (entry.childThreadId === undefined && entry.queuedInto === undefined)
          ) {
            tokenStartMono.delete(token);
            return [];
          }
          return [entry.endedAtMs === undefined ? { ...entry, endedAtMs: nowMs } : entry];
        }),
      );
      yield* observer.released(token, nowMs);
    }),
  });
});

/**
 * The gate over a given read of the running agents (tests give their own). With no
 * `AgentPeaksFile` to read, the learned agent costs are memory only.
 */
export const layerOver = Layer.effect(SlotGate, make);

/** A gate whose starts with a place in line wait for their account first (fork/spentAccountHold.ts). */
export const layerAccounts = Layer.effect(
  SlotGate,
  Effect.gen(function* () {
    const hold = yield* SpentAccountHold.SpentAccountHold;
    return hold.over(yield* SlotGate);
  }),
);

/**
 * The server's one gate (layers memoize by reference). `AgentPeaksFile` is a requirement, so a server
 * wired without it is a type error, not a gate that forgets its learned costs. A host with no provider
 * list (upstream's test wirings) has no usage to ask about; fork/forkLayers.ts requires one.
 */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const registry = yield* Effect.serviceOption(ProviderRegistry);
    if (Option.isNone(registry)) return layerOver;
    return layerAccounts.pipe(
      Layer.provide(layerOver),
      Layer.provide(
        SpentAccountHold.layer.pipe(Layer.provide(Layer.succeed(ProviderRegistry, registry.value))),
      ),
    );
  }),
).pipe(Layer.provide(Layer.mergeAll(ActiveRunShells.layer, AgentPeaksFile.layer, KitFacts.layer)));
