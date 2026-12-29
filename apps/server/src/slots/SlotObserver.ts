/**
 * Fork: the capacity rule beside the slot gate (`agentSlots.mode: "observe"`). Reads the machine off
 * the decision path (forked, one at a time, time-limited) and records what the rule would answer;
 * never changes or delays an answer. Memory only: a restart starts at "elevated" (a calm wait).
 * Each answer also goes to a small capped log of its own, so a day of observe can be judged.
 */
import type { SlotKitObservation, SlotRuleStatus } from "@t3tools/contracts/waitFor";
import { AgentScope } from "@t3tools/shared/AgentScope";
import {
  countedStarting,
  DISPATCH_SAFETY_MS,
  liveReservations,
  liveStarting,
  onePerThread,
  type SlotReservation,
  type StartingEntry,
} from "@t3tools/shared/agentSlots";
import {
  CAPACITY_RULE,
  type CapacityDecision,
  type CapacityFacts,
  type CapacityPiece,
} from "@t3tools/shared/capacityRule";
import {
  capacityFactsOf,
  CGROUPS_AT_ONCE,
  inGroups,
  nodeCapacityHost,
  readBesideOoms,
  readBoxOomKills,
  readBoxPsi,
  readMachine,
  withBoxLimits,
  readPieceDemand,
  readPieceStartedAt,
  type CapacityHost,
} from "@t3tools/shared/capacityReadings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { RotatingFileSink } from "@t3tools/shared/logging";
import {
  type EnforceTier,
  OBSERVE_START_PRESSURE,
  observeSlotAnswers,
  slotRuleObservation,
  type SlotAnswer,
  type SlotReadings,
} from "@t3tools/shared/slotObserve";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FiberSet from "effect/FiberSet";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";
import { measurementWriter } from "../fork/measurement.ts";

/** The machine the rule reads; `null` is the real one. Tests put a fake here. */
export const SlotCapacityHost = Context.Reference<CapacityHost | null>(
  "t3/slots/SlotCapacityHost",
  {
    defaultValue: () => null,
  },
);

/** The longest the readings may take; after it the rule sees nothing ("unreadable", elevated). */
export const OBSERVE_READ_TIMEOUT = Duration.seconds(2);
/** Observations waiting for the one before; more are skipped and counted. */
export const OBSERVE_MAX_WAITING = 4;
/** Reads still hanging after their time limit; while this many hang no new read starts. */
export const OBSERVE_MAX_HANGING = 2;
/**
 * The observe log (`logs/slot-observe.ndjson`, beside the server trace): the trace rotates in about
 * 30 minutes, this keeps a day. A line is about 350 bytes, so one file holds about 12,000 answers;
 * with its two older files the log never takes more than 12 MB.
 */
export const OBSERVE_LOG_FILE = "slot-observe.ndjson";
const OBSERVE_LOG_MAX_BYTES = 4 * 1024 * 1024;
const OBSERVE_LOG_MAX_FILES = 2;

const encodeLogLine = Schema.encodeUnknownEffect(Schema.fromJsonString(Schema.Unknown));

/**
 * What `enforce` is asked beside an observed decision: the pieces as the rule beside it counts them
 * (the threads that show a run, then the starts' and held slots' kinds; `undefined`: a writer).
 */
export interface EnforceAsk {
  readonly visible: ReadonlySet<string>;
  readonly running: ReadonlyArray<string>;
  readonly starting: ReadonlyArray<string | undefined>;
  readonly kind: string | undefined;
  readonly today: ReadonlyArray<SlotAnswer>;
  readonly atMs: number;
}

/**
 * `enforce`'s answer to each of `today`; `kit`: its rule let it through and the host kit said busy
 * (what it said), else `null`.
 */
export interface EnforceAnswer {
  readonly answers: ReadonlyArray<{
    readonly decision: CapacityDecision;
    readonly kit: SlotKitObservation | null;
  }>;
  readonly readings: SlotReadings;
}

