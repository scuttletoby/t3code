import {
  EnvironmentId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  combinePrompts,
  isSignedOut,
  needsYou,
  needsYouMachines,
  pagePromptIndex,
  type NeedsYouMachine,
} from "./needsYou.logic";

const laptop = EnvironmentId.make("laptop");
const server = EnvironmentId.make("server");

const provider = (overrides: Partial<ServerProvider> = {}): ServerProvider => ({
  instanceId: ProviderInstanceId.make("codex"),
  driver: ProviderDriverKind.make("codex"),
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "error",
  auth: { status: "unauthenticated" },
  checkedAt: "2026-11-29T00:00:00.000Z",
  models: [],
  slashCommands: [],
  skills: [],
  ...overrides,
});

const machine = (
  environmentId: EnvironmentId,
  label: string,
  connected = true,
): NeedsYouMachine => ({ environmentId, label, connected });

describe("isSignedOut", () => {
  it("is a signed-out provider that is enabled and installed", () => {
    expect(isSignedOut(provider())).toBe(true);
  });

  it("leaves out a provider the owner turned off, one not installed, and a signed-in one", () => {
    expect(isSignedOut(provider({ enabled: false }))).toBe(false);
    expect(isSignedOut(provider({ status: "disabled" }))).toBe(false);
    expect(isSignedOut(provider({ installed: false }))).toBe(false);
    expect(isSignedOut(provider({ auth: { status: "authenticated" }, status: "ready" }))).toBe(
      false,
    );
    expect(isSignedOut(provider({ auth: { status: "unknown" }, status: "warning" }))).toBe(false);
  });
});

describe("needsYou", () => {
  it("lists each connected machine's signed-out providers, by machine then provider", () => {
    const providers = new Map([
      [
        server,
        [
          provider({
            instanceId: ProviderInstanceId.make("claude"),
            driver: ProviderDriverKind.make("claudeAgent"),
          }),
          provider({ auth: { status: "authenticated" }, status: "ready" }),
        ],
      ],
      [
        laptop,
        [
          provider({
            displayName: "Work Codex",
            setup: { canAuthenticate: true, canInstall: false },
          }),
        ],
      ],
    ]);
    const view = needsYou([machine(server, "Server"), machine(laptop, "Laptop")], (id) =>
      providers.get(id),
    );
    expect(view).toEqual({
      signedOut: [
        {
          environmentId: laptop,
          machineLabel: "Laptop",
          instanceId: ProviderInstanceId.make("codex"),
          providerName: "Work Codex",
        },
        {
          environmentId: server,
          machineLabel: "Server",
          instanceId: ProviderInstanceId.make("claude"),
          providerName: "Claude Agent",
        },
      ],
      unread: [],
    });
  });

  it("names a machine that is not connected as not read and lists none of its stale statuses", () => {
    const view = needsYou([machine(server, "Server", false), machine(laptop, "Laptop")], (id) =>
      id === server ? [provider()] : [],
    );
    expect(view).toEqual({ signedOut: [], unread: ["Server"] });
  });

  it("distinguishes missing statuses from a machine with no providers", () => {
    expect(needsYou([machine(laptop, "Laptop")], () => undefined)).toEqual({
      signedOut: [],
      unread: ["Laptop"],
    });
    expect(needsYou([machine(laptop, "Laptop")], () => []).unread).toEqual([]);
  });
});

describe("needsYouMachines", () => {
  const environment = (environmentId: EnvironmentId, label: string, phase: string) => ({
    environmentId,
    label,
    connection: { phase },
  });

  it("keeps only the enabled, supported machines, so one turned off is never named as not read", () => {
    const off = EnvironmentId.make("off");
    const machines = needsYouMachines(
      [
        environment(laptop, "Laptop", "connected"),
        environment(server, "Server", "connecting"),
        environment(off, "Old box", "available"),
      ],
      [laptop, server],
    );
    expect(machines).toEqual([machine(laptop, "Laptop"), machine(server, "Server", false)]);
    expect(needsYou(machines, () => []).unread).toEqual(["Server"]);
  });
});

it("counts each request once across machines and trusts an answer on the source machine", () => {
  const entry = {
    taskId: null,
    task: "Sign in",
    childThreadId: ThreadId.make("helper"),
    kind: "step" as const,
    promptId: "sign-in",
    machine: null,
    status: "open" as const,
    label: "Enter the code",
    reason: null,
  };
  const source = { id: laptop, label: "Laptop", index: { entries: [{ entry, reading: null }] } };
  const peer = {
    id: server,
    label: "Server",
    index: {
      entries: [
        { entry: { ...entry, machine: { environmentId: laptop, label: "Laptop" } }, reading: null },
      ],
    },
  };
  const linked = combinePrompts(server, [source, peer]);
  expect(linked.entries.map(({ entry }) => entry.machine)).toEqual([
    { environmentId: laptop, label: "Laptop" },
  ]);
  const local = {
    ...peer,
    index: {
      entries: [
        ...peer.index.entries,
        { entry, reading: null },
        { entry: { ...entry, promptId: "another" }, reading: null },
        { entry: { ...entry, kind: "approval" as const, promptId: "approve" }, reading: null },
      ],
    },
  };
  const index = combinePrompts(server, [local, source]);
  expect(index.entries).toHaveLength(4);
  // This machine's own steps come from its step list, which a Done reaches first.
  expect(pagePromptIndex(index).entries.map(({ entry }) => entry.promptId)).toEqual([
    "approve",
    "sign-in",
  ]);
  expect(
    combinePrompts(server, [peer, { ...source, index: { entries: [] } }]).entries,
  ).toHaveLength(0);
  for (const reads of [[peer], [peer, { ...source, index: null }]]) {
    expect(combinePrompts(server, reads)).toEqual({ entries: [], unavailable: true });
  }
});
