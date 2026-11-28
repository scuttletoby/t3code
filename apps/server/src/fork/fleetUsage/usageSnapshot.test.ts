/**
 * Fork (fleet usage, fork issue 1146): this machine's own accounts as it reports them over a link.
 * The same account hashes the same on every machine; no e-mail or fingerprint leaves the machine;
 * a source that cannot be read gives nothing, and a server with no source reports no usage.
 */
import type { ServerProvider, ServerProviderUsageLimits } from "@t3tools/contracts";
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { ProviderRegistry } from "../../provider/ProviderRegistry.ts";
import { mergeFleet } from "./fleetMerge.ts";
import {
  accountKey,
  type FleetUsageSource,
  type FleetUsageSourceAccount,
  providerSource,
  readSnapshot,
} from "./usageSnapshot.ts";

const limits = (over: Partial<ServerProviderUsageLimits> = {}): ServerProviderUsageLimits => ({
  checkedAt: "2026-11-27T11:59:00.000Z",
  windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 25 }],
  ...over,
});

const account = (over: Partial<FleetUsageSourceAccount> = {}): FleetUsageSourceAccount => ({
  driver: "claudeAgent",
  identity: "claudeAgent:someone@example.test",
  base: "claudeAgent:someone@example.test",
  local: "claude-main",
  name: "Claude",
  plan: "Max",
  limits: limits(),
  ...over,
});

const source = (
  accounts: ReadonlyArray<FleetUsageSourceAccount>,
  over: Partial<FleetUsageSource> = {},
): FleetUsageSource => ({
  id: "fake",
  present: Effect.succeed(true),
  read: Effect.succeed(accounts),
  ...over,
});

describe("usage snapshot", () => {
  it.effect("hashes the same account the same on two machines, and leaks no id", () =>
    Effect.gen(function* () {
      const fingerprint = limits({ credentialFingerprint: "fp-secret-value" });
      const machineA = yield* readSnapshot([source([account({ limits: fingerprint })])]);
      const machineB = yield* readSnapshot([
        source([account({ local: "claude-other-instance", name: "Claude (laptop)" })]),
      ]);
      expect(machineA?.accounts[0]?.key).toBe(machineB?.accounts[0]?.key);
      expect(machineA?.accounts[0]?.shared).toBe(true);
      const text = JSON.stringify(machineA);
      expect(text).not.toContain("someone@example.test");
      expect(text).not.toContain("fp-secret-value");
      expect(text).not.toContain("claude-main");
    }),
  );

  it.effect("marks an account without a stable id as this machine's only", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([source([account({ identity: null })])]);
      expect(shot?.accounts[0]?.shared).toBe(false);
      expect(shot?.accounts[0]?.key).toBe(accountKey({ identity: null, local: "claude-main" }));
      expect(shot?.accounts[0]?.key).not.toBe(accountKey(account()));
    }),
  );

  it.effect("gives the provider's reason and no windows when it reports no limits", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([
        source([
          account({
            limits: limits({ windows: [], unavailable: { reason: "probeFailed" } }),
          }),
        ]),
      ]);
      expect(shot?.accounts[0]).toMatchObject({
        windows: [],
        unavailable: "The provider's limits could not be read.",
      });
    }),
  );

  it.effect("keeps the other sources when one fails, and one account found twice once", () =>
    Effect.gen(function* () {
      const older = account({ limits: limits({ checkedAt: "2026-11-27T11:00:00.000Z" }) });
      const shot = yield* readSnapshot([
        source([], { read: Effect.die("broken") }),
        source([older]),
        source([account()]),
      ]);
      expect(shot?.accounts).toHaveLength(1);
      expect(shot?.accounts[0]?.checkedAt).toBe("2026-11-27T11:59:00.000Z");
    }),
  );

  // One Codex login whose workspace only one machine has read yet (Codex reports it only from a
  // successful limits read): is it one account, as upstream's Limits key it, or two?
  it.effect("counts one login once when only one machine reports its workspace", () =>
    Effect.gen(function* () {
      const codex = (over: Partial<FleetUsageSourceAccount>) =>
        account({ driver: "codex", base: "codex:dev@example.test", name: "Codex", ...over });
      const machineA = yield* readSnapshot([
        source([codex({ identity: "codex:dev@example.test:ws-1", local: "codex-a" })]),
      ]);
      const machineB = yield* readSnapshot([
        source([
          codex({
            identity: "codex:dev@example.test",
            local: "codex-b",
            limits: limits({ windows: [], unavailable: { reason: "probeFailed" } }),
          }),
        ]),
      ]);
      const NOW = Date.parse("2026-11-27T12:00:00Z");
      const round = (id: string, shot: typeof machineA) => ({
        environmentId: id as never,
        label: id,
        here: id === "a",
        now: { _tag: "answered" as const, snapshot: shot },
        last: { snapshot: shot!, receivedAt: NOW },
      });
      const answer = mergeFleet({
        answeredAt: NOW,
        linked: true,
        machines: [round("a", machineA), round("b", machineB)],
      });
      expect(answer.accounts).toHaveLength(1);
      expect(answer.accounts[0]?.machines.map((machine) => machine.label)).toEqual(["a", "b"]);
      expect(answer.accounts[0]?.state).toBe("known");
      expect(JSON.stringify([machineA, machineB])).not.toContain("dev@example.test");
    }),
  );

  // On one machine: a provider and a hub report the same login, one without the workspace.
  it.effect("keeps one login once on a machine when one source has no workspace", () =>
    Effect.gen(function* () {
      const withWorkspace = account({ identity: "claudeAgent:someone@example.test:org-1" });
      const shot = yield* readSnapshot([source([withWorkspace]), source([account()])]);
      expect(shot?.accounts).toHaveLength(1);
      expect(shot?.accounts[0]?.key).toBe(accountKey(withWorkspace));
    }),
  );

  // Two workspaces of one login are known: which one a report without a workspace belongs to is
  // not known, so (as upstream's Limits) it is shown for this machine only.
  it.effect("does not guess the workspace when the login has two", () =>
    Effect.gen(function* () {
      const shot = yield* readSnapshot([
        source([
          account({ identity: "claudeAgent:someone@example.test:org-1", local: "one" }),
          account({ identity: "claudeAgent:someone@example.test:org-2", local: "two" }),
          account({ local: "three" }),
        ]),
      ]);
      expect(shot?.accounts).toHaveLength(3);
      expect(shot?.accounts.filter((reading) => !reading.shared)).toHaveLength(1);
    }),
  );

  it.effect("reports no usage on a server with none of the sources", () =>
    Effect.gen(function* () {
      expect(yield* readSnapshot()).toBeNull();
      expect(yield* readSnapshot([source([], { present: Effect.succeed(false) })])).toBeNull();
    }),
  );

  it.effect("names a provider as it shows it, with its plan", () =>
    Effect.gen(function* () {
      const provider = {
        instanceId: "codex-work",
        driver: "codex",
        displayName: "Codex (work)",
        enabled: true,
        installed: true,
        status: "ready",
        availability: "available",
        auth: { status: "authenticated", email: "dev@example.test", label: "Plus" },
        usageLimits: limits(),
      } as unknown as ServerProvider;
      const accounts = yield* providerSource.read.pipe(
        Effect.provideService(ProviderRegistry, {
          getProviders: Effect.succeed([provider]),
        } as never),
      );
      expect(accounts).toHaveLength(1);
      expect(accounts[0]).toMatchObject({
        driver: "codex",
        name: "Codex (work)",
        plan: "Plus",
        identity: "codex:dev@example.test",
        base: "codex:dev@example.test",
      });
    }),
  );
});
