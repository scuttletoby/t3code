// Gate in front of outbox claims and worktree preparation; an update, the update barrier or a machine
// drain (its own file, no time limit) closes it. The marker makes startup start held work once, after
// the update commits or the undrain (`runs`, `started`; a failed update restores the database). One
// that holds the barrier makes the next process boot behind it, until it lifts or expires.
import type { CommandId, RunId, ThreadId } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Latch from "effect/Latch";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

/** The parts of the server that must use one shared gate before an update may hold it, or before
 * `serve --hold-work` may serve. The scheduler runs every timed source (scheduled tasks, waits,
 * usage-limit recovery, webhooks, usage refresh). */
export const WORK_ADMISSION_CONSUMERS = [
  "outbox",
  "thread-launch",
  "recovery",
  "scheduler",
] as const;
export type WorkAdmissionConsumer = (typeof WORK_ADMISSION_CONSUMERS)[number];

export const UPDATE_HOLD_MARKER_FILE = "work-held-for-update.json";
/** Fork: `serve --hold-work` holds the gate from boot to exit; nothing in the process opens it. */
export const HOLD_WORK_BOOT_MESSAGE =
  "Work is held (--hold-work): no agent turn, launch, scheduled task, wait, usage-limit resume, project pull, linked-environment follow-up or T3 Connect tunnel starts until this server restarts without the flag. Provider status checks still run. The server is not broken.";
/** An older marker is left over from a hold that ended without clearing it, not this restart. */
export const UPDATE_HOLD_MAX_AGE_MS = 2 * 60 * 60_000;

/** How long an expired barrier whose lift failed (a marker that could not be written) waits before
 * the next try. */
export const EXPIRED_LIFT_RETRY_MS = 60_000;

const BarrierRun = Schema.Struct({ threadId: Schema.String, runId: Schema.String });
export type BarrierRun = typeof BarrierRun.Type;

const UpdateBarrier = Schema.Struct({
  /** Who raised it (a program's name), for the status and the log. */
  by: Schema.String,
  targetVersion: Schema.String,
  raisedAt: Schema.String,
  /** Runs the status saw live while it was up: the lift's resume check says what became of each. */
  runs: Schema.optional(Schema.Array(BarrierRun)),
});
export type UpdateBarrier = typeof UpdateBarrier.Type;

const UpdateHold = Schema.Struct({
  heldAt: Schema.String,
  targetVersion: Schema.String,
  /** The runs the first startup after the hold kept: later startups consider only these. */
  runs: Schema.optional(Schema.Array(Schema.String)),
  /** Runs a startup started (or was about to): they are never started again. */
  started: Schema.optional(Schema.Array(Schema.String)),
  /** The update barrier was up when the process wrote this. A build without the barrier reads the
   * marker as a plain update hold. */
  barrier: Schema.optional(UpdateBarrier),
});
export type UpdateHold = typeof UpdateHold.Type;

/** T3's own automatic update raised the barrier: the start after it lifts it (`startHeldWork`), as no
 * other program does. */
export const AUTOMATIC_UPDATE_BY = "T3 automatic update";

export const MACHINE_DRAIN_FILE = "machine-drain.json";

const MachineDrain = Schema.Struct({
  /** Who drained it (a program's name), for the status and the log. */
  by: Schema.String,
  /** `sleep`: the machine's sleep drained it and its wake ends it; `owner`: only an undrain does. */
  trigger: Schema.Literals(["owner", "sleep"]),
  since: Schema.String,
});
export type MachineDrain = typeof MachineDrain.Type;

/** What a fresh marker, or a machine drain, tells startup recovery. */
export interface HeldForUpdate {
  readonly heldAt: DateTime.Utc;
  readonly runs: ReadonlySet<string> | undefined;
  readonly started: ReadonlySet<string>;
}

/** A run as {@link takeRunsHeldForUpdate} reads it. */
interface HoldableRun {
  readonly id: string;
  readonly status: string;
  readonly startedAt: unknown;
  readonly userMessageId: string;
  readonly queueHeld?: boolean | undefined;
}

/**
 * Startup recovery's hold decision for one thread: the unclaimed runs that wait for the update to
 * commit, and how each starts then. They are taken out of `runs`, `unstartedRuns` and
 * `queuedRuns`, so nothing recovery does next (held queue, restart resend, cancel) reaches them.
 */
