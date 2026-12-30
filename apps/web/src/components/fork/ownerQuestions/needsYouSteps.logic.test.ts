// What the "Waiting on you" page shows of the steps only a person at a machine can take.
import { ThreadId } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  doneNotSaved,
  initialNeedsYouStepsState,
  needsYouStepsView,
  stepDoneSaved,
  stepsReadArrived,
} from "./needsYouSteps.logic";

const step = (id: string, extra: { why?: string; threadTitle?: string | null } = {}) => ({
  id,
  step: `Do ${id}`,
  why: extra.why ?? "",
  threadId: ThreadId.make(`thread:${id}`),
  threadTitle: extra.threadTitle === undefined ? "Build" : extra.threadTitle,
  createdAt: 1,
});

describe("needsYouStepsView", () => {
  it("shows nothing while loading", () => {
    expect(needsYouStepsView({ type: "loading" }, "Desk")).toEqual({
      rows: [],
      problem: null,
      nothingWaits: false,
    });
  });

  it("gives each open step a row naming the machine, with why and the asking thread", () => {
    const view = needsYouStepsView(
      {
        type: "loaded",
        answer: {
          state: "read",
          steps: [
            step("a", { why: "Screen capture needs it", threadTitle: "Build" }),
            step("b", { why: "It asked for a key!" }),
            step("c", { threadTitle: null }),
          ],
        },
      },
      "Desk",
    );
    expect(view.problem).toContain("Some steps at Desk are hidden");
    expect(view.rows).toEqual([
      {
        id: "a",
        threadId: "thread:a",
        title: "Needs you at Desk",
        step: "Do a",
        detail: 'Screen capture needs it. Asked by the thread "Build".',
      },
      {
        id: "b",
        threadId: "thread:b",
        title: "Needs you at Desk",
        step: "Do b",
        detail: 'It asked for a key! Asked by the thread "Build".',
      },
    ]);
  });

  it("hides a step pressed Done here until the next read", () => {
    const view = needsYouStepsView(
      { type: "loaded", answer: { state: "read", steps: [step("a"), step("b")] } },
      "Desk",
      new Set(["a"]),
    );
    expect(view.rows.map((row) => row.id)).toEqual(["b"]);
  });

  it("names a failed read and an unreadable file, never showing them as nothing waiting", () => {
    expect(needsYouStepsView({ type: "loaded", answer: null }, "Desk").problem).toContain(
      "Could not read the steps that need you at Desk",
    );
    expect(
      needsYouStepsView(
        { type: "loaded", answer: { state: "unreadable", issue: "it is not JSON" } },
        "Desk",
      ).problem,
    ).toBe("The steps that need you at Desk cannot be read: it is not JSON.");
  });
});

describe("nothingWaits", () => {
  it("is true only when the steps were read and none is open", () => {
    const read = (steps: ReadonlyArray<ReturnType<typeof step>>) =>
      needsYouStepsView({ type: "loaded", answer: { state: "read", steps } }, "Desk");
    expect(read([]).nothingWaits).toBe(true);
    expect(read([step("a")]).nothingWaits).toBe(false);
    expect(read([step("a", { threadTitle: null })]).nothingWaits).toBe(false);
    // Loading, a failed read and an unreadable file are not known to be empty.
    expect(needsYouStepsView({ type: "loading" }, "Desk").nothingWaits).toBe(false);
    expect(needsYouStepsView({ type: "loaded", answer: null }, "Desk").nothingWaits).toBe(false);
    expect(
      needsYouStepsView(
        { type: "loaded", answer: { state: "unreadable", issue: "it is not JSON" } },
        "Desk",
      ).nothingWaits,
    ).toBe(false);
  });
});

describe("doneNotSaved", () => {
  it("is null when the step no longer waits", () => {
    expect(doneNotSaved({ state: "done" })).toBeNull();
    expect(doneNotSaved({ state: "already" })).toBeNull();
    expect(doneNotSaved({ state: "unknown" })).toBeNull();
  });

  it("names a Done the server could not write", () => {
    expect(doneNotSaved({ state: "unreadable" })).toBe(
      "that machine could not read or write its steps file",
    );
  });
});

describe("stepsReadArrived", () => {
  const listing = (...ids: string[]) =>
    ({ state: "read", steps: ids.map((id) => step(id)) }) as const;
  const shown = (state: ReturnType<typeof stepsReadArrived>) =>
    needsYouStepsView(state.load, "Desk", new Set(state.doneHere.keys())).rows.map((r) => r.id);

  it("keeps a step pressed Done hidden when a read started before the Done lands late", () => {
    // Read 1 starts, then Done on "a" is saved (ticket 2), then read 1 lands with "a" still open.
    let state = stepsReadArrived(initialNeedsYouStepsState, 0, listing("a", "b"));
    state = stepDoneSaved(state, "a", 2);
    state = stepsReadArrived(state, 1, listing("a", "b"));
    expect(shown(state)).toEqual(["b"]);
    // A read that started after the Done is the truth again.
    state = stepsReadArrived(state, 3, listing("b"));
    expect(shown(state)).toEqual(["b"]);
    expect(state.doneHere.size).toBe(0);
  });

  it("ignores a read older than the one shown", () => {
    let state = stepsReadArrived(initialNeedsYouStepsState, 5, listing("b"));
    state = stepsReadArrived(state, 4, listing("a", "b"));
    expect(shown(state)).toEqual(["b"]);
  });
});
