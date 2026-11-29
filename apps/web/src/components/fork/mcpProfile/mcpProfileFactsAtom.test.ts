// Fork (MCP profiles, fork issue 875): one read of the server's facts for a menu that is built
// once as it opens. A late, failed or missing answer is unknown, never "no picks, no marks".
import { EnvironmentRpcUnavailableError } from "@t3tools/client-runtime/rpc";
import { EnvironmentId } from "@t3tools/contracts";
import * as Option from "effect/Option";
import { AsyncResult, Atom, AtomRegistry } from "effect/reactivity";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

const state = vi.hoisted(() => ({
  queries: new Map<string, unknown>(),
  families: [] as Array<{ readonly label: string; readonly idleTtlMs?: number }>,
  registry: null as unknown,
}));

vi.mock("@t3tools/client-runtime/state/runtime", async () => {
  const { Atom: A, AsyncResult: R } = await import("effect/reactivity");
  return {
    createEnvironmentRpcQueryAtomFamily: (
      _runtime: unknown,
      options: { readonly label: string; readonly idleTtlMs?: number },
    ) => {
      state.families.push(options);
      return (key: unknown) => {
        const id = `${options.label} ${JSON.stringify(key)}`;
        if (!state.queries.has(id)) state.queries.set(id, A.make(R.initial(true)));
        return state.queries.get(id);
      };
    },
  };
});
vi.mock("../../../connection/runtime", () => ({ connectionAtomRuntime: {} }));
vi.mock("../../../rpc/atomRegistry", () => ({
  get appAtomRegistry() {
    return state.registry;
  },
}));

import { readMcpProfileFacts } from "./mcpProfileFactsAtom";

const environmentId = EnvironmentId.make("local");
const ANSWER = {
  starterPicks: { state: "answered", picks: [{ threadId: "child", profile: "narrow" }] },
  assistantMarks: { state: "answered", threadIds: [] },
};
const registry = () => state.registry as AtomRegistry.AtomRegistry;
const theQuery = () => [...state.queries.values()][0] as Atom.Writable<unknown>;

beforeEach(() => {
  vi.useFakeTimers();
  state.queries.clear();
  state.registry = AtomRegistry.make();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("one read of the MCP profile facts", () => {
  it("answers with the server's answer once it comes", async () => {
    const read = readMcpProfileFacts(environmentId, ["child", "parent"], 300);
    registry().set(theQuery(), AsyncResult.success(ANSWER));
    expect(await read).toEqual({ _tag: "Answered", answer: ANSWER });
  });

  it("an older server (the call fails): unknown", async () => {
    const read = readMcpProfileFacts(environmentId, ["child"], 300);
    registry().set(theQuery(), AsyncResult.fail(new Error("unknown method")));
    expect(await read).toMatchObject({
      _tag: "Unknown",
      message: "The server did not say which MCP profile it applies here (it may run an older T3).",
    });
  });

  it("no answer within the limit: unknown at the limit, not before", async () => {
    let settled: unknown;
    void readMcpProfileFacts(environmentId, ["child"], 300).then((facts) => (settled = facts));
    await vi.advanceTimersByTimeAsync(299);
    expect(settled).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toEqual({
      _tag: "Unknown",
      message:
        "The server did not answer in time, so the MCP profile it applies is not known here.",
    });
  });

  const LATE = {
    _tag: "Unknown",
    message: "The server did not answer in time, so the MCP profile it applies is not known here.",
  };

  it("a late answer is unknown, even while an earlier answer for the same threads is cached", async () => {
    let settled: unknown;
    void readMcpProfileFacts(environmentId, ["child"], 300).then((facts) => (settled = facts));
    // An earlier answer, refreshing: the server has not answered this read yet.
    registry().set(theQuery(), AsyncResult.success(ANSWER, { waiting: true }));
    await vi.advanceTimersByTimeAsync(300);
    expect(settled).toEqual(LATE);
  });

  it("a stale cached answer is not taken: the fresh one, or unknown at the limit", async () => {
    let settled: unknown;
    void readMcpProfileFacts(environmentId, ["child"], 300).then((facts) => (settled = facts));
    registry().set(theQuery(), AsyncResult.success(ANSWER, { timestamp: 0 }));
    await vi.advanceTimersByTimeAsync(300);
    expect(settled).toEqual(LATE);
  });

  it("a failed refresh is unknown, never the answer from before it", async () => {
    const read = readMcpProfileFacts(environmentId, ["child"], 300);
    registry().set(
      theQuery(),
      AsyncResult.fail(new Error("unknown method"), {
        previousSuccess: Option.some(AsyncResult.success(ANSWER)),
      }),
    );
    expect(await read).toMatchObject({ _tag: "Unknown" });
  });

  it("keeps its call a short while after the menu read, so the next open reuses a fresh answer", async () => {
    const read = readMcpProfileFacts(environmentId, ["child"], 300);
    const family = state.families.find((f) => (f.idleTtlMs ?? 0) > 0);
    expect(family?.idleTtlMs).toBeLessThanOrEqual(60_000);
    expect([...state.queries.keys()][0]!.startsWith(`${family!.label} `)).toBe(true);
    registry().set(theQuery(), AsyncResult.success(ANSWER));
    expect(await read).toMatchObject({ _tag: "Answered" });
  });

  it("an environment that is offline or not connected: unknown, for that reason", async () => {
    const read = readMcpProfileFacts(environmentId, ["child"], 300);
    registry().set(
      theQuery(),
      AsyncResult.fail(
        new EnvironmentRpcUnavailableError({
          environmentId,
          message: "Environment local is offline.",
        }),
      ),
    );
    expect(await read).toEqual({
      _tag: "Unknown",
      message:
        "The server cannot be reached now (offline or not connected), so the MCP profile it applies is not known here.",
    });
  });

  it("nothing to ask: no picks and no marks, without a call", async () => {
    expect(await readMcpProfileFacts(environmentId, [], 300)).toMatchObject({ _tag: "Answered" });
    expect(state.queries.size).toBe(0);
  });
});
