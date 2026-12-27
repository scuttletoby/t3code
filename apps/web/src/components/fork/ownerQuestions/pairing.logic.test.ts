import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { type PeerLinkSummary } from "@t3tools/contracts/peerLink";
import * as DateTime from "effect/DateTime";
import { describe, expect, it } from "vite-plus/test";

import { type PairingHost, type PairingMachine, pairingHosts, pairingWaits } from "./pairing.logic";

const laptop = EnvironmentId.make("laptop");
const server = EnvironmentId.make("server");
const desktop = EnvironmentId.make("desktop");

const NOW = DateTime.makeUnsafe("2026-11-30T12:00:00.000Z");
const at = (iso: string) => DateTime.makeUnsafe(iso);

const machine = (overrides: Partial<PairingMachine> = {}): PairingMachine => ({
  environmentId: server,
  label: "Server",
  enabled: true,
  phase: "reconnecting",
  awaitingApproval: true,
  detail: "Approve this device on Server. It shows code 4821.",
  ...overrides,
});

const link = (overrides: Partial<PeerLinkSummary> = {}): PeerLinkSummary => ({
  environmentId: desktop,
  label: "Desktop",
  urls: ["http://desktop.local:3773"],
  access: "full-access",
  linkedAt: at("2026-11-01T00:00:00.000Z"),
  expiresAt: at("2026-12-30T00:00:00.000Z"),
  lastReachedAt: at("2026-11-30T11:00:00.000Z"),
  lastError: null,
  status: "reachable",
  ...overrides,
});

const host = (links: PairingHost["links"], overrides: Partial<PairingHost> = {}): PairingHost => ({
  environmentId: server,
  label: "Server",
  links,
  ...overrides,
});

describe("pairingWaits: a device waiting for approval", () => {
  it("lists a saved machine where this device waits for approval, saying it once with the code", () => {
    const view = pairingWaits({ machines: [machine()], hosts: [], now: NOW });
    expect(view.approvals).toEqual([
      {
        environmentId: server,
        machineLabel: "Server",
        step: "Approve this device on Server. It shows code 4821. It is in Server's Settings → Connections, or on another device signed in to it.",
      },
    ]);
    expect(view.count).toBe(1);
  });

  it("lists nothing for a machine that is connected, failing, switched off or not waiting", () => {
    const view = pairingWaits({
      machines: [
        machine({ phase: "connected", awaitingApproval: false }),
        machine({ environmentId: laptop, awaitingApproval: false, detail: "timeout" }),
        machine({ environmentId: desktop, enabled: false }),
        machine({
          environmentId: EnvironmentId.make("vps"),
          phase: "error",
          awaitingApproval: false,
        }),
      ],
      hosts: [],
      now: NOW,
    });
    expect(view.approvals).toEqual([]);
    expect(view.count).toBe(0);
  });

  it("keeps the step when the connection gives no words of its own", () => {
    const view = pairingWaits({ machines: [machine({ detail: "  " })], hosts: [], now: NOW });
    expect(view.approvals[0]?.step).toBe(
      "Approve this device on Server, in its Settings → Connections, or from another device signed in to it.",
    );
  });
});

