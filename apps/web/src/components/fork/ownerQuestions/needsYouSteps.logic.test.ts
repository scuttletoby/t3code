// What the "Waiting on you" page shows of the steps only a person at a machine can take.
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { describe, expect, it, vi } from "vite-plus/test";

import { doneNotSaved, needsYouStepsView } from "./needsYouSteps.logic";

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

it("shares reads, streams each machine and never restores a step from before Done", async () => {
  const desk = EnvironmentId.make("desk");
  const remote = EnvironmentId.make("remote");
  const slow = Promise.withResolvers<string[]>();
  const stale = Promise.withResolvers<string[]>();
  const replies = [Promise.resolve(["a", "b"]), stale.promise, Promise.resolve(["b", "c"])];
  const cache = ownerViewCache((id) => (id === remote ? slow.promise : replies.shift()!));
  const offline = cache.refresh(remote);
  await Promise.all([cache.refresh(desk), cache.refresh(desk)]);
  await cache.refresh(desk, 30000);
  expect(cache.getSnapshot().get(desk)).toEqual(["a", "b"]);
  expect(replies).toHaveLength(2);
  const old = cache.refresh(desk);
  cache.saved(desk, (ids) => ids.filter((id) => id !== "a"));
  expect(cache.getSnapshot().get(desk)).toEqual(["b"]);
  stale.resolve(["a", "b"]);
  await old;
  expect(cache.getSnapshot().get(desk)).toEqual(["b", "c"]);
  cache.reset();
  slow.resolve(["old"]);
  await offline;
  expect(cache.getSnapshot().size).toBe(0);
});

it("forgets a disconnected source and ignores its old replies even after reconnect", async () => {
  const id = EnvironmentId.make("desk");
  const stale = Promise.withResolvers<string>();
  const replies = [Promise.resolve("old"), stale.promise, Promise.resolve("new")];
  const cache = ownerViewCache(() => replies.shift()!);
  await cache.refresh(id);
  const connection = cache.connection(id);
  const old = cache.refresh(id);
  cache.retain([]);
  expect(cache.getSnapshot().has(id)).toBe(false);
  await cache.refresh(id, 30_000);
  expect(cache.connection(id)).not.toBe(connection);
  stale.resolve("stale");
  await old;
  expect(cache.getSnapshot().get(id)).toBe("new");
});

it("reports hung and throwing reads as unavailable and can read again", async () => {
  vi.useFakeTimers();
  try {
    const id = EnvironmentId.make("desk");
    const hung = Promise.withResolvers<string>();
    let aborted = false;
    let tries = 0;
    const cache = ownerViewCache((_id, { signal }) => {
      tries++;
      if (tries === 1) {
        signal.addEventListener("abort", () => {
          aborted = true;
        });
        return hung.promise;
      }
      if (tries === 2) throw new Error("offline");
      return Promise.resolve("new");
    });
    const first = cache.refresh(id);
    await vi.advanceTimersByTimeAsync(10_000);
    await first;
    expect(aborted).toBe(true);
    hung.reject(new Error("late rejection"));
    expect(cache.getSnapshot().get(id)).toBeNull();
    await cache.refresh(id);
    expect(cache.getSnapshot().get(id)).toBeNull();
    await cache.refresh(id);
    expect(cache.getSnapshot().get(id)).toBe("new");
  } finally {
    vi.useRealTimers();
  }
});