export const takeRunsHeldForUpdate = <Run extends HoldableRun>(
  hold: HeldForUpdate | undefined,
  thread: {
    /** The thread's runs as stored, before recovery rewound any. */
    readonly stored: ReadonlyArray<HoldableRun>;
    readonly runs: Array<Run>;
    readonly unstartedRuns: Array<Run>;
    readonly queuedRuns: Array<Run>;
    readonly bufferedMessageIds: ReadonlySet<string>;
    /** The run the stop cut goes on by itself after it (`runGoesOnAfterUpdate`). */
    readonly goesOn?: boolean;
  },
): ReadonlyArray<{
  readonly runId: Run["id"];
  readonly resume: "start" | "prepare" | "behind-held-run";
}> => {
  if (hold === undefined) return [];
  // A run recovery rewound (stored as running, never accepted by its provider) is not held: it
  // takes upstream's path (held queue or resend), with its attempt reset.
  const storedRuns = new Map(thread.stored.map((run) => [run.id, run] as const));
  const rewound = (run: Run) => {
    const before = storedRuns.get(run.id);
    return (
      before === undefined || before.status !== run.status || before.startedAt !== run.startedAt
    );
  };
  // The gate closed before the update's last quiet check, so every unclaimed start, preparation
  // or queued run left at the restart was saved after the hold, whatever its request time ("send
  // now", resume and retry keep their old one). The marker narrows this to the runs the first
  // startup kept, minus those a startup already started.
  const held = (run: Run) =>
    !rewound(run) &&
    run.queueHeld !== true &&
    !thread.bufferedMessageIds.has(run.userMessageId) &&
    !hold.started.has(run.id) &&
    (hold.runs === undefined || hold.runs.has(run.id));
  const startsAndPreparations = [
    ...thread.unstartedRuns,
    ...thread.runs.filter((run) => run.status === "preparing"),
  ].filter(held);
  // Queued runs start behind the held run or the continued one they wait for. With neither on this
  // thread nothing would start them, so they take the upstream path (the visible held queue).
  if (startsAndPreparations.length === 0 && thread.goesOn !== true) return [];
  const heldRuns = [...startsAndPreparations, ...thread.queuedRuns.filter(held)];
  const heldIds = new Set(heldRuns.map((run) => run.id));
  for (const list of [thread.runs, thread.unstartedRuns, thread.queuedRuns]) {
    const rest = list.filter((run) => !heldIds.has(run.id));
    list.length = 0;
    list.push(...rest);
  }
  return heldRuns.map((run) => ({
    runId: run.id,
    resume:
      run.status === "queued"
        ? "behind-held-run"
        : run.status === "preparing"
          ? "prepare"
          : "start",
  }));
};

export class UpdateHoldMarkerError extends Schema.TaggedError<UpdateHoldMarkerError>()(
  "UpdateHoldMarkerError",
  { reason: Schema.String },
) {}

/** Where the update marker lives: `<baseDir>/runtime`, beside the launcher's state. */
export interface UpdateHoldStore {
  /** `undefined` when there is no marker or it cannot be read; "invalid" when it is not one. */
  readonly read: Effect.Effect<UpdateHold | "invalid" | undefined>;
  readonly write: (hold: UpdateHold) => Effect.Effect<void, UpdateHoldMarkerError>;
  readonly clear: Effect.Effect<void>;
}

export const makeFileUpdateHoldStore = Effect.fn("workAdmission.makeFileUpdateHoldStore")(
  function* (baseDir: string) {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const runtimeDir = path.join(baseDir, "runtime");
    const file = path.join(runtimeDir, UPDATE_HOLD_MARKER_FILE);
    const json = Schema.fromJsonString(UpdateHold);
    const decode = Schema.decodeUnknownOption(json);
    const encode = Schema.encodeEffect(json);
    return {
      read: fs.readFileString(file).pipe(
        Effect.map((contents) => {
          const decoded = decode(contents);
          return decoded._tag === "Some" ? decoded.value : ("invalid" as const);
        }),
        Effect.catch((error) =>
          error.reason._tag === "NotFound"
            ? Effect.undefined
            : Effect.logWarning("The update hold marker could not be read.", {
                reason: error.reason._tag,
              }).pipe(Effect.as(undefined)),
        ),
      ),
      write: Effect.fn("workAdmission.writeUpdateHold")(
        function* (hold: UpdateHold) {
          yield* fs.makeDirectory(runtimeDir, { recursive: true });
          const staging = `${file}.tmp`;
          yield* fs.writeFileString(staging, yield* encode(hold));
          yield* fs.rename(staging, file);
        },
        Effect.mapError((error) => new UpdateHoldMarkerError({ reason: error.message })),
      ),
      clear: fs.remove(file, { force: true }).pipe(
        Effect.catch((error) =>
          Effect.logWarning("The update hold marker could not be removed.", {
            reason: error.message,
          }),
        ),
      ),
    } satisfies UpdateHoldStore;
  },
);

export const memoryUpdateHoldStore: Effect.Effect<
  UpdateHoldStore & {
    readonly current: Effect.Effect<UpdateHold | "invalid" | undefined>;
    readonly set: (hold: UpdateHold | "invalid" | undefined) => Effect.Effect<void>;
  }
> = Effect.gen(function* () {
  const marker = yield* Ref.make<UpdateHold | "invalid" | undefined>(undefined);
  return {
    read: Ref.get(marker),
    write: (hold) => Ref.set(marker, hold),
    clear: Ref.set(marker, undefined),
    current: Ref.get(marker),
    set: (hold) => Ref.set(marker, hold),
  };
});

/** The drain file, `<baseDir>/runtime/machine-drain.json`. */
export interface DrainStore {
  /** `undefined` when there is none; "invalid" when it cannot be read or is not one. */
  readonly read: Effect.Effect<MachineDrain | "invalid" | undefined>;
  readonly write: (drain: MachineDrain) => Effect.Effect<void, UpdateHoldMarkerError>;
  /** Fails when the file stays: the next boot would be drained. */
  readonly clear: Effect.Effect<void, UpdateHoldMarkerError>;
}

