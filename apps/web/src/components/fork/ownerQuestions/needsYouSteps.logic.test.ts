// What the "Waiting on you" page shows of the steps only a person at a machine can take.
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
import { describe, expect, it, vi } from "vite-plus/test";

import { doneSaved, needsYouStepsView } from "./needsYouSteps.logic";

const step = (id: string, threadTitle: string | null = "Build") => ({
  id,
  step: `Do ${id}`,
  why: "",
  threadId: ThreadId.make(`thread:${id}`),
  threadTitle,
  createdAt: 1,
});

describe("needsYouStepsView", () => {
  it("lists the steps whose asking thread is known, and says when some or all are not read", () => {
    const steps = [step("a"), step("b", null)];
    expect(needsYouStepsView({ state: "read", steps })).toEqual({
      rows: [step("a")],
      loading: false,
      unread: true,
    });
    expect(needsYouStepsView({ state: "read", steps: [] }).unread).toBe(false);
    expect(needsYouStepsView(undefined)).toEqual({ rows: [], loading: true, unread: false });
    for (const answer of [null, { state: "unreadable" as const, issue: "it is not JSON" }]) {
      expect(needsYouStepsView(answer)).toEqual({ rows: [], loading: false, unread: true });
    }
  });
});

it("takes a Done as saved when the step no longer waits", () => {
  const saved = (["done", "already", "unknown", "unreadable"] as const).map((state) =>
    doneSaved({ state }),
  );
  expect(saved).toEqual([true, true, true, false]);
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
