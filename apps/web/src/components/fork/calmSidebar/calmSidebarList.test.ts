// Fork (calm sidebar): the role rows in upstream's list data (order, sections, parked
// keys), and the order and section each role row is drawn with. Each test names the question it
// answers.
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/models";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import type { SidebarSection } from "../../Sidebar.logic";
import { calmListRows, calmSidebarView, calmThreadKey } from "./calmSidebar.logic";
import { parkedKeys, setTopSections, type Top, topThreads } from "./calmSidebarList";

const local = EnvironmentId.make("local");
const game = ProjectId.make("project-game");
const site = ProjectId.make("project-site");
const NOW = "2026-11-27T12:00:00.000Z";

const shell = (
  id: string,
  projectId: ProjectId,
  changes: Record<string, unknown> = {},
): EnvironmentThreadShell =>
  ({
    environmentId: local,
    id: ThreadId.make(id),
    projectId,
    title: id,
    lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: ThreadId.make(id) },
    delegatedFrom: null,
    archivedAt: null,
    deletedAt: null,
    settledOverride: null,
    snoozedUntil: null,
    snoozedAt: null,
    pinnedAt: null,
    hasPendingApprovals: false,
    hasPendingUserInput: false,
    pendingSubagentRequest: null,
    pendingGuestMessageCount: 0,
    ...changes,
  }) as unknown as EnvironmentThreadShell;

const ROLES = new Map([
  [
    local,
    {
      assistant: ThreadId.make("helper"),
      orchestrators: new Map([
        [game, ThreadId.make("game-lead")],
        [site, ThreadId.make("site-lead")],
      ]),
    },
  ],
]);

const calmRows = (visible: ReadonlyArray<EnvironmentThreadShell>) =>
  calmListRows(
    calmSidebarView({ visible, roles: ROLES, enabled: true, searching: false, now: NOW }),
  );

describe("role rows as drawn", () => {
  it("the assistant comes first, then the orchestrators in list order, whatever the list order", () => {
    const rows = calmRows([
      shell("site-lead", site),
      shell("worker", game),
      shell("helper", site),
      shell("game-lead", game),
    ]);
    expect(rows.map((row) => [row.thread.id, row.role])).toEqual([
      ["helper", "assistant"],
      ["site-lead", "orchestrator"],
      ["game-lead", "orchestrator"],
    ]);
  });

  it("each row's section is its own state, by upstream's rule: snoozed before settled before pinned", () => {
    const rows = calmRows([
      shell("helper", site, { pinnedAt: NOW }),
      shell("game-lead", game, {
        settledOverride: "settled",
        snoozedUntil: "2026-11-28T00:00:00.000Z",
      }),
      shell("site-lead", site, { settledOverride: "settled" }),
    ]);
    expect(rows.map((row) => [row.thread.id, row.section])).toEqual([
      ["helper", "pinned"],
      ["game-lead", "snoozed"],
      ["site-lead", "settled"],
    ]);
  });

  it("calm off, no role held or a search running: no role rows", () => {
    const list = [shell("helper", site), shell("worker", game)];
    for (const input of [
      { enabled: false, searching: false, visible: list },
      { enabled: true, searching: true, visible: list },
      { enabled: true, searching: false, visible: [shell("worker", game)] },
      { enabled: true, searching: false, visible: [] },
    ]) {
      expect(calmListRows(calmSidebarView({ ...input, roles: ROLES, now: NOW }))).toEqual([]);
    }
  });
});

describe("role rows in upstream's list data", () => {
  const helper = shell("helper", site);
  const lead = shell("game-lead", game, { settledOverride: "settled" });
  const siteLead = shell("site-lead", site, { snoozedUntil: "2026-11-28T00:00:00.000Z" });
  const top: Top = calmRows([helper, lead, siteLead]);
  const otherSettled = shell("old", game, { settledOverride: "settled" });
  const otherSnoozed = shell("later", game, { snoozedUntil: "2026-11-28T00:00:00.000Z" });

  it("no role rows (calm off): nothing is added, and upstream's own sets stand", () => {
    expect(topThreads(undefined)).toEqual([]);
    const sections = new Map<string, SidebarSection>([["kept", "active"]]);
    setTopSections(sections, undefined);
    expect([...sections]).toEqual([["kept", "active"]]);
    expect(parkedKeys(undefined, [otherSettled], [otherSnoozed])).toEqual({});
    expect(parkedKeys([], [otherSettled], [otherSnoozed])).toEqual({});
  });

  it("role rows lead the order in drawn order, and each gets its own section", () => {
    expect(topThreads(top).map((thread) => thread.id)).toEqual([
      "helper",
      "game-lead",
      "site-lead",
    ]);
    const sections = new Map<string, SidebarSection>([["kept", "active"]]);
    setTopSections(sections, top);
    expect(Object.fromEntries(sections)).toEqual({
      kept: "active",
      [calmThreadKey(helper)]: "active",
      [calmThreadKey(lead)]: "settled",
      [calmThreadKey(siteLead)]: "snoozed",
    });
  });

  it("no parked role row: upstream's own settled and snoozed sets stand", () => {
    expect(parkedKeys(calmRows([helper]), [otherSettled], [otherSnoozed])).toEqual({});
  });

  it("parked role rows join upstream's settled and snoozed sets, which keep their own rows", () => {
    const keys = parkedKeys(top, [otherSettled], [otherSnoozed]);
    expect([...(keys.settledThreadKeys ?? [])]).toEqual([
      calmThreadKey(otherSettled),
      calmThreadKey(lead),
    ]);
    expect([...(keys.snoozedThreadKeys ?? [])]).toEqual([
      calmThreadKey(otherSnoozed),
      calmThreadKey(siteLead),
    ]);
  });
});