export const makeFileDrainStore = Effect.fn("workAdmission.makeFileDrainStore")(function* (
  baseDir: string,
) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const runtimeDir = path.join(baseDir, "runtime");
  const file = path.join(runtimeDir, MACHINE_DRAIN_FILE);
  const json = Schema.fromJsonString(MachineDrain);
  const decode = Schema.decodeUnknownOption(json);
  const encode = Schema.encodeEffect(json);
  const failed = (error: { readonly message: string }) =>
    new UpdateHoldMarkerError({ reason: error.message });
  return {
    read: fs.readFileString(file).pipe(
      Effect.map((contents) => {
        const decoded = decode(contents);
        return decoded._tag === "Some" ? decoded.value : ("invalid" as const);
      }),
      Effect.catch((error) =>
        error.reason._tag === "NotFound" ? Effect.undefined : Effect.succeed("invalid" as const),
      ),
    ),
    write: Effect.fn("workAdmission.writeDrain")(function* (drain: MachineDrain) {
      yield* fs.makeDirectory(runtimeDir, { recursive: true });
      const staging = `${file}.tmp`;
      yield* fs.writeFileString(staging, yield* encode(drain));
      yield* fs.rename(staging, file);
    }, Effect.mapError(failed)),
    clear: fs.remove(file, { force: true }).pipe(Effect.mapError(failed)),
  } satisfies DrainStore;
});

export const memoryDrainStore: Effect.Effect<
  DrainStore & {
    readonly current: Effect.Effect<MachineDrain | "invalid" | undefined>;
    readonly set: (drain: MachineDrain | "invalid" | undefined) => Effect.Effect<void>;
  }
> = Effect.gen(function* () {
  const file = yield* Ref.make<MachineDrain | "invalid" | undefined>(undefined);
  return {
    read: Ref.get(file),
    write: (drain) => Ref.set(file, drain),
    clear: Ref.set(file, undefined),
    current: Ref.get(file),
    set: (drain) => Ref.set(file, drain),
  };
});

/** A worktree preparation that waited at the gate when the last process stopped. */
export interface HeldPreparation {
  readonly commandId: CommandId;
  readonly threadId: ThreadId;
  readonly runId: RunId;
}

export interface WorkAdmissionGate {
  /** False for the default pass-through: nothing is held, so callers must not rely on `hold`. */
  readonly enforced: boolean;
  /** `serve --hold-work`: held from boot until the process exits; `release` keeps it held. */
  readonly heldFromBoot: boolean;
  /** Runs `effect` once the gate is open, counting it as in flight while it runs. */
  readonly admit: <A, E, R>(effect: Effect.Effect<A, E, R>) => Effect.Effect<A, E, R>;
  /** Closes the gate. New work waits; returns how many admitted units are still running. */
  readonly hold: Effect.Effect<number>;
  /** Opens the gate again, removes the update marker and lets waiting work start. */
  readonly release: Effect.Effect<void>;
  readonly inFlight: Effect.Effect<number>;
  readonly isHeld: Effect.Effect<boolean>;
  /** Each consumer says it admits its work through this gate. */
  readonly register: (consumer: WorkAdmissionConsumer) => Effect.Effect<void>;
  /** Consumers that never registered: an update must not hold a gate they do not use. */
  readonly missingConsumers: Effect.Effect<ReadonlyArray<WorkAdmissionConsumer>>;
  /** Records that new work is held for an update, for the next startup. */
  readonly markHeldForUpdate: (hold: UpdateHold) => Effect.Effect<void, UpdateHoldMarkerError>;
  /** A fresh marker: work saved while it was held never reached a provider. A stale or invalid
   * marker is removed and reads as none. On a drained machine the gate never opened, so all its
   * waiting work is held, whatever the marker's age, minus the runs a startup already started. */
  readonly heldForUpdate: Effect.Effect<HeldForUpdate | undefined>;
  /** Saves which runs this startup kept, unless an earlier startup after the hold already did. */
  readonly recordHeldRuns: (
    runIds: ReadonlyArray<string>,
  ) => Effect.Effect<void, UpdateHoldMarkerError>;
  /** Saves that these runs are being started; callers start them only once this succeeded. */
  readonly recordHeldRunsStarted: (
    runIds: ReadonlyArray<string>,
  ) => Effect.Effect<void, UpdateHoldMarkerError>;
  /** Every held run was started: removes the marker and says so through `heldWorkSettled`. */
  readonly finishHeldWork: Effect.Effect<void>;
  /** This process has started what an earlier update held, so it may hold work again. */
  readonly heldWorkSettled: Effect.Effect<boolean>;
  /** Startup recovery's way to start the work it kept for an update. */
  readonly setHeldWorkStarter: (start: Effect.Effect<void>) => Effect.Effect<void>;
  /** Starts the kept work. Startup calls it only once the update is committed, so a failed
   * update that rolls back has started nothing. It never fails. */
  readonly startHeldWork: Effect.Effect<void>;
  /** The thread-launch service's way to start a held worktree preparation again. */
  readonly setPreparationResumer: (
    resume: (preparation: HeldPreparation) => Effect.Effect<void>,
  ) => Effect.Effect<void>;
  readonly resumePreparation: (preparation: HeldPreparation) => Effect.Effect<void>;
  /** The update barrier, while it is up. */
  readonly barrier: Effect.Effect<UpdateBarrier | undefined>;
  /** Closes the gate for the barrier and records it in the marker. A barrier already up stays as it
   * was (`raised: false`). `inFlight`: admitted units still running. */
  readonly raiseBarrier: (input: {
    readonly by: string;
    readonly targetVersion: string;
  }) => Effect.Effect<
    { readonly raised: boolean; readonly barrier: UpdateBarrier; readonly inFlight: number },
    UpdateHoldMarkerError
  >;
  /** Adds runs the status saw live to the barrier record. Nothing when no barrier is up. */
  readonly noteBarrierRuns: (
    runs: ReadonlyArray<BarrierRun>,
  ) => Effect.Effect<void, UpdateHoldMarkerError>;
  /** Takes the barrier away; the gate opens unless an update hold (or `--hold-work`) still holds
   * it. Work an update held that startup deferred for the barrier starts before this returns.
   * `lifted: false` when none was up. */
  readonly liftBarrier: Effect.Effect<LiftedBarrier, UpdateHoldMarkerError>;
  /** Waits while the barrier is up: until it lifts, or at most until it would lift itself, so it
   * never waits for good. `true` when a barrier was up. */
  readonly waitForBarrierLift: Effect.Effect<boolean>;
  /** Waits until a barrier is up; returns at once when one is. */
  readonly waitForBarrierRaise: Effect.Effect<void>;
  /** The machine drain, while it is on. */
  readonly drain: Effect.Effect<MachineDrain | undefined>;
  /**
   * Closes the gate until {@link endDrain}, with no time limit, and writes the drain file first,
   * so a restart boots drained. An owner's drain takes over a sleep's (a wake then leaves it);
   * else one already on stays as it was (`started: false`).
   */
  readonly startDrain: (input: {
    readonly by: string;
    readonly trigger: MachineDrain["trigger"];
  }) => Effect.Effect<
    { readonly started: boolean; readonly drain: MachineDrain; readonly inFlight: number },
    UpdateHoldMarkerError
  >;
  /**
   * Ends the drain (`onlyTrigger: "sleep"`: only a sleep's, as a wake does). The file goes first;
   * the gate opens unless an update hold or the barrier still holds it, and work held through a
   * restart starts. A file that cannot be written or removed fails and leaves the machine drained.
   */
  readonly endDrain: (input?: {
    readonly onlyTrigger?: MachineDrain["trigger"] | undefined;
  }) => Effect.Effect<EndedDrain, UpdateHoldMarkerError>;
}

