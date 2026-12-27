// The owner answers a task's secret or link card in the parent thread: which cards
// can be answered here, on which machine and thread, and which of the task's items is the card?
import type { ThreadStructureVisibleTurnItem } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { MirrorEntry } from "@t3tools/contracts/settings";
import { describe, expect, it } from "vite-plus/test";

import { answerCardItem, answerHere } from "./promptMirrorAnswer.logic";

const PARENT = { environmentId: "env-a", threadId: "thread-parent" } as unknown as ScopedThreadRef;
const connected = (...ids: string[]) => ids as unknown as ReadonlyArray<EnvironmentId>;

const entry = (patch: Partial<Record<keyof MirrorEntry, unknown>> = {}): MirrorEntry =>
  ({
    taskId: "task-1",
    task: "fix the login test",
    machine: null,
    childThreadId: "thread-child",
    promptId: "s-1",
    kind: "secret",
    label: "GitHub token",
    status: "open",
    reason: null,
    ...patch,
  }) as MirrorEntry;

const BUILD_BOX = { environmentId: "env-b", label: "Build box" };

describe("answerHere", () => {
  it("a secret card of a task on this thread's machine is answered in the task's thread there", () => {
    expect(answerHere(entry(), PARENT, connected("env-a"))).toEqual({
      threadRef: { environmentId: "env-a", threadId: "thread-child" },
      kind: "secret",
      promptId: "s-1",
    });
  });

  it("a card on a linked machine this app is connected to is answered on that machine", () => {
    expect(
      answerHere(
        entry({ machine: BUILD_BOX, kind: "pairing", promptId: "p-1" }),
        PARENT,
        connected("env-a", "env-b"),
      ),
    ).toEqual({
      threadRef: { environmentId: "env-b", threadId: "thread-child" },
      kind: "pairing",
      promptId: "p-1",
    });
  });

  it("a card on a machine this app is not connected to is not answered here", () => {
    expect(answerHere(entry({ machine: BUILD_BOX }), PARENT, connected("env-a"))).toBeNull();
    expect(answerHere(entry(), PARENT, connected())).toBeNull();
  });

  it("a thread's own question or approval (an index card) is answered here; offline, not", () => {
    const all = connected("env-a", "env-b");
    const indexed = (patch: Partial<Record<keyof MirrorEntry, unknown>>) =>
      entry({ taskId: null, task: "launched work", ...patch });
    expect(answerHere(indexed({ kind: "approval", promptId: "a-1" }), PARENT, all)).toEqual({
      threadRef: { environmentId: "env-a", threadId: "thread-child" },
      kind: "approval",
      promptId: "a-1",
    });
    expect(
      answerHere(indexed({ kind: "question", promptId: "q-1", machine: BUILD_BOX }), PARENT, all),
    ).toEqual({
      threadRef: { environmentId: "env-b", threadId: "thread-child" },
      kind: "question",
      promptId: "q-1",
    });
    expect(answerHere(indexed({ kind: "secret", status: "offline" }), PARENT, all)).toBeNull();
    expect(
      answerHere(indexed({ kind: "approval", machine: BUILD_BOX }), PARENT, connected("env-a")),
    ).toBeNull();
  });

  it("a task's questions, approvals, unknown cards and cards with no id are not answered here", () => {
    const all = connected("env-a", "env-b");
    expect(answerHere(entry({ kind: "question" }), PARENT, all)).toBeNull();
    expect(answerHere(entry({ kind: "approval" }), PARENT, all)).toBeNull();
    expect(
      answerHere(entry({ status: "unknown", kind: null, reason: "unreachable" }), PARENT, all),
    ).toBeNull();
    expect(answerHere(entry({ promptId: null }), PARENT, all)).toBeNull();
  });
});

const visible = (item: Record<string, unknown>, visibility = "local") =>
  ({
    position: 0,
    visibility,
    sourceThreadId: "thread-child",
    sourceItemId: item.id,
    item,
  }) as unknown as ThreadStructureVisibleTurnItem;

describe("answerCardItem", () => {
  const secret = visible({ id: "s-1", type: "secret_request", secretStatus: "pending" });
  const link = visible({ id: "p-1", type: "link_request", linkStatus: "pending" });
  const other = visible({ id: "s-1", type: "user_message" });

  it("finds the task's own card by its id and kind", () => {
    expect(answerCardItem([other, link, secret], "secret", "s-1")).toBe(secret);
    expect(answerCardItem([other, secret, link], "pairing", "p-1")).toBe(link);
  });

  it("an item with the id but another kind is not the card", () => {
    expect(answerCardItem([other], "secret", "s-1")).toBeNull();
    expect(answerCardItem([secret], "pairing", "s-1")).toBeNull();
  });

  it("an answered card is still found, so it shows its outcome", () => {
    const saved = visible({ id: "s-1", type: "secret_request", secretStatus: "saved" });
    expect(answerCardItem([saved], "secret", "s-1")).toBe(saved);
  });

  it("a card not in the thread as loaded is not found", () => {
    expect(answerCardItem([], "secret", "s-1")).toBeNull();
  });
});
