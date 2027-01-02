/**
 * Fork: whether an update may stop T3's terminals (issue 886). A terminal is idle only when two good
 * process scans at least a second apart show no command of its shell and nothing was typed or printed
 * in between. What a command is, the terminal manager decides for the UI too: an async prompt helper
 * is none. What a shell does itself without a child or output (a plain `read`) does not count.
 */
import { TerminalProcessChangedError, type TerminalWriteInput } from "@t3tools/contracts";
import type { PtyProcess } from "@t3tools/shared/PtyAdapter";
import { getTerminalLabel } from "@t3tools/shared/terminalLabels";
import type * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Latch from "effect/Latch";
import type * as Option from "effect/Option";
import * as Result from "effect/Result";

import type { UpdateBarrier, WorkAdmissionGate } from "../workAdmission.ts";

interface Shell {
  readonly threadId: string;
  readonly label: string;
  readonly shell: string;
  /** Goes up with each input and output: two equal readings had nothing in between. */
  activity: number;
  /** When its running command was first seen. */
  commandSince: number | undefined;
}

interface Sample {
  readonly hasRunningSubprocess: boolean;
  /** The shell itself is missing from the table, which is not the same as idle. */
  readonly unknownRoot?: boolean;
}

/** What the UI shows as no command, but the stop check must not take for an idle shell. */
export const unknownRootSample = {
  hasRunningSubprocess: false,
  childCommand: null,
  processIds: [],
  unknownRoot: true,
};

/** A terminal the stop check names. `unknown`: two scans could not tell, so it is neither. */
export interface TerminalAtStop {
  readonly threadId: string;
  readonly label: string;
  readonly why: string;
  readonly since: number | null;
  readonly unknown: boolean;
}

/** Only used a moment ago: by itself that ends without anybody doing something. */
export const onlyInUse = (terminal: TerminalAtStop) => !terminal.unknown && terminal.since === null;

interface Closed {
  readonly gate: WorkAdmissionGate;
  readonly raisedAt: string;
}

const BETWEEN_SCANS = "1 second";
/** One scan: the resource monitor's own 5 seconds, then one `ps` (or PowerShell) in its place. Two
 * scans still fit in the 20 seconds `/ended` has for an answer. */
const SCAN_WITHIN = "9 seconds";
/** Between two looks at a terminal that is only in use: doubles up to the limit. */
const IN_USE_PAUSE_MS = 5_000;
const IN_USE_PAUSE_LIMIT_MS = 30_000;

export type TerminalStop = ReturnType<ReturnType<typeof makeTerminalStop>["stop"]>;

