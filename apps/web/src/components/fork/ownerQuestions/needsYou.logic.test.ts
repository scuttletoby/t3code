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
  pagePromptIndex,
  waitingRequestCount,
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

const empty = {
  prompts: { entries: [] },
  guards: 0,
  localSteps: 0,
  questions: 0,
  signIns: 0,
  updates: 0,
  pairings: 0,
};

describe("needsYouCountText", () => {
  it("leaves room for the loading or empty state only when no rows are shown", () => {
    expect(needsYouCountText(empty)).toBe("");
    expect(needsYouCountText({ ...empty, guards: 1 })).toBe("1 approval");
    expect(needsYouCountText({ ...empty, localSteps: 1 })).toBe("1 step");
  });

  it("keeps all page-only rows separate from the sidebar requests", () => {
    expect(needsYouCountText({ ...empty, questions: 1, signIns: 2, updates: 1, pairings: 3 })).toBe(
      "1 open question · 2 sign-ins · 1 update · 3 pairings",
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
  expect(waitingRequestCount(index, 1)).toBe(5);
  const prompts = pagePromptIndex(index);
  expect(needsYouCountText({ ...empty, prompts, guards: 1, localSteps: 2, updates: 1 })).toBe(
    "5 requests (2 approvals, 3 steps) · 1 update",
  );
  // A local Done can reach the step list before the next index refresh.
  expect(needsYouCountText({ ...empty, prompts, localSteps: 1 })).toBe(
    "3 requests (1 approval, 2 steps)",
  );
  expect(
    combinePrompts(server, [peer, { ...source, index: { entries: [] } }]).entries,
  ).toHaveLength(0);
  for (const reads of [[peer], [peer, { ...source, index: null }]]) {
    expect(combinePrompts(server, reads)).toEqual({ entries: [], unavailable: true });
  }
});
