// Fork (machines): each machine's capacity line in the fleet activity view. Each test names the
// question it answers.
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import type { EnvironmentId, ForkWorkPanelAnswer } from "@t3tools/contracts";
import * as Cause from "effect/Cause";
import * as Option from "effect/Option";
import { AsyncResult } from "effect/reactivity";
import { describe, expect, it } from "vite-plus/test";

import {
  capacityLine,
  type FleetMachine,
  fleetMachineStatus,
  machineAnswerOf,
  machineCapacity,
  REASON_FAILED,
  REASON_OLD_VERSION,
  REASON_UNREACHABLE,
} from "./capacity.logic";

const GB = 1024;
const answer = (
  agents: { used: number; total: number | null },
  memory: { used: number; total: number | null } = { used: 6 * GB, total: 16 * GB },
) =>
  ({
    answeredAt: 0,
    repoQueues: [],
    pullRequests: [],
    capacity: {
      agents: { state: "answered", ...agents, source: "gate" },
      memoryMb: { state: "answered", ...memory, source: "host" },
      memoryFloorMb: 2 * GB,
      factsAt: 0,
    },
  }) satisfies ForkWorkPanelAnswer;
const machine = (id: string, status: FleetMachine["status"]): FleetMachine => ({
  environmentId: id as EnvironmentId,
  label: id,
  status,
});

describe("machineCapacity", () => {
  it.each([
    ["an unreachable machine", { kind: "unreachable" } as const, REASON_UNREACHABLE],
    ["a machine that did not answer", { kind: "failed" } as const, REASON_FAILED],
    [
      "an old machine (no capacity in its answer)",
      { kind: "answered", answer: { answeredAt: 0, repoQueues: [], pullRequests: [] } } as const,
      REASON_OLD_VERSION,
    ],
  ])("%s is unknown with why, with no count", (_name, status, reason) => {
    const view = machineCapacity(machine("m", status), 0);
    for (const part of [view.agents, view.memoryMb]) {
      expect(part).toMatchObject({ state: "unknown", reason });
      expect(part.used).toBeUndefined();
    }
    expect(capacityLine(view)).toEqual({ text: "capacity unknown", unknownReason: reason });
  });
});

describe("fleetMachineStatus", () => {
  const answered = { kind: "answered", answer: answer({ used: 1, total: 4 }) } as const;
  const status = (phase: EnvironmentConnectionPhase, enabled = true) =>
    fleetMachineStatus({ entry: { enabled }, connection: { phase } }, () => answered);

  it("a machine switched off here is offline (it never connects); one switched on and on its first connect is waiting", () => {
    // Switched off, the supervisor parks it in "available" for good; switched on, the same phase
    // is only the moment before it starts connecting.
    expect(status("available", false)).toEqual({ kind: "unreachable" });
    expect(status("connected", false)).toEqual({ kind: "unreachable" });
    for (const phase of ["connecting", "available"] as const) {
      expect(status(phase)).toEqual({ kind: "pending" });
    }
    for (const phase of ["offline", "reconnecting", "error", "unsupported"] as const) {
      expect(status(phase)).toEqual({ kind: "unreachable" });
    }
    expect(status("connected")).toBe(answered);
  });
});

describe("capacityLine", () => {
  const line = (status: FleetMachine["status"]) =>
    capacityLine(machineCapacity(machine("m", status), 0)).text;

  it("is one short line: agent slots in use of those allowed, then memory free", () => {
    expect(line({ kind: "answered", answer: answer({ used: 3, total: 6 }) })).toBe(
      "3/6 slots · 10 GB free",
    );
    expect(
      line({
        kind: "answered",
        answer: answer({ used: 1, total: null }, { used: 7 * GB, total: 8 * GB }),
      }),
    ).toBe("1 agent · 1.0 GB free");
  });

  it("a part the machine does not report says unknown, with why for its tooltip", () => {
    const shown = capacityLine(
      machineCapacity(
        machine("m", {
          kind: "answered",
          answer: answer({ used: 2, total: 4 }, { used: 0, total: null }),
        }),
        0,
      ),
    );
    expect(shown.text).toBe("2/4 slots · memory unknown");
    expect(shown.unknownReason).not.toBeNull();
  });
});

describe("a machine's read as of now", () => {
  const current = answer({ used: 2, total: 8 });

  it("a failed refresh is failed, not the older answer AsyncResult keeps", () => {
    const failed = AsyncResult.failure<ForkWorkPanelAnswer, Error>(Cause.fail(new Error("down")), {
      previousSuccess: Option.some(AsyncResult.success(current)),
    });
    // AsyncResult.getOrElse hands back the old answer, which read as current before this fix.
    expect(AsyncResult.getOrElse(failed, () => null)).toBe(current);
    const status = machineAnswerOf(failed);
    expect(status).toEqual({ kind: "failed" });
    const received = machineAnswerOf(AsyncResult.success(current, { timestamp: 42 }));
    expect(received).toEqual({ kind: "answered", answer: current, receivedAt: 42 });
    expect(machineCapacity(machine("m", status), 0).agents).toMatchObject({
      state: "unknown",
      reason: REASON_FAILED,
    });
  });

  it("an answer older than three refreshes (a hung read) is unknown with its age", () => {
    const at = Date.parse("2026-11-27T12:00:00Z");
    const old = { ...current, capacity: { ...current.capacity, factsAt: at } };
    const status = { kind: "answered", answer: old } as const;
    expect(machineCapacity(machine("m", status), at + 3 * 60_000).agents.state).toBe("answered");
    const view = machineCapacity(machine("m", status), at + 4 * 60_000);
    expect(view.agents).toMatchObject({ state: "unknown" });
    expect(view.agents.reason).toContain("4 min old");
    expect(view.agents.used).toBeUndefined();
    expect(capacityLine(view).text).toBe("capacity unknown");
  });
});
