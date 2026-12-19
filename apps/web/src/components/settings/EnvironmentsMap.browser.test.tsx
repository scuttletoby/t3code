import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { PeerLinkSummary } from "@t3tools/contracts/peerLink";
import { PrimaryConnectionTarget } from "@t3tools/client-runtime/connection";
import * as DateTime from "effect/DateTime";
import * as Option from "effect/Option";
import { describe, expect, it, vi } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../test/render";
import {
  type AddEnvironmentPrefill,
  type LinkedEnvironmentPairingFailure,
  useAddLinkedEnvironment,
} from "../../state/linkedThreadView";
import { FleetDetails } from "./EnvironmentsMapDetails";
import {
  buildFleetGraph,
  type FleetEnvironmentInput,
  fleetEnvironmentNodeId,
  fleetStacks,
} from "@t3tools/client-runtime/environments-map";

// The pairing commands, by label: a linking environment that hands out a sign-in, at an address
// that answers, and a pairing that saves.
const commands = vi.hoisted(() => ({
  "environment-data:peer-links:pair-client": vi.fn(async () => ({
    _tag: "Success",
    value: {
      type: "credential",
      label: "vm-1",
      urls: ["https://vm.example.ts.net"],
      credential: "fixture",
    },
  })),
  "web:connection:reaches-environment": vi.fn(async () => ({ _tag: "Success", value: true })),
  "web:connection:connect-pairing": vi.fn(async () => ({ _tag: "Success" })),
}));
vi.mock(import("../../state/use-atom-command"), async (original) => {
  const actual = await original();
  return {
    ...actual,
    useAtomCommand: ((command: { readonly label: string }, options?: never) =>
      commands[command.label as keyof typeof commands] ??
      actual.useAtomCommand(command as never, options)) as unknown as typeof actual.useAtomCommand,
  };
});
vi.mock("../chat/GlobalVoiceInputIndicator", () => ({ GlobalVoiceInputIndicator: () => null }));
// One linked machine on the map, so a search can reach a node that is not this browser.
vi.mock(import("../../state/environments"), async (original) => ({
  ...(await original()),
  useEnvironments: () => ({
    isReady: true,
    environments: [
      {
        environmentId: EnvironmentId.make("desk"),
        label: "Desk",
        displayUrl: "http://localhost:12345",
        relayManaged: false,
        pinned: false,
        entry: {
          target: new PrimaryConnectionTarget({
            environmentId: EnvironmentId.make("desk"),
            label: "Desk",
            httpBaseUrl: "http://localhost:12345",
            wsBaseUrl: "ws://localhost:12345/ws",
          }),
          profile: Option.none(),
          enabled: true,
        },
        connection: { phase: "connected", error: null, traceId: null },
        refusedRouteIds: [],
        serverConfig: null,
      },
    ],
    presentationById: new Map(),
  }),
}));

const linkedAt = DateTime.makeUnsafe("2026-11-19T12:00:00.000Z");
const hubLinks: ReadonlyArray<PeerLinkSummary> = Array.from({ length: 10 }, (_, index) => ({
  environmentId: EnvironmentId.make(`vm-${index + 1}`),
  label: `vm-${index + 1}`,
  urls: [],
  access: "approval-required",
  linkedAt,
  expiresAt: DateTime.makeUnsafe("2027-01-01T00:00:00.000Z"),
  lastReachedAt: null,
  lastError: null,
  status: "reachable",
}));
const hub: FleetEnvironmentInput = {
  environmentId: EnvironmentId.make("hub"),
  label: "hub",
  machine: "server",
  phase: "connected",
  enabled: true,
  routes: [],
  activeRouteId: null,
  refusedRouteIds: [],
  offersLinks: true,
  canWriteAccess: true,
  hasLinkAddress: true,
  outgoing: { state: "loaded", links: hubLinks },
};

/** The map's details for one machine, adding it the way Connections does. */
function LinkedMachineDetails(props: {
  readonly access: PeerLinkSummary["access"];
  readonly addWithCode: (
    prefill: AddEnvironmentPrefill,
    failure: LinkedEnvironmentPairingFailure | null,
  ) => void;
}) {
  const vm = EnvironmentId.make("vm-1");
  const graph = buildFleetGraph({
    clientLabel: "This browser",
    environments: [
      {
        ...hub,
        outgoing: {
          state: "loaded",
          links: [{ ...hubLinks[0]!, access: props.access, urls: ["https://vm.example.ts.net"] }],
        },
      },
    ],
    connectMachines: [],
    now: linkedAt,
  });
  const addLinkedEnvironment = useAddLinkedEnvironment(props.addWithCode);
  return (
    <FleetDetails
      graph={graph}
      stacks={fleetStacks(graph, new Set())}
      environments={[]}
      connectProblem={null}
      selection={{ kind: "node", id: fleetEnvironmentNodeId(vm) }}
      found={null}
      onSelect={() => {}}
      onLinkFrom={() => {}}
      onLinkBack={() => {}}
      onToggleStack={() => {}}
      renderSavedEnvironment={() => null}
      renderConnectMachine={() => null}
      onAddEnvironment={addLinkedEnvironment}
    />
  );
}

describe("EnvironmentsMap", () => {
  it("adds a machine known only through a full-access link in one step, with no pairing code", async () => {
    const addWithCode = vi.fn();
    await using _screen = await render(
      <LinkedMachineDetails access="full-access" addWithCode={addWithCode} />,
    );

    await page.getByRole("button", { name: "Add environment" }).click();

    await vi.waitFor(() =>
      expect(commands["web:connection:connect-pairing"]).toHaveBeenCalledWith({
        host: "https://vm.example.ts.net",
        pairingCode: "fixture",
        expectedEnvironmentId: EnvironmentId.make("vm-1"),
      }),
    );
    expect(commands["environment-data:peer-links:pair-client"]).toHaveBeenCalledWith({
      environmentId: hub.environmentId,
      input: { environmentId: EnvironmentId.make("vm-1") },
    });
    expect(addWithCode).not.toHaveBeenCalled();
  });

  it("asks for a pairing code for a machine known only through a link below full access", async () => {
    commands["environment-data:peer-links:pair-client"].mockClear();
    const addWithCode = vi.fn();
    await using _screen = await render(
      <LinkedMachineDetails access="approval-required" addWithCode={addWithCode} />,
    );

    await page.getByRole("button", { name: "Add environment" }).click();

    // The pairing code goes only to an address that still answers as this machine.
    await vi.waitFor(() =>
      expect(addWithCode).toHaveBeenCalledWith(
        {
          environmentId: EnvironmentId.make("vm-1"),
          label: "vm-1",
          host: "https://vm.example.ts.net",
        },
        null,
      ),
    );
    expect(commands["environment-data:peer-links:pair-client"]).not.toHaveBeenCalled();
  });
});
