// Fork: working threads stay synced on every enabled machine, not only local ones.
import {
  BearerConnectionProfile,
  BearerConnectionTarget,
  PrimaryConnectionTarget,
  RelayConnectionTarget,
  type ConnectionCatalogEntry,
} from "@t3tools/client-runtime/connection";
import type { EnvironmentCatalogState } from "@t3tools/client-runtime/state/connections";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Option from "effect/Option";
import * as Atom from "effect/reactivity/Atom";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { describe, expect, it } from "vite-plus/test";

import { createSyncedEnvironmentIdsAtom } from "./workingThreadSync.logic";

const LOCAL = EnvironmentId.make("local");
const REMOTE = EnvironmentId.make("remote");
const RELAY = EnvironmentId.make("relay");
const OFF = EnvironmentId.make("off");

const local: ConnectionCatalogEntry = {
  target: new PrimaryConnectionTarget({
    environmentId: LOCAL,
    label: "Local",
    httpBaseUrl: "http://127.0.0.1:3773",
    wsBaseUrl: "ws://127.0.0.1:3773/ws",
  }),
  profile: Option.none(),
  enabled: true,
};
const remote: ConnectionCatalogEntry = {
  target: new BearerConnectionTarget({ environmentId: REMOTE, label: "VPS", connectionId: "vps" }),
  profile: Option.some(
    new BearerConnectionProfile({
      connectionId: "vps",
      environmentId: REMOTE,
      label: "VPS",
      httpBaseUrl: "https://vps.example.com",
      wsBaseUrl: "wss://vps.example.com",
    }),
  ),
  enabled: true,
};
const relay: ConnectionCatalogEntry = {
  target: new RelayConnectionTarget({ environmentId: RELAY, label: "Relay" }),
  profile: Option.none(),
  enabled: true,
};

const catalog = (
  entries: ReadonlyArray<readonly [EnvironmentId, ConnectionCatalogEntry]>,
): EnvironmentCatalogState => ({ isReady: true, entries: new Map(entries) });

describe("createSyncedEnvironmentIdsAtom", () => {
  it("syncs every enabled machine, remote and relay too, and keeps its array until the set changes", () => {
    const registry = AtomRegistry.make();
    const catalogAtom = Atom.make(
      catalog([
        [LOCAL, local],
        [REMOTE, remote],
        [RELAY, relay],
        [OFF, { ...remote, enabled: false }],
      ]),
    ).pipe(Atom.keepAlive);
    const idsAtom = createSyncedEnvironmentIdsAtom(catalogAtom);

    const first = registry.get(idsAtom);
    expect(first).toEqual([LOCAL, REMOTE, RELAY]);

    registry.set(
      catalogAtom,
      catalog([
        [LOCAL, { ...local, profile: Option.none() }],
        [REMOTE, remote],
        [RELAY, relay],
      ]),
    );
    expect(registry.get(idsAtom)).toBe(first);

    registry.set(catalogAtom, catalog([[LOCAL, local]]));
    expect(registry.get(idsAtom)).toEqual([LOCAL]);
    registry.dispose();
  });
});
