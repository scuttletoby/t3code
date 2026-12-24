// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-fetch, effecttsgo/global-timers -- a plain read-only CLI
// probe like forkReport.ts: it must not start the server runtime (migrations, lock, writes).
/**
 * Fork: asks the T3 server running in a home whether it is busy via its activity probe, on the
 * server's recorded local address (loopback or one of this machine's own interface addresses).
 * Only the server's own "quiet" is quiet; every state it cannot be sure of is not.
 */
import * as NodeDns from "node:dns";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { formatHostForUrl, isWildcardHost } from "@t3tools/shared/hostClassification";
import { type AutoUpdateActivity, activityReason, noActivity } from "../cloud/autoUpdate.ts";
import {
  ACTIVITY_PROBE_PATH,
  ACTIVITY_PROBE_VERSION,
  type ActivityProbeAnswer,
  canonicalIp,
  collectOwnIps,
  isLoopbackIp,
} from "../fork/activityProbe.ts";
import { isProcessAlive } from "../serverRuntimeState.ts";

export type ActivityProbeReadState =
  | "quiet"
  | "busy"
  | "stopped"
  | "off"
  | "unreachable"
  | "unknown";

/** One line of output; `quiet` and `reason` first, so a hook that keeps the first line's start keeps them. */
export interface ActivityProbeReading {
  readonly quiet: boolean;
  readonly reason: string;
  readonly state: ActivityProbeReadState;
  /** The server process the home names, or null when there is none to name. */
  readonly pid: number | null;
  /** The server's own answer, when it gave one this reader understands. */
  readonly answer: ActivityProbeAnswer | null;
}

export interface ActivityProbeReadDeps {
  readonly fetch: (url: string, init: { readonly signal: AbortSignal }) => Promise<Response>;
  readonly isAlive: (pid: number) => boolean;
  readonly timeoutMs: number;
  readonly ownAddresses?: () => Iterable<string>;
  readonly lookup?: (host: string) => Promise<ReadonlyArray<string>>;
}

const defaultOwnAddresses = (): ReadonlyArray<string> => {
  try {
    return Object.values(NodeOS.networkInterfaces())
      .flat()
      .flatMap((entry) => (entry ? [entry.address] : []));
  } catch {
    return [];
  }
};

const defaultLookup = async (host: string): Promise<ReadonlyArray<string>> => {
  try {
    const entries = await NodeDns.promises.lookup(host, { all: true });
    return entries.map((entry) => entry.address);
  } catch {
    return [];
  }
};

const defaultActivityProbeReadDeps: ActivityProbeReadDeps = {
  fetch: (url, init) => globalThis.fetch(url, { signal: init.signal, redirect: "manual" }),
  isAlive: isProcessAlive,
  timeoutMs: 5_000,
  ownAddresses: defaultOwnAddresses,
  lookup: defaultLookup,
};

const notQuiet = (
  state: Exclude<ActivityProbeReadState, "quiet">,
  reason: string,
  pid: number | null,
  answer: ActivityProbeAnswer | null = null,
): ActivityProbeReading => ({ quiet: false, reason, state, pid, answer });

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isCount = (value: unknown) => Number.isInteger(value) && (value as number) >= 0;

const ACTIVITY_COUNTS = [
  "activeRuns",
  "queuedRuns",
  "pendingRequests",
  "backgroundTasks",
  "terminalCommands",
] as const;

/** The counts a thread's entry in `busyThreads` carries; its sums must be the answer's counts. */
const THREAD_COUNTS = ["activeRuns", "queuedRuns", "pendingRequests", "backgroundTasks"] as const;

/** `busyThreads` absent (an older build), or entries that add up to the answer's counts. */
function busyThreadsAgree(activity: Record<string, unknown>): boolean {
  const threads = activity.busyThreads;
  if (threads === undefined) return true;
  if (!Array.isArray(threads)) return false;
  const valid = threads.every(
    (thread) =>
      isRecord(thread) &&
      typeof thread.threadId === "string" &&
      THREAD_COUNTS.every((key) => isCount(thread[key])) &&
      // Not summed counts and names; older builds do not send them.
      (thread.openBackgroundTasks === undefined || isCount(thread.openBackgroundTasks)) &&
      (thread.remoteDelegates === undefined || isCount(thread.remoteDelegates)) &&
      (thread.title === undefined || typeof thread.title === "string") &&
      (thread.backgroundWork === undefined ||
        (Array.isArray(thread.backgroundWork) &&
          thread.backgroundWork.every(
            (work) =>
              isRecord(work) &&
              typeof work.kind === "string" &&
              (work.description === undefined || typeof work.description === "string"),
          ))),
  );
  if (!valid || new Set(threads.map((thread) => thread.threadId)).size !== threads.length) {
    return false;
  }
  return THREAD_COUNTS.every(
    (key) => threads.reduce((sum, thread) => sum + (thread[key] as number), 0) === activity[key],
  );
}

