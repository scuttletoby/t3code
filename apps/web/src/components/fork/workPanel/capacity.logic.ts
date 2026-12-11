/**
 * Fork (machines, fork issues 1136 and 1572): each machine's capacity as one short line (agent
 * slots in use of those allowed, memory free). A machine with no current answer is unknown with
 * why, never a guessed 0 or 100.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this view is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ForkCapacityPart, ForkWorkPanelAnswer } from "@t3tools/contracts";
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import { AsyncResult } from "effect/reactivity";

import { machineUnreachable } from "../remoteChild/remoteChildLook.logic";

/** What one machine of the fleet gave for its `fork.workPanel` read. */
export type MachineAnswer =
  | { readonly kind: "unreachable" }
  | { readonly kind: "pending" }
  | { readonly kind: "failed" }
  | {
      readonly kind: "answered";
      readonly answer: ForkWorkPanelAnswer;
      /** When the client received it (its own clock), which ages it whatever the server's skew. */
      readonly receivedAt?: number;
    };

/**
 * A machine's read as of now. A failed refresh is `failed` even when an older answer is kept
 * (`AsyncResult.getOrElse` would hand back that old success as if it were current).
 */
export function machineAnswerOf(
  result: AsyncResult.AsyncResult<ForkWorkPanelAnswer, unknown>,
): MachineAnswer {
  if (result._tag === "Failure") return { kind: "failed" };
  if (result._tag === "Success") {
    return { kind: "answered", answer: result.value, receivedAt: result.timestamp };
  }
  return { kind: "pending" };
}

/**
 * A machine's status from its connection phase: its read while connected, offline only once it is
 * known unreachable (as the lineage row marks it), else waiting (first connect, page load).
 */
export function fleetMachineStatus(
  phase: EnvironmentConnectionPhase | undefined,
  read: () => MachineAnswer,
): MachineAnswer {
  if (phase === "connected") return read();
  return machineUnreachable(phase) ? { kind: "unreachable" } : { kind: "pending" };
}

export interface FleetMachine {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly status: MachineAnswer;
}

export interface MachineCapacity {
  readonly agents: ForkCapacityPart;
  readonly memoryMb: ForkCapacityPart;
}

export const REASON_UNREACHABLE = "Not connected to this machine.";
const REASON_PENDING = "Waiting for this machine's answer.";
export const REASON_FAILED =
  "This machine did not answer (it may be offline or run a version without capacity).";
export const REASON_OLD_VERSION = "This machine's version does not report capacity.";
const SOURCE_NONE = "No answer from this machine.";

/** An answer received longer ago than three refreshes (a minute each) is not current. */
const ANSWER_STALE_MS = 3 * 60_000;

/** "12 min", "2 h 5 min", "less than a minute". */
export function formatAge(ms: number): string {
  const minutes = Math.floor(Math.max(0, ms) / 60_000);
  if (minutes < 1) return "less than a minute";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
}

const unknown = (reason: string): ForkCapacityPart => ({
  state: "unknown",
  reason,
  source: SOURCE_NONE,
});

export function machineCapacity(machine: FleetMachine, now: number): MachineCapacity {
  const { status } = machine;
  const at =
    status.kind === "answered"
      ? (status.receivedAt ?? status.answer.capacity?.factsAt ?? status.answer.answeredAt)
      : now;
  const reason =
    status.kind === "unreachable"
      ? REASON_UNREACHABLE
      : status.kind === "pending"
        ? REASON_PENDING
        : status.kind === "failed"
          ? REASON_FAILED
          : status.answer.capacity === undefined
            ? REASON_OLD_VERSION
            : now - at > ANSWER_STALE_MS
              ? `This machine's last answer is ${formatAge(now - at)} old; it has not answered since.`
              : null;
  if (reason !== null || status.kind !== "answered" || status.answer.capacity === undefined) {
    const part = unknown(reason ?? REASON_OLD_VERSION);
    return { agents: part, memoryMb: part };
  }
  return { agents: status.answer.capacity.agents, memoryMb: status.answer.capacity.memoryMb };
}

const answered = (part: ForkCapacityPart) =>
  part.state === "answered" && part.used !== undefined && part.total !== undefined;

function formatGb(mb: number): string {
  return `${(mb / 1024).toFixed(mb >= 10 * 1024 ? 0 : 1)} GB`;
}

/**
 * A machine's one line, "3/6 slots · 12 GB free", and why a part is unknown (for its tooltip).
 * Agents above a lowered limit read against the gate's own limit, as the server sends them.
 */
export function capacityLine(capacity: MachineCapacity): {
  readonly text: string;
  readonly unknownReason: string | null;
} {
  const { agents, memoryMb } = capacity;
  const slots = answered(agents)
    ? agents.total === null
      ? `${agents.used} agent${agents.used === 1 ? "" : "s"}`
      : `${agents.used}/${agents.total} slots`
    : null;
  const memory =
    answered(memoryMb) && memoryMb.total !== null
      ? `${formatGb(memoryMb.total! - memoryMb.used!)} free`
      : null;
  const unknownReason =
    slots === null
      ? (agents.reason ?? null)
      : memory === null
        ? (memoryMb.reason ?? "This machine does not report its memory.")
        : null;
  if (slots === null && memory === null) return { text: "capacity unknown", unknownReason };
  return {
    text: `${slots ?? "slots unknown"} · ${memory ?? "memory unknown"}`,
    unknownReason,
  };
}
