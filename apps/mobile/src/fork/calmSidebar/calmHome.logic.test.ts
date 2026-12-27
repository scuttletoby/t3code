import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Atom from "effect/reactivity/Atom";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import { describe, expect, it } from "vite-plus/test";

import { createSwipeRowActivation } from "../../features/home/swipe-row-activation";
import {
  buildThreadListRowItems,
  type ThreadListItem,
} from "@t3tools/client-runtime/state/thread-list";
import type { ThreadListRowItem } from "../../features/threads/threadList";
import { scopedThreadKey } from "../../lib/scopedEntities";
import { makeThreadShellFixture } from "../../test-fixtures";
import {
  calmGroupWakeKeys,
  calmHomeItemsAreEqual,
  calmHomeLayout,
  calmHomeListProps,
  calmRolesAtom,
  calmRowIsActive,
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

function row(shell: EnvironmentThreadShell): ThreadListItem {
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
function upstreamItems(): ThreadListRowItem[] {
  return buildThreadListRowItems({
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
    assistantKey: scopedThreadKey(environmentId, assistant.id),
    ...overrides,
  });
}

const keys = (items: ReadonlyArray<ThreadListRowItem>) => items.map((item) => item.key);
const threadKey = (shell: EnvironmentThreadShell) => `list-thread:${environmentId}:${shell.id}`;
const render = () => null;

describe("calm home view: off", () => {
  it("spreads exactly {} while off, so upstream's data and row stay", () => {
    const props = calmHomeListProps(layout({ enabled: false, assistantKey: null }), render);
    expect(props).toStrictEqual({});
    expect(Object.keys(props)).toHaveLength(0);
    expect("data" in props).toBe(false);
  });

  it("is off while a search runs", () => {
    expect(layout({ searching: true })).toEqual({ kind: "off" });
  });

  it("is off when no listed thread holds a role", () => {
    expect(layout({ roles: new Map(), assistantKey: null })).toEqual({ kind: "off" });
  });
});

describe("the assistant, whose face is over the list", () => {
  const listed = (overrides: Parameters<typeof layout>[0]) => {
    const view = layout(overrides);
    if (view.kind !== "calm") throw new Error("a layout expected");
    expect(view.group).toBeNull();
    return keys(view.data);
  };
  const withoutIt = [
    threadKey(plainA),
    threadKey(plainB),
    threadKey(orchestrator),
    "list-settled-shelf",
    threadKey(settled),
  ];

  it("has no row while the calm view is off", () => {
    expect(listed({ enabled: false })).toEqual(withoutIt);
  });

  it("alone on top folds nothing: the rest of the list stays whole", () => {
    const roles = new Map([[environmentId, { assistant: assistant.id, orchestrators: new Map() }]]);
    expect(listed({ roles })).toEqual(withoutIt);
  });

  it("of another server, which has no face here, stays a row like any other", () => {
    const view = layout({ assistantKey: null, expanded: true });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data).slice(0, 3)).toEqual([
      threadKey(orchestrator),
      threadKey(plainA),
      threadKey(assistant),
    ]);
  });
});

