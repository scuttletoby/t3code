// Fork (remote child look, fork issue 1599): a lineage row for a task on a linked machine keeps
// its provider icon and marks the machine offline. Each test names the question it answers.
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts";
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
        parentProviders: [{ instanceId: instance("work"), driver: claude }],
        isDriver,
      }),
    ).toBe(codex);
  });

  it("an unreachable machine (no list there): the task record's instance on the parent's machine, else the instance's own driver name", () => {
    expect(
      remoteChildDriver({
        remoteProvider: undefined,
        providerInstanceId: instance("work"),
        parentProviders: [{ instanceId: instance("work"), driver: codex }],
        isDriver,
      }),
    ).toBe(codex);
    // A link that expired takes the parent's list away too; the default instance keeps its icon.
    expect(
      remoteChildDriver({
        remoteProvider: undefined,
        providerInstanceId: instance("claudeAgent"),
        parentProviders: undefined,
        isDriver,
      }),
    ).toBe(claude);
    expect(
      remoteChildDriver({
        remoteProvider: undefined,
        providerInstanceId: instance("custom-one"),
        parentProviders: [],
        isDriver,
      }),
    ).toBeUndefined();
  });
});

describe("machineUnreachable", () => {
  it("marks a machine whose connection is down or failing, and clears when it comes back", () => {
    for (const phase of ["offline", "reconnecting", "error", "unsupported"] as const) {
      expect(machineUnreachable(phase)).toBe(true);
    }
    expect(machineUnreachable("connected")).toBe(false);
  });

  it("does not mark a machine still on its first connect, not asked yet, or unknown here", () => {
    expect(machineUnreachable("connecting")).toBe(false);
    expect(machineUnreachable("available")).toBe(false);
    expect(machineUnreachable(undefined)).toBe(false);
  });
});
