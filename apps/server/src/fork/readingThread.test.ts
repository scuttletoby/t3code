/**
 * Fork (issue 808): the thread a person reads for a waiting thread (readingThread.ts), one row per
 * case: each edge of the chain, the order between them, and each break with its fallback.
 */
import { describe, expect, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ThreadRoles } from "@t3tools/contracts/settings";

import {
  type ChainThread,
  READING_CHAIN_MAX,
  type Reading,
  type ReadingWorld,
  readingFrom,
  readingThread,
} from "./readingThread.ts";
import type { ThreadStarter } from "./threadStarters.ts";

const HERE = EnvironmentId.make("environment-here");
const BOX = EnvironmentId.make("environment-box");
const UNLINKED = EnvironmentId.make("environment-gone");
const PROJECT = ProjectId.make("project:app");
const id = ThreadId.make;

const ASKING = id("thread:asking");
const LAUNCHER = id("thread:launcher");
const TOP = id("thread:top");
const ORCHESTRATOR = id("thread:orchestrator");
const ASSISTANT = id("thread:assistant");

const thread = (threadId: ThreadId, fields: Partial<ChainThread> = {}): ChainThread => ({
  id: threadId,
  projectId: PROJECT,
  parentThreadId: null,
  delegatedFrom: null,
  deleted: false,
  archived: false,
  linkSessionId: null,
  ...fields,
});

interface Case {
  readonly name: string;
  readonly threads: ReadonlyArray<ChainThread>;
  readonly starters?: Readonly<Record<string, ThreadStarter>>;
  readonly lanes?: Readonly<Record<string, ThreadId>>;
  readonly roles?: Partial<ThreadRoles>;
  readonly expected: Reading;
}

const local = (threadId: ThreadId): ThreadStarter => ({ environmentId: null, threadId });
const chain = (threadId: ThreadId, environmentId = HERE): Reading => ({
  type: "thread",
  environmentId,
  threadId,
  via: "chain",
  broken: null,
  // Leaving this machine, the chain names the thread it leaves from (the asking one here).
  ...(environmentId === HERE ? {} : { leaving: ASKING }),
});
const ROLES = { orchestrators: { [PROJECT]: ORCHESTRATOR }, assistant: ASSISTANT };
const FALLBACK_THREADS = [thread(ORCHESTRATOR), thread(ASSISTANT)];
const toOrchestrator = (broken: Reading["broken"] & string): Reading => ({
  type: "thread",
  environmentId: HERE,
  threadId: ORCHESTRATOR,
  via: "orchestrator",
  broken,
});

/** A chain of `length` threads, each started by the next, the last on top. */
const longChain = (length: number) => {
  const ids = Array.from({ length }, (_, index) => id(`thread:link-${index}`));
  return {
    threads: [thread(ASKING), ...ids.map((threadId) => thread(threadId)), ...FALLBACK_THREADS],
    starters: Object.fromEntries(
      [ASKING, ...ids].slice(0, -1).map((threadId, index) => [threadId, local(ids[index]!)]),
    ),
  };
};

