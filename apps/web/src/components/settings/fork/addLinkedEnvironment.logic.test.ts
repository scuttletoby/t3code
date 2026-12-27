// Fork: the map's one-step add of a machine known only through a link (addLinkedEnvironment.logic.ts).
import {
  buildFleetGraph,
  type FleetEnvironmentInput,
  fleetEnvironmentNodeId,
  isLinkEdge,
} from "@t3tools/client-runtime/environments-map";
import type { LinkedEnvironmentConnection } from "@t3tools/client-runtime/linked-thread";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { type PeerLinkSummary } from "@t3tools/contracts/peerLink";
import * as DateTime from "effect/DateTime";
import { describe, expect, it, vi } from "vite-plus/test";

import { addLinkedEnvironment, pairingVia } from "./addLinkedEnvironment.logic";

const now = DateTime.makeUnsafe("2026-11-19T12:00:00.000Z");
const vm = EnvironmentId.make("vm-1");
const link = (access: PeerLinkSummary["access"]): PeerLinkSummary => ({
  environmentId: vm,
  label: "vm-1",
  urls: ["https://vm.example.ts.net"],
  access,
  linkedAt: now,
  expiresAt: DateTime.makeUnsafe("2027-01-01T00:00:00.000Z"),
  lastReachedAt: null,
  lastError: null,
  status: "reachable",
});
const linker = (
  id: string,
  phase: FleetEnvironmentInput["phase"],
  access: PeerLinkSummary["access"],
): FleetEnvironmentInput => ({
  environmentId: EnvironmentId.make(id),
  label: id,
  machine: "server",
  phase,
  enabled: true,
  routes: [],
  activeRouteId: null,
  refusedRouteIds: [],
  offersLinks: true,
  canWriteAccess: true,
  hasLinkAddress: true,
  outgoing: { state: "loaded", links: [link(access)] },
});

describe("pairingVia", () => {
  it("names only connected environments whose link to the machine has full access", () => {
    const graph = buildFleetGraph({
      clientLabel: "This browser",
      environments: [
        linker("hub", "connected", "full-access"),
        linker("asks", "connected", "approval-required"),
        linker("offline", "offline", "full-access"),
      ],
      connectMachines: [],
      now,
    });
    const target = fleetEnvironmentNodeId(vm);
    const incoming = graph.edges.filter(isLinkEdge).filter((edge) => edge.to === target);
    expect(incoming).toHaveLength(3);
    expect(pairingVia(graph, incoming)).toEqual({ via: [EnvironmentId.make("hub")] });
    // None can: the target stays upstream's, with no `via`.
    expect(pairingVia(graph, incoming.slice(1))).toEqual({});
  });
});

describe("addLinkedEnvironment", () => {
  const target = { environmentId: vm, label: "vm-1", host: "https://vm.example.ts.net" };

  it("pairs in one step through the first link that can, with no pairing-code dialog", async () => {
    const pair = vi.fn(async (): Promise<LinkedEnvironmentConnection> => ({ type: "connected" }));
    const addWithCode = vi.fn();
    const via = [EnvironmentId.make("hub"), EnvironmentId.make("desk")];
    await expect(addLinkedEnvironment({ ...target, via }, pair, addWithCode)).resolves.toEqual({
      type: "connected",
    });
    expect(pair.mock.calls).toEqual([[EnvironmentId.make("hub")]]);
    expect(addWithCode).not.toHaveBeenCalled();
  });

  it("opens the pairing-code dialog, saying why, when no link connects", async () => {
    const manual = {
      type: "manual",
      label: "vm one",
      host: "https://vm-1.example.ts.net",
    } as const;
    const outcomes: LinkedEnvironmentConnection[] = [
      { type: "unreachable", label: "vm-1" },
      manual,
    ];
    const addWithCode = vi.fn();
    const via = [EnvironmentId.make("hub"), EnvironmentId.make("desk")];
    await addLinkedEnvironment({ ...target, via }, async () => outcomes.shift()!, addWithCode);
    // A link that reached the machine knows its address and name better than the map does.
    expect(addWithCode).toHaveBeenCalledWith(
      { environmentId: vm, label: "vm one", host: "https://vm-1.example.ts.net" },
      manual,
    );

    // No link may pair: upstream's dialog as that machine at its address, with no failure to say.
    const none = vi.fn();
    const pair = vi.fn();
    await addLinkedEnvironment(target, pair, none);
    expect(pair).not.toHaveBeenCalled();
    expect(none).toHaveBeenCalledWith(target, null);
  });
});
