import { TerminalProcessChangedError, type TerminalWriteInput } from "@t3tools/contracts";
import type * as Option from "effect/Option";
import * as Result from "effect/Result";
import type { PtyProcess } from "@t3tools/shared/PtyAdapter";
import type * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Latch from "effect/Latch";
import * as Semaphore from "effect/Semaphore";

import type { UpdateBarrier, WorkAdmissionGate } from "../workAdmission.ts";

interface Shell {
  readonly threadId: string;
  readonly shell: string;
  observed: number;
  // Direct children only. A build starting another compiler is still the same build.
  commands: Map<string, number>;
  pending: number | undefined;
  prompts: number;
  promptMarker?: string;
  tail: string;
}

interface Sample {
  readonly hasRunningSubprocess: boolean;
  readonly processIds: readonly number[];
  readonly commandIds?: readonly string[];
  readonly unknownRoot?: boolean;
}

// The UI ignores prompt helpers. The stop check must also see those children,
// and distinguish an absent shell in a partial table from an idle shell.
export const idleShellSample = (unknownRoot: boolean, commandIds: string[] = []) => ({
  hasRunningSubprocess: false,
  childCommand: null,
  processIds: [],
  unknownRoot,
  commandIds,
});

export type TerminalStop = ReturnType<ReturnType<typeof makeTerminalStop>["stop"]>;

/** One instance per manager. Inspect the same PTYs that receive input, independent of
 * UI delivery, dropped metadata or the interval between process table snapshots. */