export type EndedDrain =
  | { readonly ended: false; readonly drain: MachineDrain | undefined }
  | { readonly ended: true; readonly drain: MachineDrain };

export type LiftedBarrier =
  | { readonly lifted: false }
  | {
      readonly lifted: true;
      readonly barrier: UpdateBarrier;
      /** Runs saved while work was held that start now, or after the update commits. */
      readonly heldRuns: ReadonlyArray<string>;
    };

type HeldStart = "not-asked" | "deferred" | "done";

interface GateState {
  readonly held: boolean;
  readonly inFlight: number;
  readonly barrier: UpdateBarrier | undefined;
  readonly drain: MachineDrain | undefined;
}

const holds = (current: GateState) =>
  current.held || current.barrier !== undefined || current.drain !== undefined;

const noDrainFile: DrainStore = {
  read: Effect.undefined,
  write: () => Effect.fail(new UpdateHoldMarkerError({ reason: "this gate keeps no drain file" })),
  clear: Effect.void,
};

const noMarker: UpdateHoldStore = {
  read: Effect.undefined,
  write: () => Effect.fail(new UpdateHoldMarkerError({ reason: "this gate keeps no marker" })),
  clear: Effect.void,
};

const markerSince = (hold: UpdateHold, nowMs: number) => {
  const heldAt = DateTime.make(hold.heldAt);
  if (heldAt._tag === "None") return undefined;
  const ageMs = nowMs - DateTime.toEpochMillis(heldAt.value);
  return ageMs >= 0 && ageMs <= UPDATE_HOLD_MAX_AGE_MS ? heldAt.value : undefined;
};

/** How long the barrier may stay up; 0 or less when expired or unreadable. A barrier nobody lifts
 * lifts itself at the marker's own age limit, so it never holds work for good. */
const barrierLeftMs = (barrier: UpdateBarrier, nowMs: number) => {
  const raisedAt = DateTime.make(barrier.raisedAt);
  if (raisedAt._tag === "None") return 0;
  const ageMs = nowMs - DateTime.toEpochMillis(raisedAt.value);
  return ageMs < 0 ? 0 : UPDATE_HOLD_MAX_AGE_MS - ageMs;
};

/** Recovery kept no run that still has to start, so a drain has nothing to keep back. */
const keepsNoRuns = (hold: UpdateHold | undefined) =>
  hold === undefined || hold.runs?.every((runId) => hold.started?.includes(runId)) === true;

const withoutBarrier = (hold: UpdateHold): UpdateHold => {
  const { barrier: _barrier, ...rest } = hold;
  return rest;
};

