import { describe, expect, it } from "vite-plus/test";

import {
  applyHostAskReply,
  EMPTY_HOST_ASK_STORE,
  endHostAskTasks,
  grantedRoots,
  HOST_ASK_TIMEOUT_MS,
  HOST_ASK_WINDOW_MS,
  type HostAskItem,
  type HostAskPlan,
  type HostAskStore,
  type HostAsker,
  planHostAsk,
  readHostAskStore,
} from "./hostAsk.ts";

const CONFIG: HostAskItem = { root: "/home/me/.config/app", area: "profile-config" };
const OTHER: HostAskItem = { root: "/home/you", area: "other-user" };
const T1: HostAsker = { taskId: "t1", projectId: "p1" };
const T2: HostAsker = { taskId: "t2", projectId: "p1" };
const T3_OTHER_PROJECT: HostAsker = { taskId: "t3", projectId: "p2" };
const MIN = 60_000;

let nonce = 0;
const plan = (
  store: HostAskStore,
  asker: HostAsker,
  items: ReadonlyArray<HostAskItem>,
  now: number,
) =>
  planHostAsk(store, { asker, items, reason: "to read the app's settings" }, `ask-${++nonce}`, now);
const dialog = (result: HostAskPlan) => {
  if (result.kind !== "dialog") throw new Error(`expected a dialog, got ${JSON.stringify(result)}`);
  return result;
};
/** Asks and answers in one go: `allow` maps a root to its scope; every other shown item is denied. */
const answer = (
  store: HostAskStore,
  asker: HostAsker,
  items: ReadonlyArray<HostAskItem>,
  allow: Record<string, "task" | "project" | "always">,
  now: number,
) => {
  const opened = dialog(plan(store, asker, items, now));
  const applied = applyHostAskReply(
    opened.store,
    {
      askId: opened.ask.id,
      allow: Object.entries(allow).map(([root, scope]) => ({ root, scope })),
    },
    now,
  );
  if (!applied.ok) throw new Error(applied.reason);
  return applied.store;
};
/** Opens a dialog and denies it, then forgets the deny, so only the ask count is left. */
const askAndForget = (store: HostAskStore, asker: HostAsker, now: number) => {
  const opened = dialog(plan(store, asker, [CONFIG], now));
  return {
    ...applyHostAskReply(opened.store, { askId: opened.ask.id, deny: true }, now).store,
    answers: [],
  };
};

describe("hostAsk: remembered answers", () => {
  it("an allow holds in its scope only, and the policy's granted list follows it", () => {
    const task = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG], { [CONFIG.root]: "task" }, 0);
    expect(grantedRoots(task, T1)).toEqual([CONFIG.root]);
    expect(grantedRoots(task, T2)).toEqual([]);
    expect(plan(task, T1, [CONFIG], MIN).kind).toBe("allowed");

    const project = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG], { [CONFIG.root]: "project" }, 0);
    expect(grantedRoots(project, T2)).toEqual([CONFIG.root]);
    expect(grantedRoots(project, T3_OTHER_PROJECT)).toEqual([]);

    const always = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG], { [CONFIG.root]: "always" }, 0);
    expect(grantedRoots(always, T3_OTHER_PROJECT)).toEqual([CONFIG.root]);
  });

  it("a dialog shows only what is not yet allowed, each item with its §4.2 default scope", () => {
    const store = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG], { [CONFIG.root]: "project" }, 0);
    const opened = dialog(plan(store, T2, [CONFIG, OTHER, OTHER], MIN));
    expect(opened.alreadyAllowed).toEqual([CONFIG.root]);
    expect(opened.ask.items).toEqual([{ ...OTHER, defaultScope: "task" }]);
    expect(dialog(plan(EMPTY_HOST_ASK_STORE, T1, [CONFIG], 0)).ask.items[0]?.defaultScope).toBe(
      "project",
    );
  });

  it("a task's end and a pause end its task grants; project and always grants stay", () => {
    let store = answer(
      EMPTY_HOST_ASK_STORE,
      T1,
      [CONFIG, OTHER],
      { [CONFIG.root]: "always", [OTHER.root]: "task" },
      0,
    );
    store = answer(store, T2, [OTHER], { [OTHER.root]: "task" }, MIN);
    const ended = endHostAskTasks(store, { taskId: "t1" }, 2 * MIN);
    expect(grantedRoots(ended, T1)).toEqual([CONFIG.root]);
    expect(new Set(grantedRoots(ended, T2))).toEqual(new Set([OTHER.root, CONFIG.root]));
    const paused = endHostAskTasks(store, "pause", 2 * MIN);
    expect(grantedRoots(paused, T2)).toEqual([CONFIG.root]);
  });
});

