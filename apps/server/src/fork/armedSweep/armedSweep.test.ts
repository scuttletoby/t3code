/**
 * Fork (issue 880): the armed PR sweep against a fake world: once per head and reason, joined,
 * handed over, or left to the slot filler; run twice, stopped half-way, old/newer/bad/empty state; dry sends nothing; one
 * GitHub request per sweep.
 */
import { describe, expect, it } from "@effect/vitest";
import {
  type ArmedSweepSettings,
  DEFAULT_ARMED_SWEEP_SETTINGS,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import {
  type ArmedLink,
  type ArmedThread,
  type ArmedWake,
  ArmedWorldError,
  type ArmedWorld,
  makeSweep,
} from "./armedSweep.ts";
import { noteStepsAsked } from "./armedRows.ts";
import { readState, STATE_VERSION } from "./armedState.ts";

const MIN = 60_000;
const T0 = 10_000 * MIN;
const HEAD = "a".repeat(40);
const PROJECT = ProjectId.make("project-1");
const OWNER = ThreadId.make("thread-owner");
const ORCHESTRATOR = ThreadId.make("thread-orchestrator");
const CHILD = ThreadId.make("thread-child");

const on: ArmedSweepSettings = { ...DEFAULT_ARMED_SWEEP_SETTINGS, mode: "on" };

interface FakePull {
  readonly number: number;
  /** acme/app unless set. */
  readonly repository?: string;
  /** The signed-in gh account ("me") unless set. */
  readonly author?: string;
  readonly state?: "OPEN" | "CLOSED";
  readonly merged?: boolean;
  readonly armed?: boolean;
  readonly head?: string;
  readonly mergeable?: "MERGEABLE" | "CONFLICTING" | "UNKNOWN";
  readonly labels?: ReadonlyArray<string>;
  /** Check runs: conclusion, or null while running. */
  readonly checks?: ReadonlyArray<{
    name: string;
    conclusion: string | null;
    completedAt?: number;
  }>;
}

const repositoryOf = (pull: FakePull) => pull.repository ?? "acme/app";
const idOf = (pull: FakePull) =>
  repositoryOf(pull) === "acme/app"
    ? `PR_${pull.number}`
    : `PR_${repositoryOf(pull)}#${pull.number}`;

const nodeOf = (pull: FakePull) => ({
  id: idOf(pull),
  number: pull.number,
  url: `https://github.com/${repositoryOf(pull)}/pull/${pull.number}`,
  title: `Change ${pull.number}`,
  state: pull.state ?? "OPEN",
  merged: pull.merged ?? false,
  headRefOid: pull.head ?? HEAD,
  mergeable: pull.mergeable ?? "MERGEABLE",
  repository: { nameWithOwner: repositoryOf(pull) },
  autoMergeRequest: pull.armed === false ? null : { enabledAt: "2026-11-27T00:00:00Z" },
  labels: {
    totalCount: pull.labels?.length ?? 0,
    nodes: (pull.labels ?? []).map((name) => ({ name })),
  },
  commits: {
    nodes: [
      {
        commit: {
          statusCheckRollup: {
            contexts: {
              nodes: (pull.checks ?? [{ name: "test", conclusion: "SUCCESS" }]).map((check) => ({
                __typename: "CheckRun",
                name: check.name,
                status: check.conclusion === null ? "IN_PROGRESS" : "COMPLETED",
                conclusion: check.conclusion,
                completedAt:
                  check.conclusion === null
                    ? null
                    : DateTime.formatIso(DateTime.makeUnsafe(check.completedAt ?? T0 - 60 * MIN)),
              })),
            },
          },
        },
      },
    ],
  },
});

const red = (number: number, extra: Partial<FakePull> = {}): FakePull => ({
  number,
  checks: [{ name: "test", conclusion: "FAILURE" }],
  ...extra,
});

interface World {
  readonly world: ArmedWorld;
  /** Open pull requests the search returns. */
  open: ReadonlyArray<FakePull>;
  /** What `nodes(ids:)` returns for a followed id that is no longer open. */
  byId: Record<string, FakePull>;
  links: ReadonlyArray<ArmedLink>;
  threads: Record<string, ArmedThread>;
  orchestrator: ThreadId | null;
  state: string | null;
  readonly sent: Array<ArmedWake>;
  readonly requests: Array<string>;
  readonly logs: Array<string>;
  /** The engine's receipts: a rejected id is answered with its rejection on every later try. */
  readonly receipts: Map<string, "accepted" | "rejected">;
  /** `reject`: the engine rejects the dispatch (its receipt says so). */
  sendResult: "sent" | "retry" | "fail" | "die" | "reject";
  /** Repositories the sweep is given besides the links'. */
  repositories: ReadonlyArray<string>;
  graphqlFails: boolean;
  writes: number;
}

const makeWorld = (): World => {
  const w: World = {
    open: [],
    byId: {},
    links: [{ repository: "acme/app", number: 1, threadId: OWNER, projectId: PROJECT }],
    threads: {
      [OWNER]: { threadId: OWNER, projectId: PROJECT, parentThreadId: null, gone: false },
      [ORCHESTRATOR]: {
        threadId: ORCHESTRATOR,
        projectId: PROJECT,
        parentThreadId: null,
        gone: false,
      },
      [CHILD]: { threadId: CHILD, projectId: PROJECT, parentThreadId: OWNER, gone: false },
    },
    orchestrator: ORCHESTRATOR,
    state: null,
    sent: [],
    requests: [],
    logs: [],
    receipts: new Map(),
    sendResult: "sent",
    repositories: ["acme/app"],
    graphqlFails: false,
    writes: 0,
    world: undefined as never,
  };
  (w as { world: ArmedWorld }).world = {
    sources: () =>
      Effect.sync(() => ({
        repositories: w.repositories.map((repository) => ({ repository, projectId: PROJECT })),
        links: w.links,
      })),
    graphql: (document) =>
      Effect.suspend(() => {
        w.requests.push(document);
        if (w.graphqlFails) return Effect.fail(new ArmedWorldError({ message: "rate limited" }));
        // GitHub's search, as the sweep uses it: `repo:` and `author:@me`, 50 a page.
        const data: Record<string, unknown> = {};
        const search =
          /(s\d+): search\(type: ISSUE, first: (\d+), query: ("(?:[^"\\]|\\.)*")(?:, after: ("(?:[^"\\]|\\.)*"))?\)/g;
        for (const match of document.matchAll(search)) {
          const query = JSON.parse(match[3]!) as string;
          const first = Number(match[2]);
          const start = match[4] === undefined ? 0 : Number(JSON.parse(match[4]));
          const repos = [...query.matchAll(/repo:(\S+)/g)].map((found) => found[1]!);
          const mine = query.includes("author:@me");
          const hits = w.open.filter(
            (pull) =>
              repos.includes(repositoryOf(pull)) && (!mine || (pull.author ?? "me") === "me"),
          );
          const page = hits.slice(start, start + first);
          data[match[1]!] = {
            pageInfo: {
              hasNextPage: start + first < hits.length,
              endCursor: String(start + first),
            },
            nodes: page.map(nodeOf),
          };
        }
        const ids = /nodes\(ids: (\[[^\]]*\])\)/.exec(document);
        if (ids !== null) {
          data.followed = (JSON.parse(ids[1]!) as string[]).map((id) => {
            const pull = w.open.find((open) => idOf(open) === id) ?? w.byId[id];
            return pull === undefined ? null : nodeOf(pull);
          });
        }
        return Effect.succeed({ data });
      }),
    thread: (threadId) => Effect.sync(() => w.threads[threadId] ?? null),
    fallback: () => Effect.sync(() => w.orchestrator),
    send: (wake) =>
      Effect.suspend(() => {
        if (w.sendResult === "die") return Effect.die("server stopped");
        if (w.sendResult === "fail")
          return Effect.fail(new ArmedWorldError({ message: "send failed" }));
        // The engine answers an id it rejected once with that rejection, every time.
        if (w.receipts.get(wake.commandId) === "rejected" || w.sendResult === "reject") {
          w.receipts.set(wake.commandId, "rejected");
          return Effect.fail(new ArmedWorldError({ message: "rejected" }));
        }
        if (w.sendResult === "sent") {
          w.sent.push(wake);
          w.receipts.set(wake.commandId, "accepted");
        }
        return Effect.succeed(w.sendResult);
      }),
    receipt: (commandId) => Effect.sync(() => w.receipts.get(commandId) ?? "none"),
    readState: Effect.sync(() => w.state),
    writeState: (text) =>
      Effect.sync(() => {
        w.writes++;
        w.state = text;
      }),
    log: (message) => Effect.sync(() => void w.logs.push(message)),
  };
  return w;
};