/** One slot decision, as the gate saw it before it changed its records. */
export interface SlotObserveInput {
  readonly today: ReadonlyArray<SlotAnswer>;
  readonly atMs: number;
  /** The capacity kind of the asks (`acquire`'s `kind`); absent: a writer (a slot wait names none). */
  readonly kind?: string | undefined;
  readonly starting: ReadonlyArray<StartingEntry>;
  /**
   * The live held slots as the gate counts them: memory as of the decision, the wait store when the
   * observation runs (off the decision path). A queued observation can be one agent off for a few
   * seconds (a hold used up or granted meanwhile). `undefined`: the store could not be read, which
   * is never a good read.
   */
  readonly held: Effect.Effect<ReadonlyArray<SlotReservation> | undefined>;
  /** `acquire`'s caller: its own held slot is used up by the start it asks for (counted once). */
  readonly callerThreadId?: string | undefined;
  readonly startGraceMs: number;
  /** The gate keeps `starting` (slots on with a limit); else the rule keeps its own allows. */
  readonly gateRecords: boolean;
  /**
   * While the gate keeps no records: the allowed start, under a token of its own that the gate's
   * `started` and `release` hand on (`started`, `released` here).
   */
  readonly ownStart?: StartingEntry | undefined;
  /**
   * The gate's `enforce` answer: its own rule state, fallback, learned costs and
   * the host kit, on the pieces counted here. Absent: the capacity rule alone (tests of the rule).
   */
  readonly enforce?: ((ask: EnforceAsk) => Effect.Effect<EnforceAnswer>) | undefined;
}

/** systemd nests `a-b-c.slice` as `a.slice/a-b.slice/a-b-c.slice`. */
export function slicePath(slice: string): string {
  const parts = slice.replace(/\.slice$/, "").split("-");
  return parts.map((_, index) => `/${parts.slice(0, index + 1).join("-")}.slice`).join("");
}

interface OwnPiece {
  readonly scope: { readonly unit: string; readonly slice: string } | undefined;
  /** A start's kind; absent (a running agent, a held slot): a writer. */
  readonly kind?: string | undefined;
}

/**
 * `readRunning`: the gate's projection read (every thread with an active run), `undefined` when
 * it failed; then the pieces are unknown and the rule answers "unreadable".
 */
