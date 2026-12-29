// Fork (remote child look, fork issue 1599): a lineage row for a task on a linked machine keeps
// its provider icon and marks the machine offline. Each test names the question it answers.
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import { remoteTaskAppearance } from "@t3tools/client-runtime/fork/remote-task";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { describe, expect, it } from "vite-plus/test";

import { machineUnreachable } from "./remoteChildLook.logic";

it("prefers the live account, then the parent's linked lookup, then the launch snapshot", () => {
  const id = ProviderInstanceId.make("work");
  const account = { instanceId: id, driver: ProviderDriverKind.make("codex"), displayName: "C1" };
  const remote = {
    environmentId: EnvironmentId.make("linked"),
    threadId: ThreadId.make("child"),
    label: "Rig",
  };
  const saved = { ...remote, provider: account };
  const renamed = { ...account, displayName: "C2" };
  const live = { ...account, displayName: "C3" };
  expect(remoteTaskAppearance(saved, id, live, [renamed])?.displayName).toBe("C3");
  expect(remoteTaskAppearance(saved, id, undefined, [renamed])?.displayName).toBe("C2");
  expect(remoteTaskAppearance(remote, id, undefined, [renamed])?.displayName).toBe("C2");
  expect(remoteTaskAppearance(saved, id, undefined, [])?.displayName).toBe("C1");
  expect(remoteTaskAppearance(remote, id, undefined, [])).toBeUndefined();
  expect(
    remoteTaskAppearance(remote, ProviderInstanceId.make("claudeAgent"), undefined, [])?.driver,
  ).toBe("claudeAgent");
});

describe("machineUnreachable", () => {
  const machine = (phase: EnvironmentConnectionPhase, enabled = true) => ({
    entry: { enabled },
    connection: { phase },
  });

  it("marks a machine whose connection is down or failing, or that is switched off here, and clears when it comes back", () => {
    for (const phase of ["offline", "reconnecting", "error", "unsupported"] as const) {
      expect(machineUnreachable(machine(phase))).toBe(true);
    }
    // Switched off on this device: it stays "available" and never connects.
    expect(machineUnreachable(machine("available", false))).toBe(true);
    expect(machineUnreachable(machine("connected"))).toBe(false);
  });

  it("does not mark a machine switched on and still on its first connect, or unknown here", () => {
    expect(machineUnreachable(machine("connecting"))).toBe(false);
    expect(machineUnreachable(machine("available"))).toBe(false);
    expect(machineUnreachable(null)).toBe(false);
    expect(machineUnreachable(undefined)).toBe(false);
  });
});
