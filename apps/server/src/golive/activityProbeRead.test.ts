// oxlint-disable effecttsgo/node-builtin-import -- the tests build real T3 homes on disk.
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { afterEach, describe, expect, it } from "@effect/vitest";

import { activityReason, busyThread } from "../cloud/autoUpdate.ts";
import { ACTIVITY_PROBE_PATH, ACTIVITY_PROBE_VERSION } from "../fork/activityProbe.ts";
import { type ActivityProbeReadDeps, readActivityProbe } from "./activityProbeRead.ts";

const homes: Array<string> = [];
afterEach(() => {
  for (const home of homes.splice(0)) NodeFS.rmSync(home, { recursive: true, force: true });
});

const makeHome = (record?: unknown) => {
  const home = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "activity-probe-"));
  homes.push(home);
  NodeFS.mkdirSync(NodePath.join(home, "userdata"));
  if (record !== undefined) {
    NodeFS.writeFileSync(
      NodePath.join(home, "userdata", "server-runtime.json"),
      typeof record === "string" ? record : JSON.stringify(record),
    );
  }
  return home;
};

const record = (overrides: Record<string, unknown> = {}) => ({
  version: 1,
  pid: 4242,
  port: 3773,
  origin: "http://127.0.0.1:3773",
  startedAt: "2026-11-19T10:00:00.000Z",
  serverVersion: "1.2.3",
  ...overrides,
});

const answer = (overrides: Record<string, unknown> = {}) => ({
  probeVersion: ACTIVITY_PROBE_VERSION,
  quiet: true,
  reason: null,
  state: "running",
  pid: 4242,
  serverVersion: "1.2.3",
  activity: {
    activeRuns: 0,
    queuedRuns: 0,
    pendingRequests: 0,
    backgroundTasks: 0,
    terminalCommands: 0,
  },
  ...overrides,
});

const thread = (threadId: string, counts: Record<string, number> = {}) => ({
  threadId,
  activeRuns: 1,
  queuedRuns: 0,
  pendingRequests: 0,
  backgroundTasks: 0,
  openBackgroundTasks: 0,
  ...counts,
});

/**
 * What the server lists for the overseer with a build in the background while its latest turn is
 * `status`; once settled, the build runs in an older provider session than the active one.
 */
const overseerWithBuild = (status: "running" | "queued" | "settled") =>
  busyThread("overseer", {
    thread: { activeProviderThreadId: status === "settled" ? "pt-2" : null } as never,
    runs: { running: ["running"], queued: ["completed", "queued"], settled: ["completed"] }[
      status
    ].map((each, ordinal) => ({ id: `run-${ordinal}`, ordinal, status: each })) as never,
    runtimeRequests: [],
    providerThreads: [
      { id: "pt-1", pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command" }] },
      { id: "pt-2", pendingBackgroundTasks: [] },
    ] as never,
    turnItems: [],
  });

/** A busy answer from a server that lists its busy threads. */
const busy = (busyThreads: ReadonlyArray<unknown>, counts: Record<string, number>) => {
  const activity = { ...answer().activity, ...counts };
  const reason = activityReason(activity);
  return answer({ quiet: reason === null, reason, activity: { ...activity, busyThreads } });
};

/** A busy answer whose counts are the sums of the server-made thread entries. */
const busyFrom = (busyThreads: ReadonlyArray<ReturnType<typeof busyThread>>) =>
  busy(
    busyThreads,
    Object.fromEntries(
      (["activeRuns", "queuedRuns", "pendingRequests", "backgroundTasks"] as const).map((key) => [
        key,
        busyThreads.reduce((sum, each) => sum + each[key], 0),
      ]),
    ),
  );

const deps = (
  reply: (url: string) => Promise<Response>,
  alive: ReadonlyArray<number> = [4242],
  options: {
    readonly ownAddresses?: ReadonlyArray<string>;
    readonly lookup?: (host: string) => Promise<ReadonlyArray<string>>;
  } = {},
): ActivityProbeReadDeps & { readonly urls: Array<string> } => {
  const urls: Array<string> = [];
  return {
    urls,
    isAlive: (pid) => alive.includes(pid),
    fetch: (url) => {
      urls.push(url);
      return reply(url);
    },
    timeoutMs: 50,
    ownAddresses: () => options.ownAddresses ?? [],
    lookup: options.lookup ?? (() => Promise.resolve([])),
  };
};

const json = (body: unknown, status = 200) =>
  Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );

describe("readActivityProbe", () => {
  it("is quiet when the running server says so, asked on loopback at its own port", async () => {
    const ask = deps(() => json(answer()));
    const reading = await readActivityProbe(makeHome(record()), ask);
    expect(reading).toMatchObject({ quiet: true, state: "quiet", reason: "nothing is running" });
    expect(reading.answer).toEqual(answer());
    expect(ask.urls).toEqual([`http://127.0.0.1:3773${ACTIVITY_PROBE_PATH}`]);
    // Tasks delegated to other machines do not hold it (a restart does not stop them); it says so.
    const remote = await readActivityProbe(
      makeHome(record()),
      deps(() => json(answer({ activity: { ...answer().activity, remoteDelegates: 2 } }))),
    );
    expect(remote).toMatchObject({ quiet: true, state: "quiet" });
    expect(remote.reason).toContain("2 delegated tasks on other machines");
  });

  it("asks the recorded local address when bound to one of this machine's addresses, and never probes off-machine", async () => {
    // Bound to one of this machine's own non-loopback IPv4/IPv6 addresses: asks that address.
    for (const [host, origin, expected] of [
      ["100.64.0.7", "http://100.64.0.7:4000", `http://100.64.0.7:4000${ACTIVITY_PROBE_PATH}`],
      [
        "fd7a:115c:a1e0::1",
        "http://[fd7a:115c:a1e0::1]:4000",
        `http://[fd7a:115c:a1e0::1]:4000${ACTIVITY_PROBE_PATH}`,
      ],
    ] as const) {
      const ask = deps(() => json(answer()), [4242], {
        ownAddresses: ["100.64.0.7", "fd7a:115c:a1e0::1"],
      });
      await readActivityProbe(makeHome(record({ port: 4000, host, origin })), ask);
      expect(ask.urls).toEqual([expected]);
    }
    // Bound by hostname that resolves to an address of this machine: probes that resolved local IP.
    const byName = deps(() => json(answer()), [4242], {
      ownAddresses: ["100.64.0.7"],
      lookup: async () => ["203.0.113.9", "100.64.0.7"],
    });
    await readActivityProbe(
      makeHome(
        record({ port: 4000, host: "box.example.test", origin: "http://box.example.test:4000" }),
      ),
      byName,
    );
    expect(byName.urls).toEqual([`http://100.64.0.7:4000${ACTIVITY_PROBE_PATH}`]);

    // Wildcard, remote, or stale address not on this machine: never asked; falls back to loopback.
    for (const overrides of [
      { port: 4000, host: "0.0.0.0", origin: "http://127.0.0.1:4000" },
      { port: 4000, host: "100.64.0.8", origin: "http://100.64.0.8:4000" },
      { port: 4000, origin: "http://100.64.0.8:4000" },
    ]) {
      const ask = deps(() => json(answer()), [4242], { ownAddresses: ["100.64.0.7"] });
      await readActivityProbe(makeHome(record(overrides)), ask);
      expect(ask.urls).toEqual([`http://127.0.0.1:4000${ACTIVITY_PROBE_PATH}`]);
    }
    const ipv6Loopback = deps(() => json(answer()));
    await readActivityProbe(
      makeHome(record({ port: 4000, origin: "http://[::1]:4000" })),
      ipv6Loopback,
    );
    expect(ipv6Loopback.urls).toEqual([`http://[::1]:4000${ACTIVITY_PROBE_PATH}`]);
  });

  it("is busy, with the server's reason, when work is running", async () => {
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() =>
        json(answer({ quiet: false, reason: "1 running turn, 1 pending approval or question" })),
      ),
    );
    expect(reading).toMatchObject({
      quiet: false,
      state: "busy",
      reason: "1 running turn, 1 pending approval or question",
    });
  });

  it("names the threads that hold it and what they run, so a wait that cannot end is seen", async () => {
    // As the server lists it: a settled thread whose shell command waits for this very switch.
    const waiter = busyThread("thread-w", {
      thread: { title: "Switch\nhelper", activeProviderThreadId: null } as never,
      runs: [{ id: "run-0", ordinal: 0, status: "completed" }] as never,
      runtimeRequests: [],
      providerThreads: [],
      turnItems: [
        {
          id: "item-1",
          type: "command_execution",
          status: "running",
          title: null,
          nativeItemRef: null,
          input: "until t3-golive status | grep -q done; do sleep 30; done",
        },
      ] as never,
    });
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() => json(busyFrom([waiter]))),
    );
    expect(reading).toMatchObject({
      quiet: false,
      state: "busy",
      reason:
        '1 background task; held by "Switch helper" (thread-w): 1 background task: command "until t3-golive status | grep -q done; do sleep 30; done"',
    });
    // An older build lists threads by id and counts alone, and counts a task on another machine as
    // background work: still busy, as before, named by id.
    const older = await readActivityProbe(
      makeHome(record()),
      deps(() =>
        json(
          busy([thread("thread-p", { activeRuns: 0, backgroundTasks: 1 })], { backgroundTasks: 1 }),
        ),
      ),
    );
    expect(older).toMatchObject({
      quiet: false,
      state: "busy",
      reason: "1 background task; held by thread-p: 1 background task",
    });
  });

  describe("with always-on threads (an orchestrator's turns do not hold the window)", () => {
    const ALWAYS_ON = ["overseer", "orchestrator"];
    const rows: ReadonlyArray<{
      readonly row: string;
      readonly reply: () => Promise<Response>;
      readonly state: string;
      readonly reason?: string;
    }> = [
      // The probe counts turns, not processes: T3's own launcher and monitor are never in it.
      {
        row: "nothing working but T3's own processes",
        reply: () => json(answer()),
        state: "quiet",
      },
      {
        row: "only the overseer's and the orchestrator's turns running or waiting",
        reply: () =>
          json(
            busy([thread("overseer"), thread("orchestrator", { pendingRequests: 1 })], {
              activeRuns: 2,
              pendingRequests: 1,
            }),
          ),
        state: "quiet",
        reason: "only always-on threads are working",
      },
      {
        row: "one child thread's turn running beside the overseer's",
        reply: () => json(busy([thread("overseer"), thread("child")], { activeRuns: 2 })),
        state: "busy",
        reason: "1 running turn",
      },
      // As the server counts it: the thread's open background work, whatever its turn does.
      {
        row: "the overseer's own background build while its turn runs",
        reply: () => json(busyFrom([overseerWithBuild("running")])),
        state: "busy",
        reason: "1 running turn",
      },
      {
        row: "the overseer's own background build while its next turn is queued",
        reply: () => json(busyFrom([overseerWithBuild("queued")])),
        state: "busy",
        reason: "1 queued turn",
      },
      {
        row: "the overseer's own background build in an older provider session after its turn settled",
        reply: () => json(busyFrom([overseerWithBuild("settled")])),
        state: "busy",
        reason: "1 background task",
      },
      {
        row: "a server that lists the threads but not their open background work",
        reply: () =>
          json(
            busy([{ ...thread("overseer"), openBackgroundTasks: undefined }], { activeRuns: 1 }),
          ),
        state: "busy",
        reason: "1 running turn",
      },
      {
        row: "a busy reason its counts do not explain",
        reply: () =>
          json(
            answer({
              quiet: false,
              reason: "1 running turn",
              activity: { ...answer().activity, busyThreads: [] },
            }),
          ),
        state: "busy",
        reason: "1 running turn (its counts do not explain it)",
      },
      {
        row: "a terminal command running",
        reply: () => json(busy([thread("overseer")], { activeRuns: 1, terminalCommands: 1 })),
        state: "busy",
        reason: "1 running terminal command",
      },
      {
        row: "an older server that does not list the threads",
        reply: () =>
          json(
            answer({
              quiet: false,
              reason: "1 running turn",
              activity: { ...answer().activity, activeRuns: 1 },
            }),
          ),
        state: "busy",
        reason: "cannot be left out",
      },
      {
        row: "the server cannot be asked",
        reply: () => Promise.reject(new TypeError("fetch failed: ECONNREFUSED")),
        state: "unreachable",
      },
    ];
    it.each(rows)("$state with $row", async ({ reply, state, reason }) => {
      const reading = await readActivityProbe(makeHome(record()), deps(reply), {
        alwaysOnThreads: ALWAYS_ON,
      });
      expect(reading).toMatchObject({ quiet: state === "quiet", state });
      if (reason !== undefined) expect(reading.reason).toContain(reason);
    });
  });

  it("is busy while the server is stopping", async () => {
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() =>
        json(answer({ quiet: false, state: "stopping", reason: "T3 is stopping", activity: null })),
      ),
    );
    expect(reading).toMatchObject({ quiet: false, state: "busy", reason: "T3 is stopping" });
  });

  it("says stopped, not quiet, with no runtime record or a dead process, and asks nothing", async () => {
    for (const home of [makeHome(), makeHome(record({ pid: 999_999 }))]) {
      const ask = deps(() => json(answer()));
      const reading = await readActivityProbe(home, ask);
      expect(reading).toMatchObject({ quiet: false, state: "stopped" });
      expect(ask.urls).toEqual([]);
    }
  });

  it("says stopped for a home that does not exist", async () => {
    const reading = await readActivityProbe(
      NodePath.join(makeHome(), "missing"),
      deps(() => json(answer())),
    );
    expect(reading).toMatchObject({ quiet: false, state: "stopped" });
  });

  it("is unknown for a runtime record it cannot read", async () => {
    for (const bad of ["{ not json", JSON.stringify({ version: 2, pid: 4242, port: 3773 }), "[]"]) {
      const ask = deps(() => json(answer()));
      const reading = await readActivityProbe(makeHome(bad), ask);
      expect(reading).toMatchObject({ quiet: false, state: "unknown" });
      expect(ask.urls).toEqual([]);
    }
  });

  it("is unreachable when nothing answers yet (a server that just started) or the connection fails", async () => {
    // Upstream holds every request until the server accepts commands: the probe times out.
    const starting = await readActivityProbe(
      makeHome(record()),
      deps((url) => new Promise<Response>(() => void url)),
    );
    expect(starting).toMatchObject({ quiet: false, state: "unreachable" });
    expect(starting.reason).toContain("did not answer");
    const refused = await readActivityProbe(
      makeHome(record()),
      deps(() => Promise.reject(new TypeError("fetch failed: ECONNREFUSED"))),
    );
    expect(refused).toMatchObject({ quiet: false, state: "unreachable" });
  });

  it("is unreachable, not a crash, when the answer's body fails after the headers came", async () => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('{"probeVersion":1,'));
        controller.error(new TypeError("terminated"));
      },
    });
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() => Promise.resolve(new Response(body, { status: 200 }))),
    );
    expect(reading).toMatchObject({ quiet: false, state: "unreachable" });
    expect(reading.reason).toContain("terminated");
  });

  it("says off when the server has the probe turned off", async () => {
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() => json({ error: "activity probe is off (server.activityProbe)" }, 404)),
    );
    expect(reading).toMatchObject({ quiet: false, state: "off" });
    expect(reading.reason).toContain("server.activityProbe");
  });

  it("is unknown for an older server, which answers the path with its web app or a bare 404", async () => {
    const replies = [
      () =>
        Promise.resolve(
          new Response("<!doctype html><html></html>", {
            status: 200,
            headers: { "content-type": "text/html" },
          }),
        ),
      () => Promise.resolve(new Response("Not Found", { status: 404 })),
      () => json({ error: "forbidden" }, 403),
      () => json(answer({ probeVersion: 2 })),
      () => json(answer({ quiet: "yes" })),
      () => json(answer({ state: "running", reason: null, quiet: false })),
      // Quiet needs counts, all of them 0.
      () => json(answer({ activity: null })),
      () => json(answer({ activity: { ...answer().activity, backgroundTasks: 1 } })),
      // A thread list that does not add up to the counts, or names a thread twice.
      () => json(busy([thread("child", { activeRuns: 2 })], { activeRuns: 1 })),
      () => json(busy([thread("child"), thread("child")], { activeRuns: 2 })),
      () => json(busy([thread("child", { openBackgroundTasks: -1 })], { activeRuns: 1 })),
      // An empty list beside busy counts.
      () => json(busy([], { activeRuns: 1 })),
    ];
    for (const reply of replies) {
      const reading = await readActivityProbe(makeHome(record()), deps(reply));
      expect(reading).toMatchObject({ quiet: false, state: "unknown" });
    }
  });

  it("is unknown when another process answers on the recorded port", async () => {
    const reading = await readActivityProbe(
      makeHome(record()),
      deps(() => json(answer({ pid: 5151 })), [4242, 5151]),
    );
    expect(reading).toMatchObject({ quiet: false, state: "unknown" });
    expect(reading.reason).toContain("5151");
  });

  it("writes nothing to the home", async () => {
    const home = makeHome(record());
    const before = NodeFS.readdirSync(home, { recursive: true });
    await readActivityProbe(
      home,
      deps(() => json(answer())),
    );
    expect(NodeFS.readdirSync(home, { recursive: true })).toEqual(before);
  });
});