const sweepAt = (w: World, nowMs: number, settings: ArmedSweepSettings = on) =>
  makeSweep(w.world).sweep(settings, nowMs);

const stateOf = (w: World) => {
  const read = readState(w.state);
  if (read.type !== "ok") throw new Error(`state not ok: ${read.type}`);
  return read.state;
};

describe("ArmedSweep", () => {
  it.effect("off: reads and sends nothing", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [red(1)];
      expect(yield* sweepAt(w, T0, DEFAULT_ARMED_SWEEP_SETTINGS)).toBeNull();
      expect(w.requests).toHaveLength(0);
      expect(w.writes).toBe(0);
    }),
  );

  it.effect("a red linked pull request wakes its thread once; a second sweep sends nothing", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [red(1)];
      const first = yield* sweepAt(w, T0);
      expect(w.sent).toHaveLength(1);
      expect(w.sent[0]!.threadId).toBe(OWNER);
      expect(w.sent[0]!.text).toContain("acme/app#1");
      expect(w.sent[0]!.text).toContain("red, failing: test");
      expect(first?.pullRequests).toMatchObject([{ state: "red", wake: "sent", threadId: OWNER }]);
      const second = yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.sent).toHaveLength(1);
      expect(second?.pullRequests).toMatchObject([{ state: "red", wake: "sent" }]);
      expect(stateOf(w).pending).toEqual([]);
    }),
  );

  it.effect("asks GitHub once per sweep, the followed pull requests in the same request", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [red(1)];
      yield* sweepAt(w, T0);
      expect(w.requests).toHaveLength(1);
      expect(w.requests[0]).not.toContain("followed:");
      yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.requests).toHaveLength(2);
      expect(w.requests[1]).toContain('followed: nodes(ids: ["PR_1"])');
    }),
  );

  it.effect("dry: lists and logs, sends nothing, marks nothing sent; on then sends it", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [red(1)];
      const dry = yield* sweepAt(w, T0, { ...on, mode: "dry" });
      expect(w.sent).toHaveLength(0);
      expect(dry?.pullRequests).toMatchObject([{ state: "red", wake: "would-send" }]);
      expect(w.logs.some((line) => line.includes("would wake"))).toBe(true);
      expect(stateOf(w).sent).toEqual({});
      expect(Object.keys(stateOf(w).tracked)).toEqual(["PR_1"]);
      yield* sweepAt(w, T0 + 5 * MIN, { ...on, mode: "dry" });
      expect(w.sent).toHaveLength(0);
      yield* sweepAt(w, T0 + 10 * MIN);
      expect(w.sent).toHaveLength(1);
    }),
  );

  it.effect("joins every wake of one thread into one message", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.links = [
        { repository: "acme/app", number: 1, threadId: OWNER, projectId: PROJECT },
        { repository: "acme/app", number: 2, threadId: OWNER, projectId: PROJECT },
      ];
      w.open = [red(1), { number: 2, mergeable: "CONFLICTING" }];
      yield* sweepAt(w, T0);
      expect(w.sent).toHaveLength(1);
      expect(w.sent[0]!.text).toContain("acme/app#1");
      expect(w.sent[0]!.text).toContain("acme/app#2");
      expect(w.sent[0]!.summary).toBe("2 armed pull requests cannot merge by themselves");
    }),
  );

  it.effect("the writer is woken: a delegated child's link wins over its parent's", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      // The parent thread is updated last, so its link is listed first.
      w.links = [
        { repository: "acme/app", number: 1, threadId: OWNER, projectId: PROJECT },
        { repository: "acme/app", number: 1, threadId: CHILD, projectId: PROJECT },
      ];
      w.open = [red(1)];
      yield* sweepAt(w, T0);
      expect(w.sent.map((wake) => wake.threadId)).toEqual([CHILD]);
    }),
  );

  it.effect("the merge conveyor's blocked label wakes the writer once, auto-merge on or not", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.links = [{ repository: "acme/app", number: 1, threadId: CHILD, projectId: PROJECT }];
      w.open = [{ number: 1, armed: false, labels: ["fork:merge-blocked"] }];
      const first = yield* sweepAt(w, T0);
      expect(w.sent.map((wake) => wake.threadId)).toEqual([CHILD]);
      expect(w.sent[0]!.text).toContain("blocked, labelled fork:merge-blocked");
      expect(first?.pullRequests).toMatchObject([{ state: "blocked", wake: "sent" }]);
      yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.sent).toHaveLength(1);
    }),
  );

  it.effect(
    "a blocked head whose writer is archived is the slot filler's: no orchestrator wake",
    () =>
      Effect.gen(function* () {
        const w = makeWorld();
        const repository = "acme/filler";
        w.threads = {
          ...w.threads,
          [CHILD]: { ...w.threads[OWNER]!, threadId: CHILD, gone: true },
        };
        w.links = [{ repository, number: 1, threadId: CHILD, projectId: PROJECT }];
        w.open = [{ number: 1, repository, armed: false, labels: ["fork:merge-blocked"] }];
        noteStepsAsked(repository, T0 - MIN);
        const report = yield* sweepAt(w, T0);
        expect(w.sent).toHaveLength(0);
        expect(report?.pullRequests).toMatchObject([
          { state: "blocked", wake: "none", writer: false },
        ]);
        expect(report?.pullRequests[0]!.detail).toContain(
          "the slot filler's rebase writer answers it",
        );
      }),
  );

  it.effect("an archived owner hands over to the project's orchestrator", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.threads = { ...w.threads, [OWNER]: { ...w.threads[OWNER]!, gone: true } };
      w.open = [red(1)];
      yield* sweepAt(w, T0);
      expect(w.sent.map((wake) => wake.threadId)).toEqual([ORCHESTRATOR]);
      expect(w.sent[0]!.text).toContain("its thread is archived");
    }),
  );

  it.effect(
    "unlinked armed pull requests: ignored by scope linked, the orchestrator's with all",
    () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.links = [];
        w.open = [red(5)];
        const linked = yield* sweepAt(w, T0);
        expect(w.sent).toHaveLength(0);
        expect(linked?.pullRequests).toEqual([]);
        expect(stateOf(w).tracked).toEqual({});
        yield* sweepAt(w, T0 + 5 * MIN, { ...on, scope: "all" });
        expect(w.sent.map((wake) => wake.threadId)).toEqual([ORCHESTRATOR]);
        expect(w.sent[0]!.text).toContain("no thread links it");
      }),
  );

  it.effect("no thread to send to: listed as no-thread, sent once one is set", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.links = [];
      w.orchestrator = null;
      w.open = [red(5)];
      const first = yield* sweepAt(w, T0, { ...on, scope: "all" });
      expect(first?.pullRequests).toMatchObject([{ wake: "no-thread", threadId: null }]);
      w.orchestrator = ORCHESTRATOR;
      yield* sweepAt(w, T0 + 5 * MIN, { ...on, scope: "all" });
      expect(w.sent).toHaveLength(1);
    }),
  );

  it.effect("caps the wakes of one head; a new head wakes again", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      const settings = { ...on, maxWakesPerHead: 1 };
      w.open = [{ number: 1, checks: [{ name: "test", conclusion: null }] }];
      yield* sweepAt(w, T0, settings);
      yield* sweepAt(w, T0 + 30 * MIN, settings);
      expect(w.sent.map((wake) => wake.text.includes("stalled"))).toEqual([true]);
      w.open = [red(1)];
      const capped = yield* sweepAt(w, T0 + 60 * MIN, settings);
      expect(w.sent).toHaveLength(1);
      expect(capped?.pullRequests).toMatchObject([{ state: "red", wake: "capped" }]);
      // Still followed: the capped head stays in its push history (the loop check's count).
      expect(stateOf(w).tracked.PR_1?.pushes).toEqual([
        { head: HEAD, result: "red", failures: ["test"] },
      ]);
      w.open = [red(1, { head: "b".repeat(40) })];
      yield* sweepAt(w, T0 + 90 * MIN, settings);
      expect(w.sent).toHaveLength(2);
    }),
  );

  it.effect("closed while followed: one closed wake, then forgotten", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [{ number: 1 }];
      yield* sweepAt(w, T0);
      expect(w.sent).toHaveLength(0);
      w.open = [];
      w.byId = { PR_1: { number: 1, state: "CLOSED" } };
      yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.sent).toHaveLength(1);
      expect(w.sent[0]!.text).toContain("closed, closed without merging");
      expect(stateOf(w).tracked).toEqual({});
      yield* sweepAt(w, T0 + 10 * MIN);
      expect(w.sent).toHaveLength(1);
    }),
  );

  it.effect("merged while followed: forgotten without a word", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [{ number: 1 }];
      yield* sweepAt(w, T0);
      w.open = [];
      w.byId = { PR_1: { number: 1, state: "CLOSED", merged: true } };
      yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.sent).toHaveLength(0);
      expect(stateOf(w).tracked).toEqual({});
    }),
  );

  it.effect("a followed pull request GitHub no longer returns is kept, nothing said", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [{ number: 1 }];
      yield* sweepAt(w, T0);
      w.open = [];
      yield* sweepAt(w, T0 + 5 * MIN);
      expect(w.sent).toHaveLength(0);
      expect(Object.keys(stateOf(w).tracked)).toEqual(["PR_1"]);
    }),
  );

  it.effect("GitHub refuses: the sweep fails, the state file is untouched, nothing is sent", () =>
    Effect.gen(function* () {
      const w = makeWorld();
      w.open = [red(1)];
      w.graphqlFails = true;
      const exit = yield* Effect.exit(sweepAt(w, T0));
      expect(exit._tag).toBe("Failure");
      expect(w.writes).toBe(0);
      expect(w.sent).toHaveLength(0);
    }),
  );

  describe("stops half-way", () => {
    it.effect("stopped right before the send: the next sweep sends it, with the same command", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        w.sendResult = "die";
        expect((yield* Effect.exit(sweepAt(w, T0)))._tag).toBe("Failure");
        const pending = stateOf(w).pending;
        expect(pending).toHaveLength(1);
        w.sendResult = "sent";
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent.map((wake) => wake.commandId)).toEqual([pending[0]!.commandId]);
        expect(stateOf(w).pending).toEqual([]);
      }),
    );

    it.effect("stopped right after the send: the receipt settles it, nothing is sent twice", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        yield* sweepAt(w, T0);
        expect(w.sent).toHaveLength(1);
        // The state as it was written before the send: pending, not yet sent.
        const before = stateOf(w);
        const key = Object.keys(before.sent)[0]!;
        w.state = JSON.stringify({
          version: STATE_VERSION,
          tracked: before.tracked,
          sent: {},
          pending: [{ commandId: w.sent[0]!.commandId, keys: [key] }],
        });
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(1);
        expect(Object.keys(stateOf(w).sent)).toEqual([key]);
      }),
    );

    it.effect("a send that fails stays pending and is not marked sent", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        w.sendResult = "fail";
        const report = yield* sweepAt(w, T0);
        expect(report?.pullRequests).toMatchObject([{ wake: "retry" }]);
        expect(stateOf(w).pending).toHaveLength(1);
        expect(stateOf(w).sent).toEqual({});
        w.sendResult = "sent";
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(1);
      }),
    );

    it.effect("no agent slot: retried next sweep", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        w.sendResult = "retry";
        yield* sweepAt(w, T0);
        expect(stateOf(w)).toMatchObject({ sent: {}, pending: [] });
        w.sendResult = "sent";
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(1);
      }),
    );
  });

  describe("a last wake (closed, disarmed) that did not go is sent next sweep, then forgotten", () => {
    const DAY = 24 * 60 * MIN;
    /** Sweep 1 follows PR 1 green; then it is closed or disarmed. Returns when its wake is due. */
    const lastWake = (w: World, reason: "closed" | "disarmed") =>
      Effect.gen(function* () {
        w.open = [{ number: 1 }];
        yield* sweepAt(w, T0);
        if (reason === "closed") {
          w.open = [];
          w.byId = { PR_1: { number: 1, state: "CLOSED" } };
          return T0 + 5 * MIN;
        }
        w.open = [{ number: 1, armed: false }];
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(0);
        return T0 + 20 * MIN;
      });
    const wakesOf = (w: World, reason: string) =>
      w.sent.filter((wake) => wake.text.includes(`: ${reason}, `));

    const reasons = ["closed", "disarmed"] as const;
    const firstSends = reasons.flatMap((reason) =>
      (["retry", "fail", "die"] as const).map((result) => ({ reason, result })),
    );

    it.effect.each(firstSends)("$reason, first send $result", ({ reason, result }) =>
      Effect.gen(function* () {
        const w = makeWorld();
        const due = yield* lastWake(w, reason);
        w.sendResult = result;
        yield* Effect.exit(sweepAt(w, due));
        expect(w.sent).toHaveLength(0);
        expect(Object.keys(stateOf(w).tracked)).toEqual(["PR_1"]);
        w.sendResult = "sent";
        yield* sweepAt(w, due + 5 * MIN);
        expect(wakesOf(w, reason)).toHaveLength(1);
        expect(stateOf(w).tracked).toEqual({});
        yield* sweepAt(w, due + 10 * MIN);
        expect(w.sent).toHaveLength(1);
      }),
    );

    it.effect.each(reasons)(
      "%s, its thread archived and no orchestrator yet: sent once one is set",
      (reason) =>
        Effect.gen(function* () {
          const w = makeWorld();
          const due = yield* lastWake(w, reason);
          w.threads = { ...w.threads, [OWNER]: { ...w.threads[OWNER]!, gone: true } };
          w.orchestrator = null;
          const first = yield* sweepAt(w, due);
          expect(first?.pullRequests).toMatchObject([{ state: reason, wake: "no-thread" }]);
          w.orchestrator = ORCHESTRATOR;
          yield* sweepAt(w, due + 5 * MIN);
          expect(wakesOf(w, reason).map((wake) => wake.threadId)).toEqual([ORCHESTRATOR]);
          expect(stateOf(w).tracked).toEqual({});
        }),
    );

    it.effect.each(reasons)("%s, dry then on: on sends it", (reason) =>
      Effect.gen(function* () {
        const w = makeWorld();
        const due = yield* lastWake(w, reason);
        const dry = yield* sweepAt(w, due, { ...on, mode: "dry" });
        expect(dry?.pullRequests).toMatchObject([{ state: reason, wake: "would-send" }]);
        yield* sweepAt(w, due + 5 * MIN);
        expect(wakesOf(w, reason)).toHaveLength(1);
      }),
    );

    it.effect("a capped last wake is forgotten, never sent", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        const due = yield* lastWake(w, "closed");
        const settings = { ...on, maxWakesPerHead: 0 };
        const report = yield* sweepAt(w, due, settings);
        expect(report?.pullRequests).toMatchObject([{ state: "closed", wake: "capped" }]);
        expect(stateOf(w).tracked).toEqual({});
      }),
    );

    it.effect("a followed id GitHub stops resolving is forgotten after 7 days missing", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [{ number: 1 }];
        yield* sweepAt(w, T0);
        w.open = [];
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(stateOf(w).tracked.PR_1?.missingSince).toBe(T0 + 5 * MIN);
        yield* sweepAt(w, T0 + 5 * MIN + 7 * DAY - MIN);
        expect(Object.keys(stateOf(w).tracked)).toEqual(["PR_1"]);
        yield* sweepAt(w, T0 + 5 * MIN + 7 * DAY);
        expect(stateOf(w).tracked).toEqual({});
        expect(w.logs.some((line) => line.includes("no longer has"))).toBe(true);
        expect(w.sent).toHaveLength(0);
      }),
    );
  });

  describe("busy repositories", () => {
    it.effect("a linked repository with 2,500 open pull requests: only ours are read", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.links = [
          { repository: "acme/app", number: 1, threadId: OWNER, projectId: PROJECT },
          { repository: "acme/big", number: 7, threadId: OWNER, projectId: PROJECT },
        ];
        w.open = [
          red(1),
          ...Array.from({ length: 2_500 }, (_, index) => ({
            number: index + 1,
            repository: "acme/big",
            author: "someone",
          })),
        ];
        const report = yield* sweepAt(w, T0);
        expect(w.requests).toHaveLength(1);
        expect(w.requests[0]).toContain("author:@me repo:acme/big");
        expect(report?.warning).toBeUndefined();
        expect(w.sent.map((wake) => wake.threadId)).toEqual([OWNER]);
      }),
    );

    it.effect("a repository with more of ours than the page budget is read in part, alone", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.repositories = ["acme/app", "acme/big"];
        w.open = [
          red(1),
          ...Array.from({ length: 250 }, (_, index) => ({
            number: index + 1,
            repository: "acme/big",
          })),
        ];
        const report = yield* sweepAt(w, T0);
        expect(report?.error).toBeUndefined();
        expect(report?.warning).toContain("acme/big: more than 200 open pull requests of ours");
        expect(w.logs.some((line) => line.includes("acme/big"))).toBe(true);
        expect(w.sent.map((wake) => wake.text.includes("acme/app#1"))).toEqual([true]);
      }),
    );

    it.effect("a followed pull request past the first 100 ids is still asked", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        // Entries as an older build wrote them (no failedAt, rerunSince, missingSince).
        const tracked = Object.fromEntries(
          Array.from({ length: 150 }, (_, index) => {
            const number = index + 1;
            return [
              `PR_${number}`,
              {
                id: `PR_${number}`,
                repository: "acme/app",
                number,
                url: `https://github.com/acme/app/pull/${number}`,
                title: `Change ${number}`,
                head: HEAD,
                notGreenSince: null,
                offSince: null,
              },
            ];
          }),
        );
        w.state = JSON.stringify({ version: STATE_VERSION, tracked, sent: {}, pending: [] });
        w.links = [{ repository: "acme/app", number: 120, threadId: OWNER, projectId: PROJECT }];
        w.byId = { PR_120: { number: 120, state: "CLOSED" } };
        yield* sweepAt(w, T0);
        expect(w.requests).toHaveLength(2);
        expect(w.sent.map((wake) => wake.text.includes("acme/app#120"))).toEqual([true]);
        expect(stateOf(w).tracked).not.toHaveProperty("PR_120");
        expect(Object.keys(stateOf(w).tracked)).toHaveLength(149);
      }),
    );
  });

  describe("a wake the engine rejected", () => {
    it.effect("is sent again with a new command and message id", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        w.sendResult = "reject";
        const first = yield* sweepAt(w, T0);
        expect(first?.pullRequests).toMatchObject([{ wake: "retry" }]);
        const rejected = stateOf(w).pending[0]!.commandId;
        w.sendResult = "sent";
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(1);
        expect(w.sent[0]!.commandId).not.toBe(rejected);
        expect(w.sent[0]!.messageId).not.toBe(rejected.replace("server:", "message:"));
        expect(stateOf(w).pending).toEqual([]);
      }),
    );

    it.effect("is given up (logged) after three rejected tries", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        w.sendResult = "reject";
        for (let sweep = 0; sweep < 4; sweep++) yield* sweepAt(w, T0 + sweep * 5 * MIN);
        expect(w.receipts.size).toBe(3);
        expect(w.logs.some((line) => line.includes("given up"))).toBe(true);
        w.sendResult = "sent";
        yield* sweepAt(w, T0 + 20 * MIN);
        expect(w.sent).toHaveLength(0);
      }),
    );
  });

  describe("state file", () => {
    it.effect("empty (first run): a red already there wakes", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        yield* sweepAt(w, T0);
        expect(w.sent).toHaveLength(1);
        expect(w.logs).toEqual([]);
      }),
    );

    it.effect("not JSON, no version or an old version: starts empty and says so", () =>
      Effect.gen(function* () {
        for (const text of ["{oops", '{"tracked":{}}', '{"version":0,"sent":{}}']) {
          const w = makeWorld();
          w.state = text;
          w.open = [red(1)];
          yield* sweepAt(w, T0);
          expect(w.sent).toHaveLength(1);
          expect(w.logs).toHaveLength(1);
          expect(stateOf(w).tracked).toHaveProperty("PR_1");
        }
      }),
    );

    it.effect("from a newer build: stands still, never overwritten", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.state = JSON.stringify({ version: STATE_VERSION + 1 });
        w.open = [red(1)];
        const report = yield* sweepAt(w, T0);
        expect(report?.error).toContain("newer");
        expect(w.requests).toHaveLength(0);
        expect(w.writes).toBe(0);
      }),
    );

    it.effect(
      "an entry written before push histories reads as none; the next head starts one",
      () =>
        Effect.gen(function* () {
          const w = makeWorld();
          w.open = [{ number: 1 }];
          yield* sweepAt(w, T0);
          // JSON leaves the field out, as a file from before it was.
          const old = { ...stateOf(w).tracked.PR_1!, pushes: undefined };
          w.state = JSON.stringify({ version: STATE_VERSION, tracked: { PR_1: old }, sent: {} });
          expect(stateOf(w).tracked.PR_1!.pushes).toEqual([]);
          w.open = [red(1, { head: "b".repeat(40) })];
          yield* sweepAt(w, T0 + 5 * MIN);
          expect(stateOf(w).tracked.PR_1!.pushes).toEqual([
            { head: "b".repeat(40), result: "red", failures: ["test"] },
          ]);
        }),
    );

    it.effect("a bad entry is dropped alone", () =>
      Effect.gen(function* () {
        const w = makeWorld();
        w.open = [red(1)];
        yield* sweepAt(w, T0);
        const good = stateOf(w);
        const pushes = good.tracked.PR_1!.pushes;
        expect(pushes).toEqual([{ head: HEAD, result: "red", failures: ["test"] }]);
        // An earlier head's push is kept across sweeps; a bad push is dropped alone.
        const older = { head: "b".repeat(40), result: "green", failures: [] };
        w.state = JSON.stringify({
          version: STATE_VERSION,
          tracked: {
            ...good.tracked,
            PR_1: { ...good.tracked.PR_1, pushes: [{ head: 7, result: "red" }, older, ...pushes] },
            PR_9: { id: "PR_9" },
          },
          sent: { ...good.sent, bad: "yesterday" },
          pending: [{ commandId: 4 }],
        });
        yield* sweepAt(w, T0 + 5 * MIN);
        expect(w.sent).toHaveLength(1);
        expect(Object.keys(stateOf(w).tracked)).toEqual(["PR_1"]);
        expect(stateOf(w).tracked.PR_1!.pushes).toEqual([older, ...pushes]);
      }),
    );
  });
});