describe("hostAsk: not worn down (§4.2, §16 r7)", () => {
  it("a denied item is not shown again in its task, and another task's ask of only it is dropped for 10 minutes", () => {
    const denied = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG, OTHER], { [OTHER.root]: "task" }, 0);
    expect(grantedRoots(denied, T1)).toEqual([OTHER.root]);

    const again = plan(denied, T1, [CONFIG], 60 * MIN);
    expect(again).toMatchObject({ kind: "refused", why: "denied" });
    const mixed = dialog(
      plan(
        denied,
        T1,
        [CONFIG, { root: "/home/me/.local/share/app", area: "profile-config" }],
        MIN,
      ),
    );
    expect(mixed.deniedInTask).toEqual([CONFIG.root]);
    expect(mixed.ask.items.map((item) => item.root)).toEqual(["/home/me/.local/share/app"]);

    expect(plan(denied, T2, [CONFIG], HOST_ASK_WINDOW_MS - 1)).toMatchObject({
      kind: "refused",
      why: "recently-denied",
    });
    expect(plan(denied, T2, [CONFIG], HOST_ASK_WINDOW_MS).kind).toBe("dialog");
  });

  it("an ask unanswered for 2 minutes is denied for that call only: the next ask shows the item again", () => {
    const opened = dialog(plan(EMPTY_HOST_ASK_STORE, T1, [CONFIG], 0));
    expect(plan(opened.store, T2, [OTHER], HOST_ASK_TIMEOUT_MS - 1)).toMatchObject({
      kind: "refused",
      why: "busy",
    });
    const late = applyHostAskReply(
      opened.store,
      { askId: opened.ask.id, allow: [{ root: CONFIG.root, scope: "always" }] },
      HOST_ASK_TIMEOUT_MS,
    );
    expect(late).toMatchObject({ ok: false, why: "expired" });
    expect(late.store.open).toBeNull();
    expect(grantedRoots(late.store, T1)).toEqual([]);
    const next = dialog(plan(late.store, T1, [CONFIG], HOST_ASK_TIMEOUT_MS));
    expect(next.ask.items.map((item) => item.root)).toEqual([CONFIG.root]);
    expect(next.ask.earlierAsks).toBe(1);
  });

  it("a task's fourth dialog in 10 minutes, or the seventh across tasks, is too many", () => {
    let store = EMPTY_HOST_ASK_STORE;
    for (let i = 0; i < 3; i++) store = askAndForget(store, T1, i);
    const tooMany = plan(store, T1, [CONFIG], 3);
    expect(tooMany).toMatchObject({ kind: "refused", why: "too-many" });
    expect(tooMany.store).toBe(store);
    expect(plan(store, T2, [CONFIG], 3).kind).toBe("dialog");
    expect(plan(store, T1, [CONFIG], HOST_ASK_WINDOW_MS).kind).toBe("dialog");

    let across = EMPTY_HOST_ASK_STORE;
    for (let i = 0; i < 6; i++)
      across = askAndForget(across, { taskId: `t-${i}`, projectId: "p1" }, i);
    expect(plan(across, { taskId: "t-new", projectId: "p1" }, [CONFIG], 7)).toMatchObject({
      kind: "refused",
      why: "too-many",
    });
  });
});

describe("hostAsk: fail closed", () => {
  it("an answer that does not fit the open ask changes nothing; unticked items are denied", () => {
    const opened = dialog(plan(EMPTY_HOST_ASK_STORE, T1, [CONFIG, OTHER], 0));
    for (const reply of [
      { askId: "someone-else", deny: true as const },
      { askId: opened.ask.id, allow: [{ root: "/etc", scope: "always" as const }] },
      { askId: opened.ask.id, allow: [{ root: CONFIG.root, scope: "forever" as never }] },
    ]) {
      const result = applyHostAskReply(opened.store, reply, 1);
      expect(result.ok).toBe(false);
      expect(result.store).toBe(opened.store);
    }
    const applied = applyHostAskReply(
      opened.store,
      { askId: opened.ask.id, allow: [{ root: OTHER.root, scope: "task" }] },
      1,
    );
    expect(applied).toMatchObject({ ok: true, allowed: [OTHER.root] });
    expect(plan(applied.store, T1, [CONFIG], 2)).toMatchObject({ kind: "refused", why: "denied" });
  });

  it("a malformed store reads as nothing allowed and nothing open; a well-formed one round-trips", () => {
    const store = answer(EMPTY_HOST_ASK_STORE, T1, [CONFIG], { [CONFIG.root]: "always" }, 0);
    const opened = dialog(plan(store, T1, [OTHER], 1)).store;
    expect(readHostAskStore(JSON.parse(JSON.stringify(opened)))).toEqual(opened);
    for (const bad of [
      null,
      { answers: [{ ...opened.answers[0], scope: "forever" }], asked: [], open: null },
      { answers: opened.answers, asked: [], open: { ...opened.open, items: [] } },
      { answers: opened.answers },
    ]) {
      const read = readHostAskStore(bad);
      expect(grantedRoots(read, T1)).toEqual([]);
      expect(read.open).toBeNull();
    }
  });
});