describe("calm home view: on", () => {
  it("lists the role rows, the group, then upstream's rows without the folded ones", () => {
    const view = layout();
    expect(view.kind).toBe("calm");
    if (view.kind !== "calm") return;
    expect(keys(view.data)).toEqual([
      threadKey(orchestrator),
      "list-settled-shelf",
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
      threadKey(orchestrator),
      threadKey(plainA),
      threadKey(plainB),
      "list-settled-shelf",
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
    if (closedGroup.type !== "list-thread") throw new Error("thread row expected");
    expect(closedGroup.showTrailingDivider).toBe(false);
    expect(closedProps.getItemType?.(closedGroup)).toBe("fork-calm-group-row");
    const closedLast = closed.data.at(-1);
    const openLast = open.data.at(-1);
    if (closedLast === undefined || openLast === undefined) throw new Error("rows expected");
    expect(openProps.getItemType?.(openLast)).toBe("list-thread");
    expect(calmHomeItemsAreEqual(closedGroup, openGroup)).toBe(false);
    expect(calmHomeItemsAreEqual(closedLast, openLast)).toBe(true);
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
    expect(seen).toEqual(["Other threads (2)", null, null]);
  });

  it("maps each moved row to upstream's row at its index, for swipe wake-up", () => {
    const view = layout();
    if (view.kind !== "calm") throw new Error("calm expected");
    const items = upstreamItems();
    expect(view.aliases.get(threadKey(orchestrator))).toBe(items[0]?.key);
  });
});

describe("calm home view: swipe wake-up", () => {
  function calm(view: ReturnType<typeof layout>) {
    if (view.kind !== "calm") throw new Error("calm expected");
    return view;
  }

  it("wakes the rows the group reveals after a scroll", () => {
    const closed = calm(layout());
    const open = calm(layout({ expanded: true }));
    const activation = createSwipeRowActivation();
    // A scroll wakes the calm list's own rows (upstream reads the list's data).
    activation.activate(keys(closed.data));
    // Opening the group changes only the calm data, so upstream wakes nothing again.
    expect(calmRowIsActive(open.aliases, activation.isActive, threadKey(plainA))).toBe(false);

    const wake = calmGroupWakeKeys(closed, open, (key) =>
      calmRowIsActive(closed.aliases, activation.isActive, key),
    );
    if (wake === null) throw new Error("rows to wake expected");
    activation.activate(wake);
    for (const key of keys(open.data)) {
      expect(calmRowIsActive(open.aliases, activation.isActive, key)).toBe(true);
    }
  });

  it("keeps the listed rows awake when the group folds", () => {
    const open = calm(layout({ expanded: true }));
    const closed = calm(layout());
    const activation = createSwipeRowActivation();
    activation.activate(keys(open.data).slice(1));
    expect(
      calmGroupWakeKeys(open, closed, (key) =>
        calmRowIsActive(open.aliases, activation.isActive, key),
      ),
    ).toEqual(keys(closed.data));
  });

  it("wakes nothing while no row is awake yet", () => {
    const activation = createSwipeRowActivation();
    expect(
      calmGroupWakeKeys(calm(layout()), calm(layout({ expanded: true })), activation.isActive),
    ).toBeNull();
  });
});

describe("calm home view: shelf counts", () => {
  const working = thread("working");

  function shelfItems(threads: ReadonlyArray<EnvironmentThreadShell>, top: number) {
    return buildThreadListRowItems({
      items: threads.map(row),
      pendingTasks: [],
      workingCount: threads.length - top,
      workingShelfHeaderIndex: top,
      workingShelfExpanded: true,
    });
  }

  it("leaves the role rows moved to the top out of their shelf's count", () => {
    const view = layout({ items: shelfItems([plainA, assistant, orchestrator, working], 2) });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(view.data.find((item) => item.type === "list-working-shelf")).toMatchObject({
      count: 1,
    });
    expect(keys(view.data)).toEqual([
      threadKey(orchestrator),
      "list-working-shelf",
      threadKey(working),
    ]);
  });

  it("drops a shelf header whose every row went to the top", () => {
    const view = layout({ items: shelfItems([plainA, assistant, orchestrator], 2) });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data)).toEqual([threadKey(orchestrator)]);
  });
});

describe("calm home view: roles source", () => {
  it("reads the roles atom only while the calm view is on", () => {
    let reads = 0;
    const roles = Atom.make(() => {
      reads += 1;
      return ROLES;
    });
    const registry = AtomRegistry.make();
    const offAtom = calmRolesAtom(false, roles);
    const unmountOff = registry.subscribe(offAtom, () => {});
    expect(registry.get(offAtom).size).toBe(0);
    expect(reads).toBe(0);
    unmountOff();
    const onAtom = calmRolesAtom(true, roles);
    expect(registry.get(onAtom)).toBe(ROLES);
    expect(reads).toBe(1);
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