/** One per terminal manager, on the same PTYs that receive the input. */
export function makeTerminalStop(clock: Clock.Clock) {
  const shells = new Map<PtyProcess, Shell>();
  let changed = Latch.makeUnsafe();
  let admitting = 0;
  const drained = Latch.makeUnsafe(true);
  let held: (Closed & { readonly reopened: Latch.Latch }) | undefined;
  const wake = () => {
    changed.openUnsafe();
    changed = Latch.makeUnsafe();
  };
  const reopen = () => {
    held?.reopened.openUnsafe();
    held = undefined;
  };

  // The whole operation counts, with its permission checks and its wait for earlier writes.
  const admit = <A, E, R>(work: Effect.Effect<A, E, R>) =>
    Effect.uninterruptibleMask((restore) =>
      Effect.gen(function* () {
        while (held) {
          const closed = held;
          const barrier = yield* closed.gate.barrier;
          if (held !== closed) continue;
          if (barrier?.raisedAt !== closed.raisedAt) {
            reopen();
            continue;
          }
          yield* Effect.interruptible(
            Effect.race(closed.gate.waitForBarrierLift, closed.reopened.await),
          );
        }
        if (admitting === 0) drained.closeUnsafe();
        admitting++;
        return yield* restore(work).pipe(
          Effect.ensuring(
            Effect.sync(() => {
              admitting--;
              if (!admitting) drained.openUnsafe();
            }),
          ),
        );
      }),
    );

  const start = (
    process: PtyProcess,
    session: { readonly threadId: string; readonly terminalId: string },
    shell: string,
  ) => {
    shells.set(process, {
      threadId: session.threadId,
      label: getTerminalLabel(session.terminalId),
      shell,
      activity: 0,
      commandSince: undefined,
    });
  };
  const end = (process: PtyProcess) => {
    if (shells.delete(process)) wake();
  };
  const touch = (process: PtyProcess) => {
    const shell = shells.get(process);
    if (shell) shell.activity++;
  };
  const observe = (process: PtyProcess, sample: Sample) => {
    const shell = shells.get(process);
    if (!shell || sample.unknownRoot) return;
    const command = sample.hasRunningSubprocess;
    if (command === (shell.commandSince !== undefined)) return;
    shell.commandSince = command ? clock.currentTimeMillisUnsafe() : undefined;
    wake();
  };

  // A write queued behind an update belongs only to the PTY that received it.
  const pin = Effect.fn("terminal.pinHeldWrite")(function* (
    input: TerminalWriteInput,
    getSession: (
      threadId: string,
      terminalId: string,
    ) => Effect.Effect<Option.Option<{ process: PtyProcess | null }>>,
  ) {
    if (input.expectedPid !== undefined) return input;
    const session = yield* getSession(input.threadId, input.terminalId);
    if (session._tag === "None" || !session.value.process)
      return yield* new TerminalProcessChangedError();
    return { ...input, expectedPid: session.value.process.pid };
  });

  const stop = <E>(
    acquire: Effect.Effect<{
      readonly inspector: Result.Result<
        (pid: number, shell: string) => Effect.Effect<Sample, E>,
        E
      >;
    }>,
    pastes: Pick<WeakMap<PtyProcess, unknown>, "has">,
  ) => {
    const inScope = (threads: ReadonlySet<string> | undefined) =>
      [...shells].filter(([, shell]) => threads === undefined || threads.has(shell.threadId));
    /** The shells one process table could answer for. */
    const scan = Effect.fn("terminal.scanForUpdateStop")(function* (
      threads: ReadonlySet<string> | undefined,
    ) {
      const good = new Set<PtyProcess>();
      if (!inScope(threads).length) return good;
      yield* Effect.gen(function* () {
        // A `ps` table read because the resource monitor failed is as good as the monitor's own.
        const { inspector } = yield* acquire;
        if (Result.isFailure(inspector)) return;
        for (const [process, shell] of inScope(threads)) {
          if (!Number.isInteger(process.pid)) continue;
          const sample = yield* inspector.success(process.pid, shell.shell);
          if (sample.unknownRoot) continue;
          observe(process, sample);
          good.add(process);
        }
      }).pipe(Effect.timeout(SCAN_WITHIN), Effect.ignore);
      return good;
    });
    // Only what a good scan saw: an older sample is no answer once the inspection fails.
    const commands = (
      threads: ReadonlySet<string> | undefined,
      good: ReadonlySet<PtyProcess>,
    ): TerminalAtStop[] =>
      inScope(threads).flatMap(([process, { threadId, label, commandSince }]) =>
        commandSince === undefined || !good.has(process)
          ? []
          : [
              {
                threadId,
                label,
                why: "terminal command running",
                since: commandSince,
                unknown: false,
              },
            ],
      );
    const twoScans = Effect.fnUntraced(function* (
      threads: ReadonlySet<string> | undefined,
      close: Closed | undefined,
    ) {
      const before = new Map(inScope(threads).map(([process, shell]) => [process, shell.activity]));
      const first = yield* scan(threads);
      const running = commands(threads, first);
      if (running.length) return { named: running, writing: admitting > 0 };
      yield* Effect.sleep(BETWEEN_SCANS);
      // Nothing runs between this look and the close, so no write slips in before the last scan.
      const writing = admitting > 0;
      if (close && !writing && held?.raisedAt !== close.raisedAt)
        held = { ...close, reopened: Latch.makeUnsafe() };
      const second = yield* scan(threads);
      const named = commands(threads, second);
      for (const [process, shell] of inScope(threads)) {
        const { threadId, label, activity, commandSince } = shell;
        if (commandSince !== undefined && second.has(process)) continue;
        const unknown = before.has(process) && !first.has(process) && !second.has(process);
        const quiet =
          first.has(process) &&
          second.has(process) &&
          before.get(process) === activity &&
          !pastes.has(process);
        if (quiet) continue;
        named.push({
          threadId,
          label,
          why: unknown ? "T3 cannot tell whether it is idle" : "terminal in use a moment ago",
          since: null,
          unknown,
        });
      }
      return { named, writing };
    });
    /** With `close`, terminal input is closed before the last scan and stays closed only when every
     * terminal is idle; any other end, an interruption included, opens it again. */
    const check = (input: { threads?: ReadonlySet<string>; close?: Closed | undefined } = {}) =>
      twoScans(input.threads, input.close).pipe(
        Effect.onExit((exit) =>
          Effect.sync(() => {
            const idle = Exit.isSuccess(exit) && !exit.value.writing && !exit.value.named.length;
            if (input.close && !idle) reopen();
          }),
        ),
      );
    return {
      check,
      /** For a status that waits for other work anyway: one scan, and input is open. */
      running: Effect.suspend(() => {
        reopen();
        return scan(undefined).pipe(
          Effect.map((good) => ({ named: commands(undefined, good), writing: admitting > 0 })),
        );
      }),
      release: (barrier: UpdateBarrier) => {
        if (held?.raisedAt === barrier.raisedAt) reopen();
      },
      /** Returns once `check` names none of these threads' terminals, or with those it cannot tell. */
      whenEnded: Effect.fn("terminal.whenEnded")(function* (threads: ReadonlySet<string>) {
        if (!threads.size) {
          yield* drained.await;
          return [];
        }
        let pauseMs = IN_USE_PAUSE_MS;
        while (true) {
          const next = changed;
          const { named } = yield* check({ threads });
          const unknown = named.filter((terminal) => terminal.unknown);
          if (unknown.length || !named.length) return unknown;
          // A running command ends with a change; the time limit finds an inspection that began to
          // fail meanwhile. A used terminal goes quiet without one, so it is asked about again.
          const inUse = named.every(onlyInUse);
          yield* next.await.pipe(Effect.timeoutOption(inUse ? pauseMs : IN_USE_PAUSE_LIMIT_MS));
          pauseMs = inUse ? Math.min(pauseMs * 2, IN_USE_PAUSE_LIMIT_MS) : IN_USE_PAUSE_MS;
        }
      }),
    };
  };
  return { admit, holding: () => held !== undefined, pin, start, end, touch, observe, stop };
}
