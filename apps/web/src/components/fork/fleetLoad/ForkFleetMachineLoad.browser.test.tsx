// Fork (fleet machine load, fork issue 1531): the upstream card hands over to the fleet card.
import { EnvironmentId, type HostResourcesSnapshot } from "@t3tools/contracts";
import { describe, expect, it, vi } from "vite-plus/test";

import { render } from "../../../../test/render";
import { ThreadDetailsMachineLoad } from "../../chat/ThreadDetailsMachineLoad";
import type { FleetMachineLoad } from "./fleetLoad.logic";

const environmentId = EnvironmentId.make("studio");
const GiB = 1024 ** 3;
const snapshot = (cpuUtilization: number, cpuCount: number, totalGiB: number, freeGiB: number) =>
  ({
    sampledAt: 1,
    cpuUtilization,
    cpuCount,
    totalMemoryBytes: totalGiB * GiB,
    availableMemoryBytes: freeGiB * GiB,
  }) as HostResourcesSnapshot;
const state = vi.hoisted(() => ({
  fleet: [] as ReadonlyArray<unknown>,
  presentationsAtom: Symbol("presentationsAtom"),
  resourcesAtom: Symbol("resourcesAtom"),
  fleetAtom: Symbol("fleetAtom"),
}));
vi.mock("./fleetLoadAtom", () => ({ forkFleetHostLoadAtom: state.fleetAtom }));
vi.mock("../../../state/presentation", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../state/presentation")>();
  return {
    ...actual,
    environmentPresentations: {
      ...actual.environmentPresentations,
      presentationsAtom: state.presentationsAtom,
    },
  };
});
vi.mock("../../../state/server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../state/server")>();
  return {
    ...actual,
    serverEnvironment: {
      ...actual.serverEnvironment,
      liveHostResources: () => state.resourcesAtom,
    },
  };
});
vi.mock("../../../state/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../state/entities")>()),
  useServerConfigs: () => new Map(),
}));
vi.mock("@effect/atom-react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@effect/atom-react")>();
  return {
    ...actual,
    useAtomValue: (atom: unknown, select?: (value: unknown) => unknown) => {
      if (atom === state.fleetAtom) return state.fleet;
      if (atom === state.resourcesAtom) {
        return { _tag: "Success", value: snapshot(0.42, 8, 16, 8), waiting: false };
      }
      if (atom === state.presentationsAtom) {
        const presentations = new Map([[environmentId, { connection: { phase: "connected" } }]]);
        return select ? select(presentations) : presentations;
      }
      return (actual.useAtomValue as (...args: ReadonlyArray<unknown>) => unknown)(atom, select);
    },
  };
});

const load = (id: string, colorIndex: number, value: HostResourcesSnapshot): FleetMachineLoad => ({
  environmentId: EnvironmentId.make(id),
  label: id,
  colorIndex,
  snapshot: value,
});

describe("ForkFleetMachineLoad", () => {
  it("shows one bar per metric for the whole fleet, a part and a legend entry per machine", async () => {
    state.fleet = [
      load("studio", 0, snapshot(0.5, 8, 16, 8)),
      load("laptop", 1, snapshot(0.25, 8, 36, 22.5)),
    ];
    await using screen = await render(<ThreadDetailsMachineLoad environmentId={environmentId} />);
    const card = screen.container.querySelector('[data-testid="fork-fleet-machine-load"]');
    expect(card?.textContent).toContain("38%");
    expect(card?.textContent).toContain("21.5 GB / 52.0 GB");
    expect(
      [...card!.querySelectorAll('[data-testid="fork-fleet-machine-load-legend"]')].map(
        (entry) => entry.textContent,
      ),
    ).toEqual(["studio", "laptop"]);
    expect(card!.querySelectorAll('[data-testid="fork-fleet-machine-load-part"]')).toHaveLength(4);

    // One machine online: the upstream card, unchanged.
    state.fleet = [load("studio", 0, snapshot(0.5, 8, 16, 8))];
    await screen.rerender(<ThreadDetailsMachineLoad environmentId={environmentId} />);
    expect(screen.container.querySelector('[data-testid="fork-fleet-machine-load"]')).toBeNull();
    expect(screen.container.textContent).toContain("42%");
  });
});