export function makeTerminalStop(clock: Clock.Clock) {
  const shells = new Map<PtyProcess, Shell>();
  const scans = Semaphore.makeUnsafe(1);
  let changed = Latch.makeUnsafe();
  let admitting = 0;
  const drained = Latch.makeUnsafe(true);
  let revision = 0;
  let sequence = 0;
  const observation = () => ++sequence;
  let held: { readonly gate: WorkAdmissionGate; readonly raisedAt: string } | undefined;
  const wake = () => {
    changed.openUnsafe();
    changed = Latch.makeUnsafe();
  };

  // During drain a command may still need input (including another chunk of a paste).
  // Count the entire operation, including permission checks and waits for earlier writes.
  const admit = <A, E, R>(work: Effect.Effect<A, E, R>) =>
    Effect.uninterruptibleMask((restore) =>
      Effect.gen(function* () {
        while (held) {
          const previous = held;
          const barrier = yield* previous.gate.barrier;
          if (held !== previous) continue;
          if (barrier?.raisedAt !== previous.raisedAt) {
            held = undefined;
            continue;
          }
          yield* Effect.interruptible(previous.gate.waitForBarrierLift);
        }
        if (admitting === 0) drained.closeUnsafe();
        admitting++;
        revision++;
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

  const start = (process: PtyProcess, threadId: string, shell: string) => {
    shells.set(process, {
      threadId,
      shell,
      observed: observation(),
      commands: new Map(),
      pending: clock.currentTimeMillisUnsafe(),
      prompts: 1,
      tail: "",
    });
  };
  const end = (process: PtyProcess) => {
    if (shells.delete(process)) wake();
  };
  const input = (process: PtyProcess, data: string) => {
    const shell = shells.get(process);
    if (!shell || !data) return;
    revision++;
    shell.observed = observation();
    shell.pending ??= clock.currentTimeMillisUnsafe();
    shell.tail = "";
    shell.prompts += data.match(/\r\n|[\r\n\x03\x04]/g)?.length ?? 0;
  };
  // PTY write is enqueue-only. Idle samples (even many of them) cannot acknowledge
  // input. Wait for shell integration, a line editor entering its next prompt,
  // an observed job, or exit. Ordinary output and echo are not acknowledgements.
  const output = (process: PtyProcess, data: string) => {
    const shell = shells.get(process);
    if (!shell || shell.pending === undefined) return;
    const text = shell.tail + data;
    shell.tail = text.slice(-10);
    // A shell may send both OSC 133 and bracketed-paste mode for the same
    // prompt, even in different chunks. Count only one protocol per PTY.
    const marker =
      shell.promptMarker ?? (text.includes("\x1b]133;A") ? "\x1b]133;A" : "\x1b[?2004h");
    if (!text.includes(marker)) return;
    shell.promptMarker = marker;
    shell.tail = "";
    revision++;
    if (--shell.prompts > 0) return;
    shell.prompts = 0;
    shell.pending = undefined;
    wake();
  };
  const observe = (stamp: number, process: PtyProcess, result: Sample) => {
    const shell = shells.get(process);
    if (!shell || result.unknownRoot || shell.observed > stamp) return false;
    const ids =
      result.commandIds ?? result.processIds.filter((pid) => pid !== process.pid).map(String);
    if (result.hasRunningSubprocess && !ids.length) return false;
    shell.observed = stamp;
    const previous = shell.commands;
    if (previous.size === ids.length && ids.every((id) => previous.has(id))) return true;
    const now = clock.currentTimeMillisUnsafe();
    const next = new Map<string, number>();
    for (const id of ids) {
      const known = previous.get(id);
      next.set(id, known ?? shell.pending ?? now);
      if (
        known === undefined &&
        shell.pending !== undefined &&
        shell.promptMarker &&
        shell.prompts === 1
      ) {
        shell.pending = undefined;
        shell.prompts = 0;
      }
    }
    shell.commands = next;
    wake();
    return true;
  };
  const running = () =>
    [...shells.values()].flatMap((shell) => {
      const times = [...shell.commands.values()];
      if (shell.pending !== undefined) times.push(shell.pending);
      return times.length ? [{ threadId: shell.threadId, since: Math.min(...times) }] : [];
    });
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
      readonly snapshotSucceeded: boolean;
    }>,
    pastes: Pick<WeakMap<PtyProcess, unknown>, "has">,
  ) => {
    const inspect = Effect.gen(function* () {
      if (!shells.size) return true;
      const stamp = observation();
      const { inspector, snapshotSucceeded } = yield* acquire;
      if (!snapshotSucceeded || Result.isFailure(inspector)) return false;
      for (const [process, shell] of shells) {
        if (pastes.has(process) || !Number.isInteger(process.pid)) return false;
        const result = yield* inspector.success(process.pid, shell.shell);
        if (!observe(stamp, process, result)) return false;
      }
      return true;
    });
    return {
      check: Effect.fn("terminal.checkUpdateStop")(function* (seal?: {
        gate: WorkAdmissionGate;
        raisedAt: string;
      }) {
        const before = revision;
        const inspected =
          !admitting &&
          (yield* scans.withPermit(inspect).pipe(
            Effect.timeout("5 seconds"),
            Effect.orElseSucceed(() => false),
          ));
        const busy = running();
        const uncertain = !inspected || admitting !== 0 || before !== revision;
        // This comparison and closing admission are synchronous. If input raced the
        // scan we retry on the next status, never sealing away a command's last input.
        if (seal && !uncertain && busy.length === 0) held = seal;
        return { busy, uncertain };
      }),
      release: (barrier: UpdateBarrier) => {
        if (held?.raisedAt === barrier.raisedAt) held = undefined;
      },
      whenEnded: Effect.fn("terminal.whenEnded")(function* (
        threads: ReadonlySet<string>,
        before: DateTime.Utc,
      ) {
        if (!threads.size) return yield* drained.await;
        const cutoff = DateTime.toEpochMillis(before);
        while (
          running().some((command) => threads.has(command.threadId) && command.since <= cutoff)
        ) {
          yield* changed.await;
        }
      }),
    };
  };
  return {
    admit,
    holding: () => held !== undefined,
    pin,
    start,
    end,
    input,
    output,
    observation,
    observe,
    stop,
  };
}
