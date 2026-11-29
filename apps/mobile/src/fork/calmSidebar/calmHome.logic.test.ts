import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  buildThreadListV2ListItems,
  type ThreadListV2Item,
  type ThreadListV2ListItem,
} from "../../features/threads/threadListV2";
import { scopedThreadKey } from "../../lib/scopedEntities";
import { makeThreadShellFixture } from "../../test-fixtures";
import {
  calmHomeItemsAreEqual,
  calmHomeLayout,
  calmHomeListProps,
  readCalmFlag,
  writeCalmFlag,
} from "./calmHome.logic";

const environmentId = EnvironmentId.make("environment-1");
const projectId = ProjectId.make("project-1");
const NOW = "2026-06-02T00:00:00.000Z";

function thread(id: string, overrides: Partial<EnvironmentThreadShell> = {}) {
  return makeThreadShellFixture({
    environmentId,
    projectId,
    id: ThreadId.make(id),
    title: id,
    ...overrides,
  });
}

function row(shell: EnvironmentThreadShell): ThreadListV2Item {
  return {
    thread: shell,
    variant: "card",
    snoozed: false,
    pinned: false,
    wokeAt: null,
    isLast: false,
  };
}

const assistant = thread("assistant");
const orchestrator = thread("orchestrator");
const plainA = thread("plain-a");
const plainB = thread("plain-b", { hasPendingApprovals: true });
const settled = thread("settled", { settledOverride: "settled" });

/** Upstream's own list: four threads on top, then the settled shelf. */
function upstreamItems(): ThreadListV2ListItem[] {
  return buildThreadListV2ListItems({
    items: [plainA, assistant, plainB, orchestrator, settled].map(row),
    pendingTasks: [],
    settledCount: 1,
    settledShelfHeaderIndex: 4,
    settledShelfExpanded: true,
  });
}

const ROLES: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map([
  [
    environmentId,
    { assistant: assistant.id, orchestrators: new Map([[projectId, orchestrator.id]]) },
  ],
]);

function layout(overrides: Partial<Parameters<typeof calmHomeLayout>[0]> = {}) {
  return calmHomeLayout({
    items: upstreamItems(),
    roles: ROLES,
    enabled: true,
    searching: false,
    expanded: false,
    openThreadKey: null,
    now: NOW,
    scopeTitle: null,
    ...overrides,
  });
}

const keys = (items: ReadonlyArray<ThreadListV2ListItem>) => items.map((item) => item.key);
const threadKey = (shell: EnvironmentThreadShell) => `v2-thread:${environmentId}:${shell.id}`;
const render = () => null;

describe("calm home view: off", () => {
  it("spreads exactly {} while off, so upstream's data and row stay", () => {
    const props = calmHomeListProps(layout({ enabled: false }), render);
    expect(props).toStrictEqual({});
    expect(Object.keys(props)).toHaveLength(0);
    expect("data" in props).toBe(false);
  });

  it("is off while a search runs", () => {
    expect(layout({ searching: true })).toEqual({ kind: "off" });
  });

  it("is off when no listed thread holds a role", () => {
    expect(layout({ roles: new Map() })).toEqual({ kind: "off" });
  });
});

describe("calm home view: on", () => {
  it("lists the role rows, the group, then upstream's rows without the folded ones", () => {
    const view = layout();
    expect(view.kind).toBe("calm");
    if (view.kind !== "calm") return;
    expect(keys(view.data)).toEqual([
      threadKey(assistant),
      threadKey(orchestrator),
      "v2-settled-shelf",
      threadKey(settled),
    ]);
    expect(view.groupItem?.key).toBe(threadKey(orchestrator));
    expect(view.group).toEqual({
      label: "Other threads (2)",
      waiting: "1 waiting",
      expanded: false,
    });
  });

  it("shows the folded threads in upstream's order while the group is open", () => {
    const view = layout({ expanded: true });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data)).toEqual([
      threadKey(assistant),
      threadKey(orchestrator),
      threadKey(plainA),
      threadKey(plainB),
      "v2-settled-shelf",
      threadKey(settled),
    ]);
  });

  it("never folds the thread open in the side column", () => {
    const view = layout({ openThreadKey: scopedThreadKey(environmentId, plainB.id) });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data)).toContain(threadKey(plainB));
    expect(keys(view.data)).not.toContain(threadKey(plainA));
  });

  it("names the picked project scope", () => {
    const view = layout({ scopeTitle: "Website" });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(view.group?.label).toBe("Other threads in Website (2)");
  });

  it("keeps upstream's item type and redraws the group row when the group opens", () => {
    const closed = layout();
    const open = layout({ expanded: true });
    if (closed.kind !== "calm" || open.kind !== "calm") throw new Error("calm expected");
    const closedProps = calmHomeListProps(closed, render);
    const openProps = calmHomeListProps(open, render);
    const closedGroup = closed.groupItem;
    const openGroup = open.groupItem;
    if (closedGroup === null || openGroup === null) throw new Error("group expected");
    if (closedGroup.type !== "v2-thread") throw new Error("thread row expected");
    expect(closedGroup.showTrailingDivider).toBe(false);
    expect(closedProps.getItemType?.(closedGroup)).toBe("fork-calm-group-row");
    const [closedFirst] = closed.data;
    const [openFirst] = open.data;
    if (closedFirst === undefined || openFirst === undefined) throw new Error("rows expected");
    expect(openProps.getItemType?.(openFirst)).toBe("v2-thread");
    expect(calmHomeItemsAreEqual(closedGroup, openGroup)).toBe(false);
    expect(calmHomeItemsAreEqual(closedFirst, openFirst)).toBe(true);
  });

  it("passes the group only to the last role row", () => {
    const view = layout();
    if (view.kind !== "calm") throw new Error("calm expected");
    const seen: Array<string | null> = [];
    const props = calmHomeListProps(view, (_info, group) => {
      seen.push(group?.label ?? null);
      return null;
    });
    for (const item of view.data) props.renderItem?.({ item });
    expect(seen).toEqual([null, "Other threads (2)", null, null]);
  });

  it("maps each moved row to upstream's row at its index, for swipe wake-up", () => {
    const view = layout();
    if (view.kind !== "calm") throw new Error("calm expected");
    const items = upstreamItems();
    expect(view.aliases.get(threadKey(assistant))).toBe(items[0]?.key);
    expect(view.aliases.get(threadKey(orchestrator))).toBe(items[1]?.key);
  });

  it("puts a role thread back in its place once it loses the role", () => {
    const view = layout({
      roles: new Map([[environmentId, { assistant: assistant.id, orchestrators: new Map() }]]),
      expanded: true,
    });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data).slice(0, 4)).toEqual([
      threadKey(assistant),
      threadKey(plainA),
      threadKey(plainB),
      threadKey(orchestrator),
    ]);
  });
});

describe("calm home switches", () => {
  it("reads only the exact text true as on", () => {
    expect(readCalmFlag(writeCalmFlag(true))).toBe(true);
    expect(readCalmFlag(writeCalmFlag(false))).toBe(false);
    for (const bad of [null, undefined, "", "TRUE", "1", "tru", '{"on":true}']) {
      expect(readCalmFlag(bad)).toBe(false);
    }
  });
});
