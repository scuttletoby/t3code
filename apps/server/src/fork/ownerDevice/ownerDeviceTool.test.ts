// Which connected T3 app the person is using now: the one with recent input wins, an app with
// several windows counts once, and an app whose reports stopped is not listed.
import { type AuthClientSession } from "@t3tools/contracts/auth";
import { type ClientActivityLease } from "@t3tools/contracts/background";
import { AuthSessionId, RpcClientId } from "@t3tools/contracts/baseSchemas";
import { describe, expect, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";

import { ownerDevices } from "./ownerDeviceTool.ts";

const NOW = DateTime.makeUnsafe("2026-12-19T12:00:00.000Z");
const at = (seconds: number) => DateTime.add(NOW, { seconds });

let nextClient = 0;
const lease = (
  session: string,
  window: string,
  state: Partial<ClientActivityLease> & { readonly updated: number },
): ClientActivityLease => ({
  sessionId: AuthSessionId.make(session),
  rpcClientId: RpcClientId.make(nextClient++),
  clientId: `${session}-${window}` as ClientActivityLease["clientId"],
  clientKind: "desktop-renderer",
  visible: false,
  focused: false,
  recentlyInteracted: false,
  scopes: [],
  updatedAt: at(state.updated),
  expiresAt: at(state.updated + 120),
  ...state,
});

const session = (id: string, label: string, os: string) =>
  ({
    sessionId: AuthSessionId.make(id),
    client: { label, os, deviceType: "desktop" },
  }) as unknown as AuthClientSession;

describe("owner_device", () => {
  it("names the app with recent input; one row per app; stopped apps are gone", () => {
    const sessions = [session("desk", "Desk PC", "Windows"), session("lap", "Laptop", "macOS")];
    const result = ownerDevices(
      [
        // The laptop's window is focused and newer, but nobody touched it.
        lease("lap", "a", { visible: true, focused: true, updated: -5 }),
        // The desk PC has two windows: a hidden one and the one in use.
        lease("desk", "a", { updated: -1 }),
        lease("desk", "b", { visible: true, recentlyInteracted: true, updated: -60 }),
        // A phone whose last report expired (closed or asleep).
        lease("phone", "a", {
          clientKind: "mobile",
          visible: true,
          recentlyInteracted: true,
          updated: -200,
        }),
      ],
      sessions,
      NOW,
    );
    expect(result.inUse?.name).toBe("Desk PC");
    expect(result.devices.map((device) => [device.name, device.state])).toEqual([
      ["Desk PC", "in use"],
      ["Laptop", "open"],
    ]);

    // Nobody has touched any app lately: no guess, and the agent is told so.
    const idle = ownerDevices(
      [lease("lap", "a", { visible: true, focused: true, updated: -5 })],
      sessions,
      NOW,
    );
    expect(idle.inUse).toBeNull();
    expect(idle.next).toContain("may be away");
    expect(ownerDevices([], [], NOW).devices).toEqual([]);
  });
});