export const makeSlotObserver = Effect.fn("makeSlotObserver")(function* (
  readRunning: Effect.Effect<{ readonly visible: ReadonlySet<string> } | undefined>,
) {
  const host = (yield* SlotCapacityHost) ?? nodeCapacityHost(yield* HostProcess.Platform);
  const uid = yield* HostProcess.UserId;
  // The systemd user manager's cgroup; agent scopes live below it. A wrong guess only reads as
  // "scope gone", which keeps the piece at its full cost.
  const userRoot = uid === undefined ? null : `/user.slice/user-${uid}.slice/user@${uid}.service`;
  const agentsBox = userRoot === null ? null : `${userRoot}${slicePath("app-t3code-agents.slice")}`;
  const agentScope = yield* AgentScope;
  const kind = CAPACITY_RULE.unknownKinds.other;
  const fibers = yield* FiberSet.make<void>();
  const lock = yield* Semaphore.make(1);
  const pressure = yield* Ref.make(OBSERVE_START_PRESSURE);
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  // No server config (tests): no log. A log that cannot be opened or written is skipped.
  const observeLog = Option.match(config, {
    onNone: () => undefined,
    onSome: ({ logsDir }) => {
      try {
        const sink = new RotatingFileSink({
          filePath: `${logsDir}/${OBSERVE_LOG_FILE}`,
          maxBytes: OBSERVE_LOG_MAX_BYTES,
          maxFiles: OBSERVE_LOG_MAX_FILES,
        });
        return { sink, record: measurementWriter(`${logsDir}/${OBSERVE_LOG_FILE}`, "slots") };
      } catch {
        return undefined;
      }
    },
  });
  const status = yield* Ref.make<SlotRuleStatus>({
    mode: "observe",
    last: null,
    observed: 0,
    disagreed: 0,
    skipped: 0,
  });
  let waiting = 0;
  let hanging = 0;
  /**
   * While the gate keeps no records (slots off), the agents allowed lately, kept as the gate keeps
   * its own (`liveStarting`): each counts until its dispatch ends, then for `startGraceMs` unless
   * its child shows a run (then it counts as that run, once). A dispatch that ends with no child
   * stops counting at once.
   */
  let ownStarts: ReadonlyArray<StartingEntry> = [];
  /**
   * While the gate keeps no records: held slots of the threads those starts were for, by key, until
   * they end. A start uses its thread's hold up, as the gate's `useUp` does with slots on (with slots
   * off the gate leaves it in the store), so the start and the hold never both count, not even once
   * the start stops counting (its child shows its run, or its dispatch ends).
   */
  const usedHolds = new Map<string, number>();
  /**
   * Slots off: threads allowed a start, noted at the decision (before any skip). The next good store
   * read uses their holds up, whatever became of the start meanwhile, and drops the notes. Slots on
   * drops them all, as does any decision outside observe mode (`outside`: it may grant a hold the
   * note must not take); a note no read took goes `DISPATCH_SAFETY_MS` after the thread's last start.
   */
  const startedThreads = new Map<string, number>();

  /** The machine and each piece; `boxes`: the slices of the pieces whose scope reads live. */
  const readAll = async (pieces: ReadonlyArray<OwnPiece>) => {
    // Agents start under the agents slice's limits and those of every group above it. Reads that
    // do not wait on each other start together: one after another, a busy server's event loop
    // stretched a hundred tiny reads past the time limit.
    const whole = await readMachine(host);
    const piecePath = (piece: OwnPiece) =>
      piece.scope === undefined || userRoot === null
        ? null
        : `${userRoot}${slicePath(piece.scope.slice)}`;
    const [machine, demands, startedAtMs] = await Promise.all([
      agentsBox === null ? whole : withBoxLimits(host, whole, agentsBox),
      // A piece reads four files: a group of pieces keeps at most `CGROUPS_AT_ONCE` files open.
      inGroups(pieces, CGROUPS_AT_ONCE / 4, (piece) => {
        const path = piecePath(piece);
        return path === null || piece.scope === undefined
          ? Promise.resolve(null)
          : readPieceDemand(host, whole.cgroup, `${path}/${piece.scope.unit}`);
      }),
      inGroups(pieces, CGROUPS_AT_ONCE, (piece) => {
        const path = piecePath(piece);
        return path === null || piece.scope === undefined
          ? Promise.resolve(null)
          : readPieceStartedAt(host, whole.cgroup, `${path}/${piece.scope.unit}`);
      }),
    ]);
    // Each agent runs in its scope under a cap below the machine's memory (the box's or one above
    // it): the narrower margin, as the kit's full tier. No scopes, no cap read or a cap at
    // or above the machine's total: the wide margin.
    const pieceCaps =
      agentScope.ownScope !== undefined &&
      typeof whole.totalMb === "number" &&
      typeof machine.totalMb === "number" &&
      machine.totalMb < whole.totalMb;
    const read: Array<CapacityPiece> = [];
    const boxes = new Set<string>();
    for (const [index, piece] of pieces.entries()) {
      const path = piecePath(piece);
      const demand = demands[index];
      if (path === null || demand === null || demand === undefined) {
        read.push({ kind: piece.kind ?? kind, demandMb: null });
        continue;
      }
      // The gate's records say this agent runs, so a scope that reads as gone keeps the piece
      // (its memory unread). Only the records end a piece.
      read.push({ kind, demandMb: demand.gone ? null : demand.demandMb });
      if (!demand.gone) boxes.add(path);
    }
    // A box with no live piece of its own passes no box pressure.
    const box = [...boxes].at(-1);
    const boxPsi = box === undefined ? null : await readBoxPsi(host, machine, box);
    const facts = capacityFactsOf(machine, { pieceCaps, pieces: read, boxPsi });
    return { machine, facts, boxes, startedAtMs };
  };
  const readFacts = async (pieces: ReadonlyArray<OwnPiece>): Promise<CapacityFacts> =>
    (await readAll(pieces)).facts;

  /** The kernel's OOM kill counter (Linux); `null` where there is none. */
  const readOomKills = async (): Promise<number | null | "unreadable"> => {
    if (host.platform !== "linux") return null;
    const read = await host.readFile("/proc/vmstat");
    const match = "text" in read ? /^oom_kill (\d+)$/m.exec(read.text) : null;
    return match === null ? "unreadable" : Number(match[1]);
  };

  /** Never fails, never waits past the time limit, never piles up hanging reads. */
  const timed = <A>(read: () => Promise<A>) =>
    Effect.suspend(() => {
      if (hanging >= OBSERVE_MAX_HANGING) {
        return Effect.succeed({ facts: null, readings: "busy" as SlotReadings });
      }
      hanging += 1;
      const promise = Promise.resolve()
        .then(read)
        .finally(() => {
          hanging -= 1;
        });
      return Effect.tryPromise({ try: () => promise, catch: () => "failed" as const }).pipe(
        Effect.timeout(OBSERVE_READ_TIMEOUT),
        Effect.map((facts): { facts: A | null; readings: SlotReadings } => ({
          facts,
          readings: "ok",
        })),
        Effect.catch((error) =>
          Effect.succeed({
            facts: null,
            readings: (error === "failed" ? "failed" : "slow") as SlotReadings,
          }),
        ),
      );
    });
  const readings = (pieces: ReadonlyArray<OwnPiece>) => timed(() => readFacts(pieces));

  /**
   * `enforce`: the machine, each running agent's demand and when its scope was made (by thread;
   * `null`: not known), the OOM kill counters (the kernel's and each agents' slice's) and the tier,
   * within the time limit. `null`: nothing could be read (busy, slow or failed).
   */
  const enforceReading = Effect.fn("SlotObserver.enforceReading")(function* (
    threadIds: ReadonlyArray<string>,
    knownSlices: ReadonlyArray<string> = [],
  ) {
    const scopes = yield* Effect.forEach(threadIds, (threadId) =>
      agentScope.ownScope === undefined ? Effect.undefined : agentScope.ownScope(threadId),
    );
    const read = yield* timed(async () => {
      const { machine, facts, boxes, startedAtMs } = await readAll(
        scopes.map((scope) => ({ scope })),
      );
      const demand = new Map(
        threadIds.map((threadId, index) => [threadId, facts.pieces?.[index]?.demandMb ?? null]),
      );
      const slices = [...new Set([...boxes, ...knownSlices])];
      const [oomKills, besideOoms, sliceKills] = await Promise.all([
        readOomKills(),
        agentsBox === null ? null : readBesideOoms(host, machine.cgroup, agentsBox),
        Promise.all(slices.map((slice) => readBoxOomKills(host, machine.cgroup, slice))),
      ]);
      const agentKills: Record<string, number> = {};
      for (const [index, slice] of slices.entries()) {
        const kills = sliceKills[index];
        if (kills !== null && kills !== undefined) agentKills[slice] = kills;
      }
      // Full: the gate can see each agent's memory and every OOM kill; anything else is basic.
      const tier: EnforceTier =
        machine.cgroup === "v2" &&
        agentScope.ownScope !== undefined &&
        userRoot !== null &&
        typeof oomKills === "number"
          ? "full"
          : "basic";
      return {
        facts,
        demand,
        startedAtMs: new Map(threadIds.map((id, index) => [id, startedAtMs[index] ?? null])),
        oomKills,
        agentKills: Object.keys(agentKills).length === 0 ? null : agentKills,
        besideOoms,
        tier,
      };
    });
    return read;
  });

  const run = Effect.fn("SlotObserver.run")(function* (
    input: SlotObserveInput,
    ownBefore: ReadonlyArray<StartingEntry>,
  ) {
    const running = yield* readRunning;
    // Off the decision path; a store read past the time limit leaves the pieces unknown.
    const heldRead =
      running === undefined
        ? Option.none()
        : yield* Effect.timeoutOption(input.held, OBSERVE_READ_TIMEOUT);
    // A store that could not be read is not an empty one: the pieces are unknown, the notes stay.
    const storeFailed = Option.isSome(heldRead) && heldRead.value === undefined;
    let pieces: ReadonlyArray<OwnPiece> | null = null;
    let ask: EnforceAsk | null = null;
    if (running !== undefined && Option.isSome(heldRead) && heldRead.value !== undefined) {
      // The starts of before the decision as they are now, read with the runs of now: a child
      // named or a dispatch ended while this waited is seen (else a child that shows its run
      // meanwhile would count twice).
      const before = new Set(ownBefore.map((entry) => entry.token));
      const own = ownStarts.filter((entry) => before.has(entry.token));
      // A child seen with a run counts as running from now on, as in the gate's own records.
      ownStarts = ownStarts.filter(
        (entry) => entry.childThreadId === undefined || !running.visible.has(entry.childThreadId),
      );
      const starting = countedStarting(
        liveStarting([...input.starting, ...own], running.visible, input.atMs, input.startGraceMs),
        running.visible,
      );
      const live = liveReservations(heldRead.value, input.atMs);
      if (!input.gateRecords) {
        for (const reservation of live) {
          if (startedThreads.has(reservation.threadId)) {
            usedHolds.set(reservation.key, reservation.untilMs);
          }
        }
        startedThreads.clear();
      }
      const held = onePerThread(
        live.filter(
          (reservation) =>
            reservation.threadId !== input.callerThreadId &&
            (input.gateRecords || !usedHolds.has(reservation.key)),
        ),
      );
      const scopes = yield* Effect.forEach([...running.visible], (threadId) =>
        agentScope.ownScope === undefined ? Effect.undefined : agentScope.ownScope(threadId),
      );
      pieces = [
        ...scopes.map((scope) => ({ scope })),
        ...starting.map((entry) => ({ scope: undefined, kind: entry.kind })),
        ...held.map(() => ({ scope: undefined })),
      ];
      ask = {
        visible: running.visible,
        running: [...running.visible],
        starting: [...starting.map((entry) => entry.kind), ...held.map(() => undefined)],
        kind: input.kind,
        today: input.today,
        atMs: input.atMs,
      };
    }
    // The decision `enforce` would make on these pieces, where the gate gives it; else the rule's.
    const answered = ask !== null && input.enforce !== undefined ? yield* input.enforce(ask) : null;
    const read =
      answered !== null
        ? { facts: null, readings: answered.readings }
        : pieces === null
          ? {
              facts: null,
              readings: (running === undefined || storeFailed ? "failed" : "slow") as SlotReadings,
            }
          : yield* readings(pieces);
    let answers = answered?.answers;
    if (answers === undefined) {
      const ruled = observeSlotAnswers(CAPACITY_RULE, {
        facts: read.facts,
        today: input.today,
        previous: yield* Ref.get(pressure),
        nowMs: input.atMs,
        kind: input.kind,
      });
      yield* Ref.set(pressure, ruled.pressure);
      answers = ruled.decisions.map((decision) => ({ decision, kit: null }));
    }
    const at = DateTime.formatIso(DateTime.makeUnsafe(input.atMs));
    for (const [index, { decision, kit }] of answers.entries()) {
      const ruleObservation = slotRuleObservation({
        at,
        today: input.today[index]!,
        decision,
        pieces: pieces === null ? null : pieces.length,
        readings: read.readings,
      });
      // The kit's numbers stay with its refusal, so a past answer can be explained.
      const observation =
        kit === null
          ? ruleObservation
          : { ...ruleObservation, rule: "refuse" as const, reason: "kit", kit };
      if (observeLog !== undefined) {
        const { today, rule, reason, level, costMb, owedMb, freeMb, marginMb } = observation;
        observeLog.record({
          at,
          today,
          rule,
          reason,
          level,
          costMb,
          owedMb,
          freeMb,
          marginMb,
          kind: decision.kind,
        });
        yield* encodeLogLine({ ...observation, kind: decision.kind }).pipe(
          Effect.flatMap((line) =>
            Effect.try({ try: () => observeLog.sink.write(`${line}\n`), catch: () => "unwritten" }),
          ),
          Effect.ignore,
        );
      }
      const disagreed = observation.rule !== observation.today;
      yield* Ref.update(status, (current) => ({
        ...current,
        last: observation,
        observed: current.observed + 1,
        disagreed: current.disagreed + (disagreed ? 1 : 0),
      }));
      yield* Effect.logInfo(
        `agent slots: the capacity rule would ${observation.rule} (today: ${observation.today})`,
        observation,
      );
    }
  });

  /** Forked at once; the caller never waits for it, and nothing it does fails the caller. */
  const observe = (input: SlotObserveInput): Effect.Effect<void> =>
    Effect.suspend(() => {
      if (input.today.length === 0) return Effect.void;
      // Kept at the call, before any skip, so a skipped allow still counts for the next ones.
      ownStarts = input.gateRecords
        ? []
        : liveStarting(ownStarts, new Set(), input.atMs, input.startGraceMs);
      for (const [key, untilMs] of usedHolds) {
        if (input.gateRecords || untilMs <= input.atMs) usedHolds.delete(key);
      }
      for (const [threadId, atMs] of startedThreads) {
        if (input.gateRecords || input.atMs - atMs >= DISPATCH_SAFETY_MS) {
          startedThreads.delete(threadId);
        }
      }
      const ownBefore = ownStarts;
      if (!input.gateRecords && input.ownStart !== undefined) {
        ownStarts = [...ownStarts, input.ownStart];
        if (input.callerThreadId !== undefined)
          startedThreads.set(input.callerThreadId, input.atMs);
      }
      if (waiting >= OBSERVE_MAX_WAITING) {
        return Ref.update(status, (current) => ({ ...current, skipped: current.skipped + 1 }));
      }
      waiting += 1;
      return lock
        .withPermits(1)(run(input, ownBefore))
        .pipe(
          Effect.catchCause((cause) =>
            Effect.logWarning("agent slots: the capacity rule could not be observed", { cause }),
          ),
          Effect.ensuring(
            Effect.sync(() => {
              waiting -= 1;
            }),
          ),
          // Not on the caller's stack: it runs once the decision is answered, whatever it reads.
          FiberSet.run(fibers, { startImmediately: false }),
          Effect.asVoid,
        );
    }).pipe(Effect.ignoreCause);

  return {
    observe,
    /** The reading `enforce` steps on, with how it went (`ok`, `slow`, `busy`, `failed`). */
    enforceReading,
    /** The gate's `started` with one of the rule's own tokens: the child that start names. */
    started: (token: number, childThreadId: string) =>
      Effect.sync(() => {
        ownStarts = ownStarts.map((entry) =>
          entry.token === token ? { ...entry, childThreadId } : entry,
        );
      }),
    /** The gate's `release`: the dispatch ended (as the gate ends its own entries). */
    released: (token: number, atMs: number) =>
      Effect.sync(() => {
        ownStarts = ownStarts.flatMap((entry) =>
          entry.token !== token
            ? [entry]
            : entry.childThreadId === undefined
              ? []
              : [entry.endedAtMs === undefined ? { ...entry, endedAtMs: atMs } : entry],
        );
      }),
    status: Ref.get(status),
    /** The gate decided outside observe mode (fixed, or settings unread): the notes go. */
    outside: Effect.sync(() => {
      startedThreads.clear();
    }),
    /** What the rule keeps in memory (for tests: nothing past the point it stops counting). */
    kept: Effect.sync(() => ({
      starts: ownStarts.length,
      usedHolds: usedHolds.size,
      notes: startedThreads.size,
    })),
  };
});