/** The answer, if it is one this reader knows and it agrees with itself; else null. */
function decodeAnswer(body: unknown): ActivityProbeAnswer | null {
  if (!isRecord(body) || body.probeVersion !== ACTIVITY_PROBE_VERSION) return null;
  const { quiet, reason, state, pid, serverVersion, activity } = body;
  if (typeof quiet !== "boolean" || (reason !== null && typeof reason !== "string")) return null;
  if (state !== "running" && state !== "stopping") return null;
  if (!Number.isInteger(pid) || typeof serverVersion !== "string") return null;
  if (
    activity !== null &&
    !(
      isRecord(activity) &&
      ACTIVITY_COUNTS.every((key) => isCount(activity[key])) &&
      // Not one of the busy counts; older builds do not send it.
      (activity.remoteDelegates === undefined || isCount(activity.remoteDelegates)) &&
      busyThreadsAgree(activity)
    )
  ) {
    return null;
  }
  // Quiet exactly when there is no reason, only while running, and only with counts that are all 0.
  if (quiet !== (reason === null) || (quiet && state !== "running")) return null;
  if (quiet && (!isRecord(activity) || ACTIVITY_COUNTS.some((key) => activity[key] !== 0))) {
    return null;
  }
  return body as unknown as ActivityProbeAnswer;
}

type RuntimeRecord = {
  readonly pid: number;
  readonly port: number;
  readonly origin: string;
  readonly host?: string;
};

/**
 * Recorded host from `server-runtime.json`: `host` when set and not a wildcard, else the
 * hostname of `origin` when it is not a wildcard.
 */
function recordedHost(record: RuntimeRecord): string | null {
  if (record.host !== undefined && !isWildcardHost(record.host)) return record.host;
  try {
    const hostname = new URL(record.origin).hostname;
    if (hostname.length > 0 && !isWildcardHost(hostname)) return hostname;
  } catch {
    // An origin that is no URL: loopback at the port.
  }
  return null;
}

const stripBrackets = (host: string): string =>
  host.startsWith("[") && host.endsWith("]") ? host.slice(1, -1) : host;