export const makeWorkAdmissionGate = Effect.fn("workAdmission.makeWorkAdmissionGate")(function* (
  options: {
    readonly marker?: UpdateHoldStore;
    readonly drainStore?: DrainStore;
    readonly heldFromBoot?: boolean;
  } = {},
) {
  const marker = options.marker ?? noMarker;
  const drainStore = options.drainStore ?? noDrainFile;
  const heldFromBoot = options.heldFromBoot === true;
  // A fresh marker that holds an unexpired barrier: this process boots behind it. An older build
  // reads the same marker as a plain update hold; a missing, unreadable or invalid one holds none.
  const bootMarker = yield* marker.read;
  const bootNowMs = DateTime.toEpochMillis(yield* DateTime.now);
  const bootBarrier =
    bootMarker === undefined ||
    bootMarker === "invalid" ||
    bootMarker.barrier === undefined ||
    markerSince(bootMarker, bootNowMs) === undefined ||
    barrierLeftMs(bootMarker.barrier, bootNowMs) <= 0
      ? undefined
      : bootMarker.barrier;
  // A drain file boots drained, however old: only an undrain ends it. One that cannot be read was
  // a drain too, so it boots drained rather than start work on a machine meant to go away.
  const bootDrainFile = yield* drainStore.read;
  const bootDrain: MachineDrain | undefined =
    bootDrainFile === "invalid"
      ? {
          by: "an unreadable drain file",
          trigger: "owner",
          since: DateTime.formatIso(yield* DateTime.now),
        }
      : bootDrainFile;
  const state = yield* Ref.make<GateState>({
    held: heldFromBoot,
    inFlight: 0,
    barrier: bootBarrier,
    drain: bootDrain,
  });
  // Hold, release, the barrier and the drain change the state, the latch and their file together:
  // a caller that goes away stops one only while it still waits for its turn.
  const transitions = yield* Semaphore.make(1);
  const serially = <A, E, R>(change: Effect.Effect<A, E, R>) =>
    transitions.withPermits(1)(Effect.uninterruptible(change));
  const registered = yield* Ref.make(new Set<WorkAdmissionConsumer>());
  // The fresh marker as this process last read or wrote it.
  const freshMarker = yield* Ref.make<UpdateHold | undefined>(undefined);
  const settled = yield* Ref.make(false);
  // Startup asked to start held work (the update committed) while the barrier was up: lift does.
  const heldStart = yield* Ref.make<HeldStart>("not-asked");
  const rewriteMarker = Effect.fn("workAdmission.rewriteMarker")(function* (
    change: (hold: UpdateHold) => UpdateHold,
  ) {
    const current = yield* Ref.get(freshMarker);
    if (current === undefined) {
      return yield* new UpdateHoldMarkerError({ reason: "no fresh update marker was read" });
    }
    const next = change(current);
    if (next === current) return;
    yield* marker.write(next);
    yield* Ref.set(freshMarker, next);
  });
  const heldWorkStarter = yield* Ref.make<Effect.Effect<void> | undefined>(undefined);
  const resumer = yield* Ref.make<
    ((preparation: HeldPreparation) => Effect.Effect<void>) | undefined
  >(undefined);
  const open = yield* Latch.make(
    !heldFromBoot && bootBarrier === undefined && bootDrain === undefined,
  );
  // Open while no barrier is up: Claude tool calls wait on it (cleanPauseGate.ts).
  const barrierDown = yield* Latch.make(bootBarrier === undefined);
  const barrierUp = yield* Latch.make(bootBarrier !== undefined);
  const runHeldWorkStarter = Ref.get(heldWorkStarter).pipe(
    Effect.flatMap((start) => start ?? Effect.void),
  );
  /** `serially`, then the held starts when `change` says so. They are part of the change: once it is
   * made nothing asks for them again, so a caller that goes away cannot stop them either. */
  const seriallyThenStart = <A extends { readonly startNow: boolean }, E>(
    change: Effect.Effect<A, E>,
  ) =>
    Effect.uninterruptibleMask((restore) =>
      restore(transitions.take(1)).pipe(
        Effect.andThen(Effect.ensuring(change, transitions.release(1))),
        Effect.tap(({ startNow }) => (startNow ? runHeldWorkStarter : Effect.void)),
      ),
    );
  /** Drops the barrier (only `only` when given). A marker whose held runs have not all started
   * keeps them without the barrier, so a crash before they start leaves a plain update hold. */
  const liftWhere = Effect.fn("workAdmission.liftBarrier")(function* (
    only?: (barrier: UpdateBarrier) => boolean,
  ) {
    const lifted = yield* seriallyThenStart(
      Effect.gen(function* () {
        const current = yield* Ref.get(state);
        const barrier = current.barrier;
        if (barrier === undefined || (only !== undefined && !only(barrier))) {
          return { lifted: false, startNow: false } as const;
        }
        const fresh = yield* Ref.get(freshMarker);
        const started = new Set(fresh?.started ?? []);
        const heldRuns = (fresh?.runs ?? []).filter((runId) => !started.has(runId));
        if (fresh !== undefined) {
          yield* rewriteMarker(withoutBarrier);
        } else if (current.held) {
          // An update hold still holds: its marker stays true, without the barrier.
          const existing = yield* marker.read;
          if (existing !== undefined && existing !== "invalid") {
            yield* marker.write(withoutBarrier(existing));
          }
        } else {
          yield* marker.clear;
        }
        yield* Ref.update(state, (next) => ({ ...next, barrier: undefined }));
        yield* barrierUp.close;
        yield* barrierDown.open;
        const drained = current.drain !== undefined;
        if (!current.held && !drained) yield* open.open;
        // A drain keeps the held work back: its end starts it.
        const keptBack = drained && !keepsNoRuns(fresh);
        const startNow = yield* Ref.modify(heldStart, (asked): [boolean, HeldStart] =>
          asked === "deferred" && !keptBack ? [true, "done"] : [false, asked],
        );
        return { lifted: true, barrier, heldRuns, startNow } as const;
      }),
    );
    if (!lifted.lifted) return { lifted: false } as const;
    return { lifted: true, barrier: lifted.barrier, heldRuns: lifted.heldRuns } as const;
  });
  /** Startup's ask to start held work: now, or by whatever lifts the barrier or ends the drain. With
   * nothing held it is done at once, so a drained machine can still be updated. */
  const startOrDefer = seriallyThenStart(
    Effect.gen(function* () {
      const current = yield* Ref.get(state);
      const waits =
        current.barrier !== undefined ||
        (current.drain !== undefined && !keepsNoRuns(yield* Ref.get(freshMarker)));
      yield* Ref.set(heldStart, waits ? "deferred" : "done");
      if (waits) {
        yield* Effect.logInfo(
          current.barrier !== undefined
            ? "Held work waits for the update barrier to lift."
            : "Held work waits for the machine to be undrained.",
        );
      }
      return { startNow: !waits };
    }),
  );
  const expireBarrier = Effect.fn("workAdmission.expireBarrier")(
    function* (barrier: UpdateBarrier) {
      const leftMs = barrierLeftMs(barrier, DateTime.toEpochMillis(yield* DateTime.now));
      yield* Effect.sleep(Duration.millis(Math.max(0, leftMs)));
      const lifted = yield* liftWhere((current) => current.raisedAt === barrier.raisedAt).pipe(
        Effect.tapError((error) =>
          Effect.logError("The expired update barrier could not be lifted yet; T3 tries again.", {
            reason: error.reason,
          }),
        ),
        // oxlint-disable-next-line t3code/no-unbounded-retry -- giving up would hold new work for good; ends when the marker can be written or someone else lifts
        Effect.retry(Schedule.spaced(Duration.millis(EXPIRED_LIFT_RETRY_MS))),
      );
      if (lifted.lifted) {
        yield* Effect.logWarning("Nobody lifted the update barrier in time: it lifted itself.", {
          by: barrier.by,
          targetVersion: barrier.targetVersion,
          raisedAt: barrier.raisedAt,
        });
      }
    },
    Effect.catchCause((cause) =>
      Effect.logError("The expired update barrier could not be lifted.", { cause }),
    ),
  );
  if (bootBarrier !== undefined) {
    yield* Effect.logInfo(
      "Booting behind the update barrier: continuations and held work start once it lifts.",
      bootBarrier,
    );
    yield* Effect.forkDetach(expireBarrier(bootBarrier));
  }
  if (bootDrain !== undefined) {
    yield* Effect.logInfo(
      "Booting drained: continuations and held work start once the machine is undrained.",
      bootDrain,
    );
  }
  const admit = <A, E, R>(effect: Effect.Effect<A, E, R>): Effect.Effect<A, E, R> =>
    Effect.uninterruptibleMask((restore) =>
      Effect.gen(function* () {
        // The held check and the count change in one step, so a unit admitted before `hold`
        // is always counted and none starts after it.
        while (true) {
          yield* restore(open.await);
          const admitted = yield* Ref.modify(state, (current): [boolean, GateState] =>
            holds(current)
              ? [false, current]
              : [true, { ...current, inFlight: current.inFlight + 1 }],
          );
          if (admitted) break;
        }
        return yield* restore(effect).pipe(
          Effect.ensuring(
            Ref.update(state, (current) => ({ ...current, inFlight: current.inFlight - 1 })),
          ),
        );
      }),
    );
  const gate: WorkAdmissionGate = {
    enforced: true,
    heldFromBoot,
    admit,
    hold: serially(
      Effect.gen(function* () {
        const inFlight = yield* Ref.modify(state, (current): [number, GateState] => [
          current.inFlight,
          { ...current, held: true },
        ]);
        yield* open.close;
        return inFlight;
      }),
    ),
    // The marker goes first: work released here must not be restarted by a later startup. Under
    // the barrier nothing is released, so the marker stays.
    release: heldFromBoot
      ? Effect.logWarning("Work stays held: this server was started with --hold-work.")
      : serially(
          Effect.gen(function* () {
            const before = yield* Ref.get(state);
            if (before.barrier !== undefined || before.drain !== undefined) {
              yield* Ref.update(state, (current) => ({ ...current, held: false }));
              return yield* Effect.logInfo(
                before.barrier !== undefined
                  ? "Work stays held: the update barrier is up."
                  : "Work stays held: the machine is drained.",
              );
            }
            yield* marker.clear;
            yield* Ref.update(state, (current) => ({ ...current, held: false }));
            yield* open.open;
          }),
        ),
    inFlight: Ref.get(state).pipe(Effect.map((current) => current.inFlight)),
    isHeld: Ref.get(state).pipe(Effect.map(holds)),
    register: (consumer) => Ref.update(registered, (current) => new Set([...current, consumer])),
    missingConsumers: Ref.get(registered).pipe(
      Effect.map((current) =>
        WORK_ADMISSION_CONSUMERS.filter((consumer) => !current.has(consumer)),
      ),
    ),
    markHeldForUpdate: (hold) =>
      Ref.get(state).pipe(
        Effect.flatMap(({ barrier }) =>
          marker.write(barrier === undefined ? hold : { ...hold, barrier }),
        ),
      ),
    heldForUpdate: Effect.gen(function* () {
      const hold = yield* marker.read;
      yield* Ref.set(freshMarker, undefined);
      const { barrier, drain } = yield* Ref.get(state);
      // An undrain before startup asked for its held work does not change what this boot found.
      const bootedDrained = bootDrain !== undefined && (yield* Ref.get(heldStart)) === "not-asked";
      if (drain !== undefined || bootedDrained) {
        const now = yield* DateTime.now;
        const started = hold === undefined || hold === "invalid" ? [] : (hold.started ?? []);
        yield* Ref.set(freshMarker, {
          heldAt: DateTime.formatIso(now),
          targetVersion:
            hold === undefined || hold === "invalid" ? "machine drain" : hold.targetVersion,
          started,
          ...(barrier === undefined ? {} : { barrier }),
        });
        return { heldAt: now, runs: undefined, started: new Set(started) };
      }
      if (hold === undefined) return undefined;
      const since =
        hold === "invalid"
          ? undefined
          : markerSince(hold, DateTime.toEpochMillis(yield* DateTime.now));
      if (hold === "invalid" || since === undefined) {
        // Left over from a hold that ended without clearing it: none of its work is held now.
        yield* Effect.logWarning("Removing a stale or invalid update hold marker.", {
          heldAt: hold === "invalid" ? undefined : hold.heldAt,
        });
        yield* marker.clear;
        return undefined;
      }
      yield* Ref.set(freshMarker, hold);
      return {
        heldAt: since,
        runs: hold.runs === undefined ? undefined : new Set(hold.runs),
        started: new Set(hold.started ?? []),
      };
    }),
    recordHeldRuns: (runIds) =>
      rewriteMarker((hold) => (hold.runs !== undefined ? hold : { ...hold, runs: [...runIds] })),
    recordHeldRunsStarted: (runIds) =>
      rewriteMarker((hold) => ({
        ...hold,
        started: [...new Set([...(hold.started ?? []), ...runIds])],
      })),
    finishHeldWork: marker.clear.pipe(
      Effect.andThen(Ref.set(freshMarker, undefined)),
      Effect.andThen(Ref.set(settled, true)),
    ),
    heldWorkSettled: Ref.get(settled),
    setHeldWorkStarter: (start) => Ref.set(heldWorkStarter, start),
    // Held from boot: the marker stays for the next start without the flag, which starts it.
    // Behind the barrier the lift starts it; the marker keeps the runs until then.
    startHeldWork: heldFromBoot
      ? Effect.void
      : liftWhere((barrier) => barrier.by === AUTOMATIC_UPDATE_BY).pipe(
          Effect.catchTags({
            UpdateHoldMarkerError: (error) =>
              Effect.logError("The automatic update's barrier could not be lifted after it.", {
                reason: error.reason,
              }),
          }),
          Effect.andThen(startOrDefer),
          Effect.asVoid,
        ),
    setPreparationResumer: (resume) => Ref.set(resumer, resume),
    resumePreparation: (preparation) =>
      Ref.get(resumer).pipe(
        Effect.flatMap((resume) =>
          resume === undefined
            ? Effect.logError(
                "A held worktree preparation cannot start again: no thread-launch service uses this gate.",
                preparation,
              )
            : resume(preparation),
        ),
      ),
    barrier: Ref.get(state).pipe(Effect.map((current) => current.barrier)),
    raiseBarrier: (input) =>
      serially(
        Effect.gen(function* () {
          const before = yield* Ref.get(state);
          if (before.barrier !== undefined) {
            return { raised: false, barrier: before.barrier, inFlight: before.inFlight };
          }
          // Until startup has started what the last update held, the marker's `runs` and `started`
          // are its own; under `--hold-work` that is never.
          if (!(yield* Ref.get(settled))) {
            return yield* new UpdateHoldMarkerError({
              reason: heldFromBoot
                ? "this server holds all work (--hold-work)"
                : "work held by the last update has not all started yet",
            });
          }
          const barrier: UpdateBarrier = {
            by: input.by,
            targetVersion: input.targetVersion,
            raisedAt: DateTime.formatIso(yield* DateTime.now),
          };
          const inFlight = yield* Ref.modify(state, (current): [number, GateState] => [
            current.inFlight,
            { ...current, barrier },
          ]);
          yield* open.close;
          yield* barrierDown.close;
          // An update hold's marker (gate closed since its `heldAt`) keeps its fields. On an open
          // gate a marker is one a failed clear left, and is replaced.
          const existing = before.held ? yield* marker.read : undefined;
          const next =
            existing === undefined || existing === "invalid"
              ? { heldAt: barrier.raisedAt, targetVersion: barrier.targetVersion, barrier }
              : { ...existing, barrier };
          yield* marker.write(next).pipe(
            Effect.tapError(() =>
              Effect.gen(function* () {
                yield* Ref.update(state, (current) => ({ ...current, barrier: undefined }));
                yield* barrierDown.open;
                if (!before.held && before.drain === undefined) yield* open.open;
              }),
            ),
          );
          yield* barrierUp.open;
          yield* Effect.forkDetach(expireBarrier(barrier));
          return { raised: true, barrier, inFlight };
        }),
      ),
    noteBarrierRuns: (runs) =>
      serially(
        Effect.gen(function* () {
          const barrier = (yield* Ref.get(state)).barrier;
          if (barrier === undefined) return;
          const known = new Set((barrier.runs ?? []).map((run) => run.runId));
          const added = runs.filter((run) => !known.has(run.runId));
          if (added.length === 0) return;
          const next: UpdateBarrier = { ...barrier, runs: [...(barrier.runs ?? []), ...added] };
          if ((yield* Ref.get(freshMarker)) !== undefined) {
            yield* rewriteMarker((hold) => ({ ...hold, barrier: next }));
          } else {
            const existing = yield* marker.read;
            yield* marker.write(
              existing === undefined || existing === "invalid"
                ? { heldAt: barrier.raisedAt, targetVersion: barrier.targetVersion, barrier: next }
                : { ...existing, barrier: next },
            );
          }
          yield* Ref.update(state, (current) => ({ ...current, barrier: next }));
        }),
      ),
    liftBarrier: liftWhere(),
    waitForBarrierLift: Effect.gen(function* () {
      const barrier = (yield* Ref.get(state)).barrier;
      if (barrier === undefined) return false;
      const leftMs = barrierLeftMs(barrier, DateTime.toEpochMillis(yield* DateTime.now));
      if (leftMs > 0) yield* barrierDown.await.pipe(Effect.timeoutOption(Duration.millis(leftMs)));
      return true;
    }),
    waitForBarrierRaise: Effect.asVoid(barrierUp.await),
    drain: Ref.get(state).pipe(Effect.map((current) => current.drain)),
    startDrain: (input) =>
      serially(
        Effect.gen(function* () {
          const before = yield* Ref.get(state);
          const takesOver = before.drain?.trigger === "sleep" && input.trigger === "owner";
          if (before.drain !== undefined && !takesOver) {
            return { started: false, drain: before.drain, inFlight: before.inFlight };
          }
          const drain: MachineDrain =
            before.drain !== undefined
              ? { ...before.drain, by: input.by, trigger: input.trigger }
              : { ...input, since: DateTime.formatIso(yield* DateTime.now) };
          yield* drainStore.write(drain);
          const inFlight = yield* Ref.modify(state, (current): [number, GateState] => [
            current.inFlight,
            { ...current, drain },
          ]);
          yield* open.close;
          return { started: true, drain, inFlight };
        }),
      ),
    endDrain: Effect.fn("workAdmission.endDrain")(function* (input?: {
      readonly onlyTrigger?: MachineDrain["trigger"] | undefined;
    }) {
      const ended = yield* seriallyThenStart(
        Effect.gen(function* () {
          const current = yield* Ref.get(state);
          const drain = current.drain;
          if (
            drain === undefined ||
            (input?.onlyTrigger !== undefined && drain.trigger !== input.onlyTrigger)
          ) {
            return { ended: false, drain, startNow: false } as const;
          }
          // From here the marker alone keeps the held runs: a stop before they all started leaves a
          // plain update hold, as young as this undrain.
          const heldAt = DateTime.formatIso(yield* DateTime.now);
          if ((yield* Ref.get(freshMarker)) !== undefined) {
            yield* rewriteMarker((hold) => ({ ...hold, heldAt }));
          }
          yield* drainStore.clear;
          yield* Ref.update(state, (next) => ({ ...next, drain: undefined }));
          if (!current.held && current.barrier === undefined) yield* open.open;
          const startNow = yield* Ref.modify(heldStart, (asked): [boolean, HeldStart] =>
            asked === "deferred" && current.barrier === undefined ? [true, "done"] : [false, asked],
          );
          return { ended: true, drain, startNow } as const;
        }),
      );
      return ended.ended
        ? { ended: true, drain: ended.drain }
        : { ended: false, drain: ended.drain };
    }),
  };
  return gate;
});

