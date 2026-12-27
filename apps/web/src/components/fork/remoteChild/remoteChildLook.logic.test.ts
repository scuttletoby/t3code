// Fork (remote child look, fork issue 1599): a lineage row for a task on a linked machine keeps
// its provider icon and marks the machine offline. Each test names the question it answers.
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { describe, expect, it } from "vite-plus/test";

import { machineUnreachable, remoteChildDriver } from "./remoteChildLook.logic";

const claude = ProviderDriverKind.make("claudeAgent");
const codex = ProviderDriverKind.make("codex");
const instance = (id: string) => ProviderInstanceId.make(id);
const isDriver = (kind: string) => kind === "claudeAgent" || kind === "codex";

describe("remoteChildDriver", () => {
  it("the machine there's own provider wins while this client has its list", () => {
    expect(
      remoteChildDriver({
        remoteProvider: { instanceId: instance("work"), driver: codex },
        providerInstanceId: instance("work"),
        isDriver,
      }),
    ).toBe(codex);
  });

  it("an unreachable machine (no list there): the task record's instance id when it names a driver, else none", () => {
    // A link that expired takes the list away too; the default instance keeps its icon.
    expect(
      remoteChildDriver({
        remoteProvider: undefined,
        providerInstanceId: instance("claudeAgent"),
        isDriver,
      }),
    ).toBe(claude);
    // A named instance's driver is not known here: the plain robot, never a guess.
    expect(
      remoteChildDriver({
        remoteProvider: undefined,
        providerInstanceId: instance("work"),
        isDriver,
      }),
    ).toBeUndefined();
  });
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
