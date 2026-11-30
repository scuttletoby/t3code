import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import { EnvironmentId, ProjectId, RunId, ThreadId } from "@t3tools/contracts";
import { Atom, AtomRegistry } from "effect/reactivity";
import { describe, expect, it } from "vite-plus/test";

import { createSwipeRowActivation } from "../../features/home/swipe-row-activation";
import { withThreadDismissal } from "../../features/home/thread-dismissal";
import {
  buildThreadListV2ListItems,
  type ThreadListV2Item,
  type ThreadListV2ListItem,
} from "../../features/threads/threadListV2";
import { scopedThreadKey } from "../../lib/scopedEntities";
import { makeThreadShellFixture } from "../../test-fixtures";
import {
  assistantCardBadge,
  calmGroupWakeKeys,
  calmHomeItemsAreEqual,
  calmHomeLayout,
  calmHomeListProps,
  calmRolesAtom,
  calmRowIsActive,
  readCalmFlag,
  registerAssistantCardDismissal,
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
    assistantCard: false,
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
    return buildThreadListV2ListItems({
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
    expect(view.data.find((item) => item.type === "v2-working-shelf")).toMatchObject({ count: 1 });
    expect(keys(view.data)).toEqual([
      threadKey(assistant),
      threadKey(orchestrator),
      "v2-working-shelf",
      threadKey(working),
    ]);
  });

  it("drops a shelf header whose every row went to the top", () => {
    const view = layout({ items: shelfItems([plainA, assistant, orchestrator], 2) });
    if (view.kind !== "calm") throw new Error("calm expected");
    expect(keys(view.data)).toEqual([threadKey(assistant), threadKey(orchestrator)]);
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

describe("calm home view: the assistant's card", () => {
  const ASSISTANT_ONLY: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map([
    [environmentId, { assistant: assistant.id, orchestrators: new Map() }],
  ]);
  const ORCHESTRATOR_ONLY: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map([
    [environmentId, { assistant: null, orchestrators: new Map([[projectId, orchestrator.id]]) }],
  ]);
  const dismissalKey = (shell: EnvironmentThreadShell) => `${shell.environmentId}:${shell.id}`;
  const cardKeys = (view: ReturnType<typeof layout>) =>
    view.kind === "calm" ? [...view.cards.keys()].map((item) => item.key) : [];

  it("draws the assistant's role row as a card, and no other row", () => {
    const view = layout({ assistantCard: true });
    if (view.kind !== "calm") throw new Error("expected the calm view");
    expect(cardKeys(view)).toEqual([threadKey(assistant)]);
    const [item] = view.cards.keys();
    expect(view.cards.get(item!)).toEqual({ badge: null, threadKey: dismissalKey(assistant) });
    expect(view.data.filter((entry) => entry === item)).toHaveLength(1);
    expect(keys(view.data).slice(0, 2)).toEqual([threadKey(assistant), threadKey(orchestrator)]);
  });

  it("draws a card for each environment's assistant", () => {
    const otherEnvironment = EnvironmentId.make("environment-2");
    const otherAssistant = makeThreadShellFixture({
      environmentId: otherEnvironment,
      projectId,
      id: ThreadId.make("assistant"),
      title: "other assistant",
      hasPendingApprovals: true,
    });
    const items = buildThreadListV2ListItems({
      items: [plainA, assistant, otherAssistant, plainB].map(row),
      pendingTasks: [],
      settledCount: 0,
      settledShelfHeaderIndex: null,
      settledShelfExpanded: false,
    });
    const roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles> = new Map([
      [environmentId, { assistant: assistant.id, orchestrators: new Map() }],
      [otherEnvironment, { assistant: otherAssistant.id, orchestrators: new Map() }],
    ]);
    const view = layout({ assistantCard: true, items, roles });
    if (view.kind !== "calm") throw new Error("expected the calm view");
    const otherKey = `v2-thread:${otherEnvironment}:${otherAssistant.id}`;
    expect(cardKeys(view)).toEqual([threadKey(assistant), otherKey]);
    expect([...view.cards.values()]).toEqual([
      { badge: null, threadKey: dismissalKey(assistant) },
      { badge: "Waiting on you", threadKey: dismissalKey(otherAssistant) },
    ]);
    const seen: Array<{ key: string; card: unknown }> = [];
    const props = calmHomeListProps(view, (info: { item: ThreadListV2ListItem }, _group, card) => {
      seen.push({ key: info.item.key, card });
      return null;
    });
    for (const item of props.data ?? []) props.renderItem?.({ item });
    expect(seen.filter((entry) => entry.card !== null).map((entry) => entry.key)).toEqual([
      threadKey(assistant),
      otherKey,
    ]);
    const types = (props.data ?? []).slice(0, 2).map((item) => props.getItemType?.(item));
    expect(types).toEqual(["fork-calm-assistant-card", "fork-calm-assistant-card-group-row"]);
  });

  it("draws no card while this device's switch is off", () => {
    const view = layout({ assistantCard: false });
    if (view.kind !== "calm") throw new Error("expected the calm view");
    expect(view.cards.size).toBe(0);
  });

  it("draws no card when no listed thread is the assistant", () => {
    const view = layout({ assistantCard: true, roles: ORCHESTRATOR_ONLY });
    if (view.kind !== "calm") throw new Error("expected the calm view");
    expect(view.cards.size).toBe(0);
  });

  it("hands the card to the assistant's row only, with its own row type", () => {
    const view = layout({ assistantCard: true });
    const seen: Array<{ key: string; card: unknown }> = [];
    const props = calmHomeListProps(view, (info: { item: ThreadListV2ListItem }, _group, card) => {
      seen.push({ key: info.item.key, card });
      return null;
    });
    for (const item of props.data ?? []) props.renderItem?.({ item });
    expect(seen.filter((entry) => entry.card !== null)).toEqual([
      { key: threadKey(assistant), card: { badge: null, threadKey: dismissalKey(assistant) } },
    ]);
    const card = props.data?.find((item) => item.key === threadKey(assistant));
    const other = props.data?.find((item) => item.key === threadKey(orchestrator));
    if (card === undefined || other === undefined) throw new Error("expected both role rows");
    expect(props.getItemType?.(card)).toBe("fork-calm-assistant-card");
    expect(props.getItemType?.(other)).not.toBe("fork-calm-assistant-card");
  });

  it("gives a card that also draws the group heading a row type of its own", () => {
    const props = calmHomeListProps(layout({ assistantCard: true, roles: ASSISTANT_ONLY }), render);
    const card = props.data?.[0];
    if (card === undefined) throw new Error("expected the assistant's row");
    expect(card.key).toBe(threadKey(assistant));
    expect(props.getItemType?.(card)).toBe("fork-calm-assistant-card-group-row");
  });

  it("redraws the assistant's row when the card comes or goes", () => {
    const on = calmHomeListProps(layout({ assistantCard: true }), render);
    const off = calmHomeListProps(layout({ assistantCard: false }), render);
    const find = (data: ReadonlyArray<ThreadListV2ListItem> | undefined) => {
      const item = data?.find((entry) => entry.key === threadKey(assistant));
      if (item === undefined) throw new Error("expected the assistant's row");
      return item;
    };
    expect(calmHomeItemsAreEqual(find(on.data), find(off.data))).toBe(false);
    expect(calmHomeItemsAreEqual(find(off.data), find(on.data))).toBe(false);
    const again = calmHomeListProps(layout({ assistantCard: true }), render);
    expect(calmHomeItemsAreEqual(find(on.data), find(again.data))).toBe(true);
  });
});

describe("the assistant card while its row is swiped away", () => {
  const key = `${environmentId}:${assistant.id}`;

  it("hides the frame when the row's dismissal starts, before the command runs", async () => {
    const hidden: boolean[] = [];
    const unregister = registerAssistantCardDismissal(key, (value) => hidden.push(value));
    try {
      const result = await withThreadDismissal(
        key,
        async () => {
          expect(hidden).toEqual([true]);
          return true;
        },
        Boolean,
      );
      expect(result).toBe(true);
      expect(hidden).toEqual([true]);
    } finally {
      unregister();
    }
  });

  it("shows the frame again when the archive or delete fails", async () => {
    const hidden: boolean[] = [];
    const unregister = registerAssistantCardDismissal(key, (value) => hidden.push(value));
    try {
      await withThreadDismissal(key, async () => false, Boolean);
      expect(hidden).toEqual([true, false]);
    } finally {
      unregister();
    }
  });

  it("leaves another thread's dismissal alone, and stops after unregistering", async () => {
    const hidden: boolean[] = [];
    const unregister = registerAssistantCardDismissal(key, (value) => hidden.push(value));
    await withThreadDismissal(`${environmentId}:${plainA.id}`, async () => true, Boolean);
    unregister();
    await withThreadDismissal(key, async () => true, Boolean);
    expect(hidden).toEqual([]);
  });
});

describe("the assistant card's badge", () => {
  const completedAt = "2026-06-01T10:00:00.000Z";
  const finished = (status: "completed" | "interrupted" = "completed") => ({
    runId: RunId.make("run-1"),
    status,
    requestedAt: completedAt,
    startedAt: completedAt,
    completedAt,
    assistantMessageId: null,
  });

  it("says nothing for a quiet thread", () => {
    expect(assistantCardBadge(thread("quiet"))).toBeNull();
  });

  it("says New reply for a finished reply the person has not opened since", () => {
    const unread = thread("unread", {
      latestRun: finished(),
      lastVisitedAt: "2026-06-01T09:00:00.000Z",
    });
    expect(assistantCardBadge(unread)).toBe("New reply");
  });

  it("says nothing once the person opened the thread after the reply", () => {
    const read = thread("read", {
      latestRun: finished(),
      lastVisitedAt: "2026-06-01T11:00:00.000Z",
    });
    expect(assistantCardBadge(read)).toBeNull();
  });

  it("says nothing for a run the person stopped", () => {
    const stopped = thread("stopped", {
      latestRun: finished("interrupted"),
      lastVisitedAt: "2026-06-01T09:00:00.000Z",
    });
    expect(assistantCardBadge(stopped)).toBeNull();
  });

  it("says Waiting on you for an approval or a question, before a new reply", () => {
    expect(assistantCardBadge(thread("approval", { hasPendingApprovals: true }))).toBe(
      "Waiting on you",
    );
    expect(
      assistantCardBadge(
        thread("question", {
          hasPendingUserInput: true,
          latestRun: finished(),
          lastVisitedAt: "2026-06-01T09:00:00.000Z",
        }),
      ),
    ).toBe("Waiting on you");
  });
});