const passThrough: WorkAdmissionGate = {
  enforced: false,
  heldFromBoot: false,
  admit: (effect) => effect,
  hold: Effect.succeed(0),
  release: Effect.void,
  inFlight: Effect.succeed(0),
  isHeld: Effect.succeed(false),
  register: () => Effect.void,
  missingConsumers: Effect.succeed(WORK_ADMISSION_CONSUMERS),
  markHeldForUpdate: noMarker.write,
  heldForUpdate: Effect.undefined,
  recordHeldRuns: () => Effect.void,
  recordHeldRunsStarted: () => Effect.void,
  finishHeldWork: Effect.void,
  heldWorkSettled: Effect.succeed(true),
  setHeldWorkStarter: () => Effect.void,
  startHeldWork: Effect.void,
  setPreparationResumer: () => Effect.void,
  resumePreparation: () => Effect.void,
  barrier: Effect.undefined,
  raiseBarrier: () => Effect.fail(new UpdateHoldMarkerError({ reason: "this gate holds nothing" })),
  noteBarrierRuns: () => Effect.void,
  liftBarrier: Effect.succeed({ lifted: false }),
  waitForBarrierLift: Effect.succeed(false),
  waitForBarrierRaise: Effect.never,
  drain: Effect.undefined,
  startDrain: () => Effect.fail(new UpdateHoldMarkerError({ reason: "this gate holds nothing" })),
  endDrain: () => Effect.succeed({ ended: false, drain: undefined }),
};

/** The server provides one shared gate. Tests and tools that do not see the pass-through, which
 * holds nothing; automatic updates refuse to run on it (see `enforced` and `missingConsumers`). */
export class WorkAdmission extends Context.Reference<WorkAdmissionGate>("t3/workAdmission", {
  defaultValue: () => passThrough,
}) {}