describe("pairingWaits: a machine link that needs a new pairing code", () => {
  it("lists an expired link, by status or by its end time", () => {
    const view = pairingWaits({
      machines: [],
      hosts: [
        host([
          link({ status: "expired" }),
          link({
            environmentId: laptop,
            label: "Laptop",
            expiresAt: at("2026-11-30T11:59:00.000Z"),
          }),
        ]),
      ],
      now: NOW,
    });
    expect(view.links).toEqual([
      {
        hostEnvironmentId: server,
        hostLabel: "Server",
        linkedEnvironmentId: desktop,
        linkedLabel: "Desktop",
        expiresInDays: null,
        title: "Server's link to Desktop expired",
        step: "Link Desktop from Server again with a new pairing code from Desktop. Agents on Server cannot work on Desktop until then.",
      },
      {
        hostEnvironmentId: server,
        hostLabel: "Server",
        linkedEnvironmentId: laptop,
        linkedLabel: "Laptop",
        expiresInDays: null,
        title: "Server's link to Laptop expired",
        step: "Link Laptop from Server again with a new pairing code from Laptop. Agents on Server cannot work on Laptop until then.",
      },
    ]);
  });

  it("lists a link that ends within 5 days, with the days left", () => {
    const view = pairingWaits({
      machines: [],
      hosts: [host([link({ expiresAt: at("2026-12-02T00:00:00.000Z") })])],
      now: NOW,
    });
    expect(view.links).toEqual([
      expect.objectContaining({
        linkedLabel: "Desktop",
        expiresInDays: 2,
        title: "Server's link to Desktop expires in 2 days",
        step: "Link Desktop from Server again with a new pairing code from Desktop before then.",
      }),
    ]);
    const oneDay = pairingWaits({
      machines: [],
      hosts: [host([link({ expiresAt: at("2026-12-01T00:00:00.000Z") })])],
      now: NOW,
    });
    expect(oneDay.links[0]?.title).toBe("Server's link to Desktop expires in 1 day");
  });

  it("lists nothing for a link with time left, or one that is only unreachable or failing", () => {
    const view = pairingWaits({
      machines: [],
      hosts: [
        host([
          link(),
          link({ environmentId: laptop, status: "unreachable", lastError: "no answer" }),
          link({ environmentId: EnvironmentId.make("vps"), lastError: "401 revoked" }),
        ]),
      ],
      now: NOW,
    });
    expect(view.links).toEqual([]);
    expect(view.count).toBe(0);
  });

  it("names a host whose links could not be read, and lists nothing for one still loading", () => {
    const view = pairingWaits({
      machines: [],
      hosts: [
        host("failed", { environmentId: laptop, label: "Laptop" }),
        host("loading"),
        host([link({ status: "expired" })], { environmentId: desktop, label: "Desktop" }),
      ],
      now: NOW,
    });
    expect(view.unreadHosts).toEqual(["Laptop"]);
    expect(view.links.map((row) => row.hostLabel)).toEqual(["Desktop"]);
  });

  it("sorts approvals and links by machine, and counts both", () => {
    const view = pairingWaits({
      machines: [
        machine({ environmentId: server, label: "Server" }),
        machine({ environmentId: laptop, label: "Laptop" }),
      ],
      hosts: [
        host([link({ environmentId: laptop, label: "Laptop", status: "expired" })]),
        host([link({ status: "expired" })], { environmentId: desktop, label: "Atelier" }),
      ],
      now: NOW,
    });
    expect(view.approvals.map((row) => row.machineLabel)).toEqual(["Laptop", "Server"]);
    expect(view.links.map((row) => `${row.hostLabel}>${row.linkedLabel}`)).toEqual([
      "Atelier>Desktop",
      "Server>Laptop",
    ]);
    expect(view.count).toBe(4);
  });
});

describe("pairingHosts: feeding each host's link list into the rows", () => {
  const hosts = [
    { environmentId: server, label: "Server" },
    { environmentId: laptop, label: "Laptop" },
  ];
  const success = (links: ReadonlyArray<PeerLinkSummary>) =>
    ({ _tag: "Success", value: { links } }) as const;

  it("pairs each host with its own list by position, and names a failed or loading one", () => {
    const paired = pairingHosts(hosts, [success([link()]), { _tag: "Failure" }], new Map());
    expect(paired.hosts).toEqual([
      host([link()]),
      host("failed", { environmentId: laptop, label: "Laptop" }),
    ]);
    const loading = pairingHosts(hosts, [{ _tag: "Initial" }], new Map());
    expect(loading.hosts.map((row) => row.links)).toEqual(["loading", "loading"]);
  });

  it("keeps a host's last list while it reloads, so its rows do not blink", () => {
    const first = pairingHosts(hosts, [success([link()]), { _tag: "Failure" }], new Map());
    // A machine connected: the key changed and every list starts loading again.
    const reloading = pairingHosts(
      [...hosts, { environmentId: desktop, label: "Desktop" }],
      [{ _tag: "Initial" }, undefined, { _tag: "Initial" }],
      first.last,
    );
    expect(reloading.hosts.map((row) => row.links)).toEqual([[link()], "failed", "loading"]);
    const fresh = pairingHosts(hosts, [success([]), success([link()])], reloading.last);
    expect(fresh.hosts.map((row) => row.links)).toEqual([[], [link()]]);
    // Nothing new: the same kept lists come back, so state holding them settles.
    expect(pairingHosts(hosts, [{ _tag: "Initial" }, undefined], fresh.last).last).toBe(fresh.last);
  });
});