async function lookupWithin(
  deps: ActivityProbeReadDeps,
  host: string,
): Promise<ReadonlyArray<string>> {
  const lookup = deps.lookup ?? defaultLookup;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<ReadonlyArray<string>>((resolve) => {
    timer = setTimeout(() => resolve([]), deps.timeoutMs);
  });
  try {
    return await Promise.race([lookup(host).catch(() => []), deadline]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Where to ask: the server's recorded local address (loopback, or an address on one of this
 * machine's own network interfaces, including a hostname that resolves to one), else 127.0.0.1 at
 * the recorded port. Never probes an address off this machine.
 */
async function probeUrl(record: RuntimeRecord, deps: ActivityProbeReadDeps): Promise<string> {
  const candidate = recordedHost(record);
  if (candidate !== null) {
    const bare = stripBrackets(candidate);
    if (bare.toLowerCase() === "localhost") {
      return `http://localhost:${record.port}${ACTIVITY_PROBE_PATH}`;
    }
    const ip = canonicalIp(bare);
    if (ip !== null) {
      if (isLoopbackIp(ip)) {
        return `http://${formatHostForUrl(bare)}:${record.port}${ACTIVITY_PROBE_PATH}`;
      }
      const ownIps = collectOwnIps((deps.ownAddresses ?? defaultOwnAddresses)());
      if (ownIps.has(ip)) {
        return `http://${formatHostForUrl(bare)}:${record.port}${ACTIVITY_PROBE_PATH}`;
      }
    } else {
      const resolved = await lookupWithin(deps, bare);
      const ownIps = collectOwnIps((deps.ownAddresses ?? defaultOwnAddresses)());
      const local = resolved.find((address) => {
        const resolvedIp = canonicalIp(address);
        return resolvedIp !== null && (isLoopbackIp(resolvedIp) || ownIps.has(resolvedIp));
      });
      if (local !== undefined) {
        return `http://${formatHostForUrl(local)}:${record.port}${ACTIVITY_PROBE_PATH}`;
      }
    }
  }
  return `http://127.0.0.1:${record.port}${ACTIVITY_PROBE_PATH}`;
}

function readRuntimeRecord(
  home: string,
): { readonly record: RuntimeRecord } | { readonly missing: true } | { readonly bad: string } {
  const path = NodePath.join(home, "userdata", "server-runtime.json");
  let text: string;
  try {
    text = NodeFS.readFileSync(path, "utf8");
  } catch (error) {
    const code = error instanceof Error && "code" in error ? error.code : undefined;
    if (code === "ENOENT" || code === "ENOTDIR") return { missing: true };
    return { bad: `${path} could not be read (${String(code ?? error)})` };
  }
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { bad: `${path} is not JSON` };
  }
  if (
    !isRecord(value) ||
    value.version !== 1 ||
    !Number.isInteger(value.pid) ||
    !Number.isInteger(value.port) ||
    (value.port as number) <= 0 ||
    (value.port as number) > 65_535 ||
    typeof value.origin !== "string"
  ) {
    return { bad: `${path} is not a runtime record this T3 knows` };
  }
  const host =
    typeof value.host === "string" && value.host.trim().length > 0 ? value.host.trim() : undefined;
  return {
    record: {
      pid: value.pid as number,
      port: value.port as number,
      origin: value.origin,
      ...(host !== undefined ? { host } : {}),
    },
  };
}

/** Asks with a deadline of its own, so a fetch that ignores the signal still ends. */
async function fetchWithin(
  deps: ActivityProbeReadDeps,
  url: string,
): Promise<{ readonly status: number; readonly text: string } | { readonly failed: string }> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<{ readonly failed: string }>((resolve) => {
    timer = setTimeout(() => {
      controller.abort();
      resolve({ failed: `it did not answer within ${deps.timeoutMs} ms` });
    }, deps.timeoutMs);
  });
  try {
    return await Promise.race([
      // The catch also covers a body that fails after the headers came (the server closed mid-answer).
      deps
        .fetch(url, { signal: controller.signal })
        .then(async (response) => ({ status: response.status, text: await response.text() }))
        .catch((error: unknown) => ({
          failed: `the request failed (${error instanceof Error ? error.message : String(error)})`,
        })),
      deadline,
    ]);
  } finally {
    clearTimeout(timer);
  }
}

/** The reading as `__fork-report --activity` prints it: one line of JSON. */
export const formatActivityReading = (reading: ActivityProbeReading): string =>
  JSON.stringify(reading);

export interface ActivityProbeReadOptions {
  /**
   * Threads that are always on (an orchestrator that answers the owner): their running, queued and
   * waiting turns and pending requests do not make T3 busy. Their open background work (even while
   * their turn runs) and every terminal command still do: those are builds and tests that a stop
   * would kill. A thread whose open work the server does not report is not left out.
   */
  readonly alwaysOnThreads?: ReadonlyArray<string>;
}

type ProbeThread = NonNullable<NonNullable<ActivityProbeAnswer["activity"]>["busyThreads"]>[number];

const NAMED_THREADS = 3;
const TITLE_MAX = 60;

/** One thread and what it holds, e.g. `"Fix CI" (thread-1): 1 background task: command "vp run test"`. */
function namedThread(thread: ProbeThread): string {
  const title = thread.title?.replace(/\s+/g, " ").trim();
  const name =
    title === undefined || title === ""
      ? thread.threadId
      : `"${title.length <= TITLE_MAX ? title : `${title.slice(0, TITLE_MAX - 1)}…`}" (${thread.threadId})`;
  const counts = activityReason({ ...noActivity, ...thread }) ?? "busy";
  const work = (thread.backgroundWork ?? []).map((piece) =>
    piece.description === undefined ? piece.kind : `${piece.kind} "${piece.description}"`,
  );
  return `${name}: ${counts}${work.length === 0 ? "" : `: ${work.join(", ")}`}`;
}

/**
 * The busy reason and who holds T3 (issue 2627): the first few threads with their work, so a wait
 * that cannot end (a command that waits for this very switch) is seen at once. Terminal commands
 * are not split by thread; older builds name threads by id alone, or not at all.
 */
function withHolders(reason: string, threads: ReadonlyArray<ProbeThread> | undefined): string {
  if (threads === undefined || threads.length === 0) return reason;
  const named = threads.slice(0, NAMED_THREADS).map(namedThread);
  const more = threads.length - named.length;
  return `${reason}; held by ${named.join("; ")}${more > 0 ? `; +${more} more thread${more === 1 ? "" : "s"}` : ""}`;
}

/** Why a quiet T3 is quiet, naming its tasks on other machines: they do not hold it. */
function quietReason(answer: ActivityProbeAnswer): string {
  const remote = answer.activity?.remoteDelegates ?? 0;
  return remote === 0
    ? "nothing is running"
    : `nothing is running here (${remote} delegated task${remote === 1 ? "" : "s"} on other machines: a restart does not stop ${remote === 1 ? "it" : "them"})`;
}

/** The busy answer with the always-on threads' turns left out: quiet when nothing else works. */
function withoutAlwaysOn(
  answer: ActivityProbeAnswer,
  alwaysOn: ReadonlySet<string>,
  pid: number,
): ActivityProbeReading {
  const activity = answer.activity;
  if (answer.state !== "running" || activity === null) {
    return notQuiet("busy", answer.reason ?? "busy", pid, answer);
  }
  // A reason the counts do not explain: the counts cannot be trusted to leave anything out.
  if (activityReason(activity) !== answer.reason) {
    return notQuiet(
      "busy",
      `${answer.reason ?? "busy"} (its counts do not explain it)`,
      pid,
      answer,
    );
  }
  if (activity.busyThreads === undefined) {
    return notQuiet(
      "busy",
      `${answer.reason ?? "busy"} (this T3 does not say which threads, so the always-on ones cannot be left out)`,
      pid,
      answer,
    );
  }
  // An always-on thread is left out only when the server says it has no background work open: its
  // pending-task count stays 0 while its turn runs or is queued, and an older build does not say.
  const left = activity.busyThreads.filter(
    (thread) => alwaysOn.has(thread.threadId) && thread.openBackgroundTasks === 0,
  );
  const minus = (key: "activeRuns" | "queuedRuns" | "pendingRequests") =>
    activity[key] - left.reduce((sum, thread) => sum + thread[key], 0);
  const rest: AutoUpdateActivity = {
    activeRuns: minus("activeRuns"),
    queuedRuns: minus("queuedRuns"),
    pendingRequests: minus("pendingRequests"),
    backgroundTasks: activity.backgroundTasks,
    terminalCommands: activity.terminalCommands,
  };
  const reason = activityReason(rest);
  if (reason !== null) {
    const holding = activity.busyThreads.filter((thread) => !left.includes(thread));
    return notQuiet("busy", withHolders(reason, holding), pid, answer);
  }
  return {
    quiet: true,
    reason: `only always-on threads are working (${answer.reason ?? "busy"})`,
    state: "quiet",
    pid,
    answer,
  };
}

export async function readActivityProbe(
  baseDir: string,
  deps: ActivityProbeReadDeps = defaultActivityProbeReadDeps,
  options: ActivityProbeReadOptions = {},
): Promise<ActivityProbeReading> {
  const home = NodePath.resolve(baseDir);
  const read = readRuntimeRecord(home);
  if ("missing" in read) return notQuiet("stopped", `no T3 server is running in ${home}`, null);
  if ("bad" in read) return notQuiet("unknown", read.bad, null);
  const { pid, port } = read.record;
  if (!deps.isAlive(pid)) {
    return notQuiet("stopped", `the T3 server ${pid} recorded in ${home} is not running`, null);
  }

  const url = await probeUrl(read.record, deps);
  const asked = await fetchWithin(deps, url);
  if ("failed" in asked) {
    return notQuiet("unreachable", `T3 (process ${pid}) at ${url}: ${asked.failed}`, pid);
  }
  const { status } = asked;
  let body: unknown = null;
  try {
    body = JSON.parse(asked.text);
  } catch {
    // Not JSON: an older server's web app, or something else on the port.
  }
  if (status === 404 && isRecord(body) && typeof body.error === "string") {
    if (body.error.includes("server.activityProbe")) {
      return notQuiet("off", `T3 (process ${pid}) has ${body.error}`, pid);
    }
  }
  if (status !== 200) {
    const said = isRecord(body) && typeof body.error === "string" ? `: ${body.error}` : "";
    return notQuiet(
      "unknown",
      `T3 (process ${pid}) answered ${url} with HTTP ${status}${said} (an older T3 has no activity probe)`,
      pid,
    );
  }
  const answer = decodeAnswer(body);
  if (answer === null) {
    return notQuiet(
      "unknown",
      `T3 (process ${pid}) gave an answer this reader does not know (probe version ${ACTIVITY_PROBE_VERSION} expected)`,
      pid,
    );
  }
  if (answer.pid !== pid) {
    return notQuiet(
      "unknown",
      `process ${answer.pid} answered on port ${port}, but the home's T3 server is ${pid}`,
      pid,
    );
  }
  if (answer.quiet)
    return { quiet: true, reason: quietReason(answer), state: "quiet", pid, answer };
  const alwaysOn = new Set(options.alwaysOnThreads ?? []);
  if (alwaysOn.size > 0) return withoutAlwaysOn(answer, alwaysOn, pid);
  return notQuiet(
    "busy",
    withHolders(answer.reason ?? "busy", answer.activity?.busyThreads),
    pid,
    answer,
  );
}
