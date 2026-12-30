import {
  TERMINAL_BRACKETED_PASTE_START,
  TERMINAL_BRACKETED_PASTE_END,
  TerminalProcessChangedError,
  type TerminalWriteInput,
} from "@t3tools/contracts";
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
  // Startup owns the first prompt. Each submitted line owns one more, in order.
  readonly submissions: number[];
  draft?: number;
  afterCR: boolean;
  paste: boolean;
  inputTail: string;
  source?: "bash" | "integration";
  outputTail: string;
}

// Bash runs this before displaying PS1, including when bracketed paste is disabled.
// Leave existing hooks, explicit unsets, startup files and the prompt itself alone.
function withPromptSignal(shell: string, env: NodeJS.ProcessEnv, unset: readonly string[]) {
  if (
    !/(?:^|[\\/])bash(?:\.exe)?$/i.test(shell) ||
    unset.includes("PROMPT_COMMAND") ||
    Object.keys(env).some((key) => key.toUpperCase() === "PROMPT_COMMAND")
  )
    return env;
  return { ...env, PROMPT_COMMAND: "builtin printf '\\033]133;A;t3\\007'" };
}

// Split bracketed writes (including abort and timeout cleanup) are already validated
// and serialized by Manager. Small pastes arrive unframed, sometimes beside Enter.
function recordInput(shell: Shell, data: string, bracketed: boolean, now: number) {
  if (bracketed) {
    shell.draft ??= now;
    shell.afterCR = false;
    return;
  }
  const text = shell.inputTail + data;
  shell.inputTail = "";
  for (let i = 0; i < text.length; i++) {
    const key = text[i];
    const crlf = shell.afterCR && key === "\n";
    shell.afterCR = key === "\r";
    if (crlf) continue;
    if (key === "\x1b") {
      const delimiter = shell.paste ? TERMINAL_BRACKETED_PASTE_END : TERMINAL_BRACKETED_PASTE_START;
      if (text.startsWith(delimiter, i)) {
        shell.draft ??= now;
        shell.paste = !shell.paste;
        i += delimiter.length - 1;
        continue;
      }
      if (text.length - i < delimiter.length && delimiter.startsWith(text.slice(i))) {
        shell.inputTail = text.slice(i);
        shell.draft ??= now;
        break;
      }
    }
    if (!shell.paste && (key === "\r" || key === "\n")) {
      shell.submissions.push(shell.draft ?? now);
      delete shell.draft;
    } else if (!shell.paste && (key === "\x03" || key === "\x04")) {
      // Interrupting a job returns to the same prompt we already expect.
      // At the editor Ctrl+C cancels the draft. Ctrl+D may edit it or exit.
      if (
        (key === "\x03" || shell.draft === undefined) &&
        shell.submissions.length === (shell.source ? 0 : 1)
      )
        shell.submissions.push(shell.draft ?? now);
      if (key === "\x03") delete shell.draft;
    } else {
      shell.draft ??= now;
    }
  }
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
      submissions: [clock.currentTimeMillisUnsafe()],
      afterCR: false,
      paste: false,
      inputTail: "",
      outputTail: "",
    });
  };
  const end = (process: PtyProcess) => {
    if (shells.delete(process)) wake();
  };
  const input = (process: PtyProcess, data: string, bracketed: boolean) => {
    const shell = shells.get(process);
    if (!shell || !data) return;
    revision++;
    shell.observed = observation();
    recordInput(shell, data, bracketed, clock.currentTimeMillisUnsafe());
  };
  // Only a complete prompt acknowledges a submission. Echo, mode changes and
  // even a new foreground process say nothing about which input was consumed.
  const output = (process: PtyProcess, data: string) => {
    const shell = shells.get(process);
    if (!shell?.submissions.length) return;
    const text = shell.outputTail + data;
    let count = 0;
    let end = 0;
    for (const match of text.matchAll(/\x1b\]133;A(?:;([^\x07\x1b]{0,240}))?(?:\x07|\x1b\\)/g)) {
      end = match.index + match[0].length;
      // Startup files may compose shell integration with our Bash default.
      const source = match[1] === "t3" ? "bash" : "integration";
      shell.source ??= source;
      if (source === shell.source && ++count === shell.submissions.length) break;
    }
    // Keep at most one marker's worth of bytes, never a consumed prompt.
    shell.outputTail =
      count === shell.submissions.length ? "" : text.slice(Math.max(end, text.length - 256));
    if (!count) return;
    revision++;
    shell.observed = observation();
    shell.submissions.splice(0, count);
    if (!shell.submissions.length) shell.afterCR = false;
    // A prompt starts a new command generation even on basic tables without
    // process start times. Retain every live PID as a veto until a fresh scan.
    const now = clock.currentTimeMillisUnsafe();
    for (const id of shell.commands.keys()) shell.commands.set(id, now);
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
      next.set(id, previous.get(id) ?? now);
    }
    shell.commands = next;
    wake();
    return true;
  };
  const running = () =>
    [...shells.values()].flatMap((shell) => {
      const times = [...shell.commands.values()];
      const pending = shell.submissions[0] ?? shell.draft;
      if (pending !== undefined) times.push(pending);
      if (!times.length) return [];
      const why = shell.commands.size
        ? "terminal command running"
        : !shell.source
          ? "shell readiness unknown, enable shell integration or close the terminal after work finishes"
          : "terminal input unconfirmed, finish or cancel it or close the terminal after work finishes";
      return [{ threadId: shell.threadId, since: Math.min(...times), why }];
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
        // The retry follows observable work only. An unsupported shell cannot
        // signal readiness. Return to preflight, which still refuses to stop it.
        while (
          [...shells.values()].some(
            (shell) =>
              threads.has(shell.threadId) &&
              ([...shell.commands.values()].some((since) => since <= cutoff) ||
                (shell.source && (shell.submissions[0] ?? Infinity) <= cutoff)),
          )
        ) {
          yield* changed.await;
        }
      }),
    };
  };
  return {
    admit,
    withPromptSignal,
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
