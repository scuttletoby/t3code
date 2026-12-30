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
  needsYouCountText,
  needsYouMachines,
  type NeedsYouMachine,
  waitingEmptyTitle,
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
          step: "Open provider settings to sign in.",
        },
        {
          environmentId: server,
          machineLabel: "Server",
          instanceId: ProviderInstanceId.make("claude"),
          providerName: "Claude Agent",
          step: "Sign in from a terminal on that machine, then refresh provider status in settings.",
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

describe("needsYouCountText", () => {
  it("keeps the owner-question line when nothing waits on a machine", () => {
    expect(needsYouCountText(1, 0, 0)).toBe("1 open question across your projects.");
    expect(needsYouCountText(0, 0, 0)).toBe("No open questions across your projects.");
  });

  it("adds the sign-ins that wait on the owner's machines", () => {
    expect(needsYouCountText(0, 1, 0)).toBe(
      "No open questions across your projects, and 1 sign-in on your machines.",
    );
    expect(needsYouCountText(2, 3, 0)).toBe(
      "2 open questions across your projects, and 3 sign-ins on your machines.",
    );
  });

  it("gives only what waits on the machines when this server cannot read issues", () => {
    expect(needsYouCountText(0, 0, 0, false)).toBe("No sign-in waits on your machines.");
    expect(needsYouCountText(0, 1, 0, false)).toBe("1 sign-in waits on your machines.");
    expect(needsYouCountText(0, 2, 0, false)).toBe("2 sign-ins wait on your machines.");
    expect(needsYouCountText(0, 0, 1, false)).toBe("1 step waits on your machines.");
    expect(needsYouCountText(0, 1, 1, false)).toBe("1 sign-in and 1 step wait on your machines.");
  });

  it("adds the steps a person must take at a machine", () => {
    expect(needsYouCountText(0, 0, 1)).toBe(
      "No open questions across your projects, and 1 step on your machines.",
    );
  });

  it("counts sign-ins and machine steps in one line, so neither drops the other", () => {
    expect(needsYouCountText(1, 1, 1)).toBe(
      "1 open question across your projects, and 1 sign-in and 1 step on your machines.",
    );
    expect(needsYouCountText(2, 3, 4)).toBe(
      "2 open questions across your projects, and 3 sign-ins and 4 steps on your machines.",
    );
  });
});

describe("waitingEmptyTitle", () => {
  const steps = (nothingWaits: boolean, rows = 0) => ({
    rows: Array.from({ length: rows }, (_, i) => ({
      id: String(i),
      threadId: ThreadId.make(`thread:${i}`),
      title: "Needs you at Desk",
      step: "Do it",
      detail: "",
    })),
    problem: null,
    nothingWaits,
  });

  it("says nothing waits only when no sign-in waits and the steps were read as none", () => {
    expect(waitingEmptyTitle(0, steps(true))).toBe("Nothing is waiting on you");
  });

  it("stays neutral while a sign-in or a step waits", () => {
    expect(waitingEmptyTitle(1, steps(true))).toBe("No question is waiting");
    expect(waitingEmptyTitle(0, steps(false, 1))).toBe("No question is waiting");
  });

  it("stays neutral while the steps load or cannot be read", () => {
    expect(waitingEmptyTitle(0, { ...steps(false), problem: "cannot be read" })).toBe(
      "No question is waiting",
    );
    expect(waitingEmptyTitle(0, steps(false))).toBe("No question is waiting");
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
  expect(combinePrompts(server, [source, peer]).entries).toHaveLength(1);
  expect(
    combinePrompts(server, [peer, { ...source, index: { entries: [] } }]).entries,
  ).toHaveLength(0);
  for (const reads of [[peer], [peer, { ...source, index: null }]]) {
    expect(combinePrompts(server, reads)).toEqual({ entries: [], unavailable: true });
  }
});