const CASES: ReadonlyArray<Case> = [
  {
    name: "a thread nothing started reads itself",
    threads: [thread(ASKING)],
    expected: chain(ASKING),
  },
  {
    name: "a launched thread reads its launcher, up to the top",
    threads: [thread(ASKING), thread(LAUNCHER), thread(TOP)],
    starters: { [ASKING]: local(LAUNCHER), [LAUNCHER]: local(TOP) },
    expected: chain(TOP),
  },
  {
    name: "a sub-agent reads its lineage parent",
    threads: [thread(ASKING, { parentThreadId: TOP }), thread(TOP)],
    expected: chain(TOP),
  },
  {
    name: "a lane thread reads the thread that started the lane",
    threads: [thread(ASKING), thread(TOP)],
    lanes: { [ASKING]: TOP },
    expected: chain(TOP),
  },
  {
    name: "a thread a linked machine started reads that machine's thread",
    threads: [thread(ASKING, { delegatedFrom: { environmentId: BOX, threadId: TOP } })],
    expected: chain(TOP, BOX),
  },
  {
    name: "a starter on a linked machine is that machine's thread",
    threads: [thread(ASKING)],
    starters: { [ASKING]: { environmentId: BOX, threadId: TOP } },
    expected: chain(TOP, BOX),
  },
  {
    name: "a delegatedFrom naming this machine walks on here",
    threads: [
      thread(ASKING, { delegatedFrom: { environmentId: HERE, threadId: LAUNCHER } }),
      thread(LAUNCHER, { parentThreadId: TOP }),
      thread(TOP),
    ],
    expected: chain(TOP),
  },
  {
    name: "the starter record comes before the lineage parent (a fork another thread made)",
    threads: [thread(ASKING, { parentThreadId: TOP }), thread(TOP), thread(LAUNCHER)],
    starters: { [ASKING]: local(LAUNCHER) },
    expected: chain(LAUNCHER),
  },
  {
    name: "the owner's sub-orchestrator pointer comes before the starter record",
    threads: [thread(ASKING), thread(LAUNCHER), thread(ORCHESTRATOR)],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: { orchestrators: {}, subOrchestrators: { [ASKING]: ORCHESTRATOR } },
    expected: chain(ORCHESTRATOR),
  },
  {
    name: "a deleted starter: the project's orchestrator",
    threads: [thread(ASKING), thread(LAUNCHER, { deleted: true }), ...FALLBACK_THREADS],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: ROLES,
    expected: toOrchestrator("deleted"),
  },
  {
    name: "an archived starter: the project's orchestrator",
    threads: [thread(ASKING), thread(LAUNCHER, { archived: true }), ...FALLBACK_THREADS],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: ROLES,
    expected: toOrchestrator("archived"),
  },
  {
    name: "an archived sub-orchestrator pointer is skipped for the live starter record",
    threads: [thread(ASKING), thread(LAUNCHER), thread(ORCHESTRATOR, { archived: true })],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: { orchestrators: {}, subOrchestrators: { [ASKING]: ORCHESTRATOR } },
    expected: chain(LAUNCHER),
  },
  {
    name: "a deleted starter is skipped for the live lineage parent",
    threads: [
      thread(ASKING, { parentThreadId: TOP }),
      thread(LAUNCHER, { deleted: true }),
      thread(TOP),
    ],
    starters: { [ASKING]: local(LAUNCHER) },
    expected: chain(TOP),
  },
  {
    name: "a starter that is not here is skipped for the live lineage parent",
    threads: [thread(ASKING, { parentThreadId: TOP }), thread(TOP)],
    starters: { [ASKING]: local(LAUNCHER) },
    expected: chain(TOP),
  },
  {
    name: "a starter that is not here: the project's orchestrator",
    threads: [thread(ASKING), ...FALLBACK_THREADS],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: ROLES,
    expected: toOrchestrator("missing"),
  },
  {
    name: "a loop: the project's orchestrator",
    threads: [thread(ASKING), thread(LAUNCHER), ...FALLBACK_THREADS],
    starters: { [ASKING]: local(LAUNCHER), [LAUNCHER]: local(ASKING) },
    roles: ROLES,
    expected: toOrchestrator("loop"),
  },
  {
    name: "a chain past the limit: the project's orchestrator",
    ...longChain(READING_CHAIN_MAX + 1),
    roles: ROLES,
    expected: toOrchestrator("too_deep"),
  },
  {
    name: "a chain at the limit reads its top",
    ...longChain(READING_CHAIN_MAX),
    expected: chain(id(`thread:link-${READING_CHAIN_MAX - 1}`)),
  },
  {
    name: "a machine this one is not linked to: the project's orchestrator",
    threads: [
      thread(ASKING, { delegatedFrom: { environmentId: UNLINKED, threadId: TOP } }),
      ...FALLBACK_THREADS,
    ],
    roles: ROLES,
    expected: toOrchestrator("unknown_machine"),
  },
  {
    name: "no live orchestrator: the assistant",
    threads: [thread(ASKING), thread(ORCHESTRATOR, { archived: true }), thread(ASSISTANT)],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: ROLES,
    expected: {
      type: "thread",
      environmentId: HERE,
      threadId: ASSISTANT,
      via: "assistant",
      broken: "missing",
    },
  },
  {
    name: "no orchestrator and no assistant: the Waiting on you list",
    threads: [thread(ASKING), thread(ASSISTANT, { deleted: true })],
    starters: { [ASKING]: local(LAUNCHER) },
    roles: { orchestrators: {}, assistant: ASSISTANT },
    expected: { type: "waiting_list", broken: "missing" },
  },
];

const worldOf = (row: Case): ReadingWorld => ({
  here: HERE,
  thread: (threadId) => row.threads.find((candidate) => candidate.id === threadId) ?? null,
  startedBy: (threadId) => row.starters?.[threadId] ?? null,
  laneStartedBy: (threadId) => row.lanes?.[threadId] ?? null,
  roles: { assistant: null, orchestrators: {}, ...row.roles },
  linked: (environmentId) => environmentId === BOX,
});

describe("readingThread", () => {
  it.each(CASES)("$name", (row) => {
    expect(readingThread(row.threads[0]!, worldOf(row))).toEqual(row.expected);
  });
});

describe("readingFrom (a linked machine's prompt entering here)", () => {
  const row = (threads: ReadonlyArray<ChainThread>): Case => ({
    name: "",
    threads,
    roles: ROLES,
    expected: chain(ASKING),
  });
  it("walks on from the thread it enters at", () => {
    const world = worldOf(row([thread(LAUNCHER, { parentThreadId: TOP }), thread(TOP)]));
    expect(readingFrom(LAUNCHER, world)).toEqual(chain(TOP));
  });
  it("a deleted entry thread: the project's orchestrator", () => {
    const world = worldOf(row([thread(LAUNCHER, { deleted: true }), ...FALLBACK_THREADS]));
    expect(readingFrom(LAUNCHER, world)).toEqual(toOrchestrator("deleted"));
  });
  it("an entry thread not here: the assistant, with no project to fall back in", () => {
    const world = worldOf(row(FALLBACK_THREADS));
    expect(readingFrom(LAUNCHER, world)).toEqual({
      type: "thread",
      environmentId: HERE,
      threadId: ASSISTANT,
      via: "assistant",
      broken: "missing",
    });
  });
});
