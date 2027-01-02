// Fork (assistant, issue 1598): one assistant shown, and the home named only when it is clear.
import type { EnvironmentId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { type AssistantHomeServer, assistantHomeView } from "./assistantHome.ts";

const server = (
  id: string,
  extra: Partial<Omit<AssistantHomeServer, "environmentId">> = {},
): AssistantHomeServer => ({
  environmentId: id as EnvironmentId,
  enabled: true,
  home: null,
  hasAssistant: true,
  alwaysOn: undefined,
  ...extra,
});

describe("assistantHomeView", () => {
  it("shows one assistant and names the home only when it is clear", () => {
    const cases: ReadonlyArray<{
      readonly name: string;
      readonly servers: ReadonlyArray<AssistantHomeServer>;
      readonly view: ReturnType<typeof assistantHomeView>;
    }> = [
      {
        name: "empty: nothing",
        servers: [],
        view: { shown: null, home: null, toName: [], conflict: false },
      },
      {
        name: "one machine: its own, nothing named",
        servers: [server("mac")],
        view: { shown: "mac" as EnvironmentId, home: null, toName: [], conflict: false },
      },
      {
        name: "first run: the one always-on server is named on every server",
        servers: [
          server("mac", { alwaysOn: false }),
          server("hub", { alwaysOn: true }),
          server("pc-a"),
        ],
        view: {
          shown: "hub" as EnvironmentId,
          home: "hub" as EnvironmentId,
          toName: ["mac", "hub", "pc-a"] as Array<EnvironmentId>,
          conflict: false,
        },
      },
      {
        name: "uptime not known yet: nothing named, one shown (the same on every device)",
        servers: [server("pc-a"), server("mac")],
        view: { shown: "mac" as EnvironmentId, home: null, toName: [], conflict: false },
      },
      {
        name: "a device offline for days comes back unnamed: named; its own (not retired yet) is not shown",
        servers: [
          server("hub", { home: "hub" }),
          server("pc-a", { home: "hub", hasAssistant: false }),
          server("mac"),
        ],
        view: {
          shown: "hub" as EnvironmentId,
          home: "hub" as EnvironmentId,
          toName: ["mac"] as Array<EnvironmentId>,
          conflict: false,
        },
      },
      {
        name: "settings not loaded yet: its thread is shown as the assistant, nothing is named for it",
        servers: [server("hub", { enabled: null }), server("mac", { home: "hub" })],
        view: {
          shown: "hub" as EnvironmentId,
          home: "hub" as EnvironmentId,
          toName: [],
          conflict: false,
        },
      },
      {
        name: "settings not loaded yet beside a loaded server: the loaded one's, as after the load",
        servers: [server("hub", { enabled: null, alwaysOn: true }), server("mac")],
        view: { shown: "mac" as EnvironmentId, home: null, toName: [], conflict: false },
      },
      {
        name: "the home is down and its roles unknown: no device's own is shown",
        servers: [
          server("hub", { home: "hub", hasAssistant: false }),
          server("mac", { home: "hub" }),
        ],
        view: { shown: null, home: "hub" as EnvironmentId, toName: [], conflict: false },
      },
      {
        name: "two servers each think they are home: the person picks; nothing is named",
        servers: [
          server("hub", { home: "hub", alwaysOn: true }),
          server("pc-a", { home: "pc-a" }),
          server("mac"),
        ],
        view: {
          shown: "hub" as EnvironmentId,
          home: "hub" as EnvironmentId,
          toName: [],
          conflict: true,
        },
      },
      {
        name: "off servers neither vote nor show",
        servers: [server("hub", { enabled: false, alwaysOn: true }), server("mac")],
        view: { shown: "mac" as EnvironmentId, home: null, toName: [], conflict: false },
      },
    ];
    for (const entry of cases) {
      expect(assistantHomeView(entry.servers), entry.name).toEqual(entry.view);
    }
  });
});
