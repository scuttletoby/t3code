/**
 * Fork (supervisor step 4, issue 1627): each tick reads the records, samples progress, judges and
 * writes what step 5 would send to the dry run file. DRY RUN: it sends nothing, wakes nobody and
 * changes nothing. A source that cannot be read is named in `unread`; nothing is guessed for it.
 * The one thing it takes from its own file is the measured gaps, once, at its first tick.
 */
import { ProjectId, RunId, ThreadId } from "@t3tools/contracts";
import { AgentScope } from "@t3tools/shared/AgentScope";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import { ServerConfig } from "../../config.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../../peer/PeerLinks.ts";
import * as PullRequestService from "../../pullRequest/PullRequestService.ts";
import { forkParked } from "../../serverActivation.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import { WAIT_STORE_FILE } from "../../waits/WaitStore.ts";
import * as WaitStore from "../../waits/WaitStore.ts";
import * as WorkAdmission from "../../workAdmission.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import { REMINDER_MAX_AGE_MS } from "../delegatedResults/delegatedResults.ts";
import * as DelegatedResultsStore from "../delegatedResults/DelegatedResultsStore.ts";
import {
  DRY_RUN_FILE,
  encodeDryRun,
  makeDryLedger,
  readMeasuredSilence,
  TICK_INTERVAL_MS,
} from "./dryRun.ts";
import { judgeSupervision } from "./judge.ts";
import { awakeTick, makeProgressBook, type ProgressReading, readScopeCounters } from "./sampler.ts";
import {
  buildSnapshot,
  loopGoOnAfter,
  reportRuns,
  runStatus,
  type SourceLink,
  type SourcePullRequest,
  type SourceRun,
  type SourceThread,
  type SourceWait,
  taskKind,
} from "./sources.ts";

/** Runs read per thread: a task's first run is among them while it is open. */
const RUNS_PER_THREAD = 40;
const CGROUP_ROOT = "/sys/fs/cgroup";

export const make = Effect.fn("Supervisor.make")(function* (
  options: { readonly interval: Duration.Input } = { interval: Duration.millis(TICK_INTERVAL_MS) },
) {
  const config = yield* ServerConfig;
  const path = yield* Path.Path;
  const fs = yield* FileSystem.FileSystem;
  const settings = yield* ServerSettingsService;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const tasksStore = yield* DelegatedResultsStore.DelegatedResultsStore;
  const sessions = yield* ProviderSessionManager.ProviderSessionManagerV2;
  const peerLinks = yield* PeerLinks.PeerLinks;
  const agentScope = yield* AgentScope;
  const headLedger = yield* HeadLedger.HeadLedger;
  const pullRequestService = yield* PullRequestService.PullRequestService;
  // Its own reader of the wait service's file: read only, never repaired or written here.
  const waitStore = yield* WaitStore.make({
    filePath: path.join(config.stateDir, WAIT_STORE_FILE),
  });
  const filePath = path.join(config.stateDir, DRY_RUN_FILE);
  const intervalMs = Duration.toMillis(Duration.fromInputUnsafe(options.interval));
  const book = makeProgressBook();
  const ledger = makeDryLedger();
  /** A run that ended keeps its final message: read once. */
  const finals = new Map<string, boolean>();
  let seeded = false;
  let tick = 0;
  let clocks: { readonly wall: number; readonly mono: number } | undefined;

  const quiet = <A>(fallback: A) => Effect.orElseSucceed(() => fallback);

  // Unreadable: no claim that it is dead.
  const liveSession = Effect.fn("Supervisor.liveSession")(function* (threadId: ThreadId) {
    const records = yield* threads.getThreadRecords(threadId, [
      "providerSessions",
      "providerThreads",
    ]);
    const own = new Set(
      records.providerThreads.flatMap((entry) =>
        entry.appThreadId === threadId && entry.providerSessionId !== null
          ? [entry.providerSessionId]
          : [],
      ),
    );
    for (const session of records.providerSessions) {
      if (own.has(session.id) && (yield* sessions.isLive(session.id))) return true;
    }
    return false;
  }, quiet(true));

  const finalMessage = (thread: string, run: string) =>
    finals.has(run)
      ? Effect.succeed(finals.get(run)!)
      : threads
          .getThreadRecords(ThreadId.make(thread), ["messages"], {
            messageRunIds: [RunId.make(run)],
            messageRoles: ["assistant"],
          })
          .pipe(
            Effect.map(({ messages }) => messages.some((message) => message.text.trim() !== "")),
            Effect.tap((found) => Effect.sync(() => finals.set(run, found))),
            // Unreadable now: counted as a report, so no false "ended without a report".
            quiet(true),
          );

  const tickOnce = Effect.fn("Supervisor.tick")(function* () {
    // Counted while the setting is off too, so the ledger sees that ticks are missing.
    tick += 1;
    const enabled = yield* settings.getSettings.pipe(
      Effect.map((current) => current.waitFor.enabled),
      quiet(false),
    );
    if (!enabled) return;
    if (!seeded) {
      book.seed(
        yield* readMeasuredSilence(filePath).pipe(Effect.provideService(FileSystem.FileSystem, fs)),
      );
      seeded = true;
    }
    const wall = yield* Clock.currentTimeMillis;
    const mono = performance.now();
    const awake =
      clocks === undefined || awakeTick(wall - clocks.wall, mono - clocks.mono, intervalMs);
    clocks = { wall, mono };
    const unread: string[] = [];
    // Ended tasks no older than the reminder's: an owed one, and a settled one whose runs bound the
    // newer task of a reused child.
    const sinceIso = DateTime.formatIso(DateTime.makeUnsafe(wall - REMINDER_MAX_AGE_MS));

    const taskRows = yield* tasksStore.supervisedTasks(sinceIso);
    if (taskRows === null) unread.push("tasks");
    const tasks = taskRows ?? [];

    const loaded = yield* waitStore
      .load({ nowMs: wall, repair: false })
      .pipe(quiet({ _tag: "Unreadable" } as const));
    if (loaded._tag !== "Loaded") unread.push("waits");
    const waits: SourceWait[] | null =
      loaded._tag !== "Loaded"
        ? null
        : loaded.waits
            .filter((wait) => wait.state === "waiting" || wait.state === "delivering")
            .map((wait) => ({
              id: wait.id,
              threadId: wait.threadId,
              kind: wait.kind,
              ...(wait.kind === "pr" && wait.spec.repository !== undefined
                ? { pr: `${wait.spec.repository}#${wait.spec.number}`.toLowerCase() }
                : {}),
            }));

    const linked: ReadonlyArray<ProjectionStore.ProjectionThreadPullRequests> | undefined =
      yield* projections.getThreadsWithPullRequests().pipe(quiet(undefined));
    if (linked === undefined) unread.push("pull requests");
    const linkedPullRequests: SourcePullRequest[] | null =
      linked === undefined
        ? null
        : linked.flatMap((thread) =>
            (thread.pullRequests ?? []).flatMap((link) =>
              link.snapshot === null
                ? []
                : [
                    {
                      thread: thread.id,
                      host: link.host,
                      pr: `${link.repository}#${link.number}`.toLowerCase(),
                      source: link.source,
                      state: link.snapshot.state,
                      syncedAt: link.snapshot.syncedAt,
                      ...(link.snapshot.mergeability === undefined
                        ? {}
                        : { mergeability: link.snapshot.mergeability }),
                      ...(link.watch === undefined
                        ? {}
                        : {
                            watch: {
                              headSha: link.watch.headSha,
                              failedChecks: link.watch.failedChecks,
                              passedChecks: link.watch.passedChecks,
                              passed: link.watch.passed,
                              conflicting: link.watch.conflicting,
                              ...(link.watch.checksPending === undefined
                                ? {}
                                : { checksPending: link.watch.checksPending }),
                              ...(link.watch.awaitingApproval === undefined
                                ? {}
                                : { awaitingApproval: link.watch.awaitingApproval }),
                            },
                          }),
                    },
                  ],
            ),
          );

    // Each PR's judged heads and go-on head from the head ledger (issue 860 S6); in memory.
    const ledgerPulls = new Map<string, HeadLedger.LedgerPull>();
    for (const thread of linked ?? []) {
      for (const link of thread.pullRequests ?? []) {
        const { host, repository, number } = link;
        ledgerPulls.set(`${host}\n${repository}#${number}`.toLowerCase(), {
          host,
          repository,
          number,
        });
      }
    }
    const withLedger = Effect.fn("Supervisor.withLedger")(function* (entry: SourcePullRequest) {
      const pull = ledgerPulls.get(`${entry.host}\n${entry.pr}`.toLowerCase());
      if (pull === undefined) return entry;
      const pushes = yield* headLedger.pushes(pull);
      const continuedAfter = yield* headLedger.continuedAfter(pull);
      return {
        ...entry,
        ...(pushes.length === 0 ? {} : { pushes }),
        ...(continuedAfter === undefined ? {} : { continuedAfter }),
      };
    });
    const pullRequests =
      linkedPullRequests === null ? null : yield* Effect.forEach(linkedPullRequests, withLedger);

    // The threads to read: anything that may run, task parents and children here, waiters.
    const index = yield* threads.listActiveShellIndex().pipe(quiet(undefined));
    if (index === undefined) unread.push("threads");
    const ids = new Set<string>([
      ...(index ?? []).filter((entry) => entry.mayBeLive).map((entry) => entry.id),
      ...tasks.flatMap((task) => [task.parent, ...(task.child === null ? [] : [task.child])]),
      ...(waits ?? []).map((wait) => wait.threadId),
      ...(pullRequests ?? [])
        .filter((entry) => entry.watch !== undefined)
        .map((entry) => entry.thread),
    ]);

    const shells: SourceThread[] = [];
    const unreadThreads = new Set<string>();
    const runs: Array<Omit<SourceRun, "finalMessage">> = [];
    yield* Effect.forEach(
      [...ids].toSorted(),
      (id) =>
        Effect.gen(function* () {
          const shell = yield* threads.getThreadShell(ThreadId.make(id)).pipe(quiet(undefined));
          if (shell === null || (shell !== undefined && shell.deletedAt !== null)) return;
          const records =
            shell === undefined
              ? undefined
              : yield* threads
                  .getThreadRecords(ThreadId.make(id), ["runs"], {
                    latestRunLimit: RUNS_PER_THREAD,
                  })
                  .pipe(quiet(undefined));
          if (shell === undefined || records === undefined) {
            unreadThreads.add(id);
            return;
          }
          shells.push({
            id,
            projectId: shell.projectId,
            archived: shell.archivedAt !== null,
            stopped: shell.status === "interrupted",
          });
          for (const run of records.runs) {
            runs.push({
              id: run.id,
              thread: id,
              status: run.status,
              task: run.delegatedTaskId ?? null,
            });
          }
        }),
      { concurrency: 4, discard: true },
    );
    if (unreadThreads.size > 0) {
      unread.push(`${unreadThreads.size} of ${ids.size} threads`);
      yield* Effect.logWarning("supervisor: threads cannot be read", {
        threadIds: [...unreadThreads].toSorted(),
      });
    }
    // Runs in start order per thread (forEach may finish threads out of order; each thread's own
    // runs stay in order).
    const newest = new Map<string, Omit<SourceRun, "finalMessage">>();
    for (const run of runs) newest.set(run.thread, run);
    const running = [...newest.values()].filter((run) => runStatus(run.status) === "running");

    const finalsDue = new Set(reportRuns(tasks, runs).map((entry) => entry.run));
    for (const run of finals.keys()) if (!finalsDue.has(run)) finals.delete(run);
    const fullRuns: SourceRun[] = yield* Effect.forEach(
      runs,
      (run) =>
        (finalsDue.has(run.id) ? finalMessage(run.thread, run.id) : Effect.succeed(false)).pipe(
          Effect.map((found) => ({ ...run, finalMessage: found })),
        ),
      { concurrency: 4 },
    );

    const live = new Set<string>();
    yield* Effect.forEach(
      running,
      (run) =>
        liveSession(ThreadId.make(run.thread)).pipe(
          Effect.tap((isLive) => Effect.sync(() => (isLive ? live.add(run.thread) : undefined))),
        ),
      { concurrency: 4, discard: true },
    );

    // Links only when a task runs on a linked machine: each list asks every peer.
    const remoteOpen = tasks.some(
      (task) =>
        task.child === null &&
        task.remote !== undefined &&
        !["completed", "failed", "cancelled", "interrupted"].includes(task.status),
    );
    let links: ReadonlyArray<SourceLink> | null = [];
    if (remoteOpen) {
      links = yield* peerLinks.list.pipe(
        Effect.map((summaries) =>
          summaries.map((summary) => ({
            machine: summary.environmentId,
            status: summary.status,
            lastReachedAt:
              summary.lastReachedAt === null ? null : DateTime.formatIso(summary.lastReachedAt),
          })),
        ),
        quiet(null),
      );
      if (links === null) unread.push("links");
    }

    // Progress of the running runs here: event sequence, then CPU and output of the agent scope.
    const groups = yield* agentScope.controlGroups.pipe(quiet(undefined));
    const scopeOf = new Map(
      (groups?.scopes ?? []).flatMap((entry) =>
        entry.threadId === undefined ? [] : [[entry.threadId, entry.path] as const],
      ),
    );
    const kindOf = new Map(
      tasks.flatMap((task) => (task.child === null ? [] : [[task.child, taskKind(task.prompt)]])),
    );
    const readings = new Map<string, { kind: string; reading: ProgressReading }>();
    yield* Effect.forEach(
      running,
      (run) =>
        Effect.gen(function* () {
          const scope = scopeOf.get(run.thread);
          if (scope === undefined) return;
          const counters = yield* readScopeCounters(CGROUP_ROOT, scope).pipe(
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, path),
          );
          if (counters === null) return;
          const events = yield* threads
            .getThreadEventSequence(ThreadId.make(run.thread))
            .pipe(quiet(undefined));
          if (events === undefined) return;
          readings.set(run.id, {
            kind: kindOf.get(run.thread) ?? "thread",
            reading: { providerEvents: events, ...counters },
          });
        }),
      { concurrency: 4, discard: true },
    );
    book.record(tick, awake, readings);

    const sourceInput = {
      threads: shells,
      runs: fullRuns,
      tasks,
      waits,
      pullRequests,
      links,
      liveSessions: live,
      samples: book.samples(),
      silenceTicks: book.silenceTicks(),
      unreadThreads,
    };
    let { snapshot, projectOf } = buildSnapshot(sourceInput);
    let judged = judgeSupervision(snapshot);

    // A looping PR: its author's `loop: go on after <head>` comment goes into the ledger, so it is
    // read once and holds across restarts and machines; the tick is judged again with it.
    const goOn = new Map<string, string>();
    for (const event of judged.events) {
      if (event.kind !== "task_looping") continue;
      const record = snapshot.pullRequests.find((pr) => `pr:${pr.id}` === event.subject);
      const owner = (pullRequests ?? []).find(
        (entry) => entry.pr === record?.id && entry.thread === record.owner,
      );
      const pull =
        owner === undefined
          ? undefined
          : ledgerPulls.get(`${owner.host}\n${owner.pr}`.toLowerCase());
      const projectId = owner === undefined ? undefined : projectOf.get(owner.thread);
      if (record === undefined || pull === undefined || projectId === undefined) continue;
      const activity = yield* pullRequestService
        .activity({ projectId: ProjectId.make(projectId), ...pull }, "conversation")
        .pipe(quiet(undefined));
      const head = activity === undefined ? undefined : loopGoOnAfter(activity);
      if (head === undefined || head === record.continuedAfter) continue;
      yield* headLedger.recordContinue(pull, head);
      goOn.set(record.id, head);
    }
    if (goOn.size > 0) {
      ({ snapshot, projectOf } = buildSnapshot({
        ...sourceInput,
        pullRequests:
          pullRequests?.map((entry) =>
            goOn.has(entry.pr) ? { ...entry, continuedAfter: goOn.get(entry.pr)! } : entry,
          ) ?? null,
      }));
      judged = judgeSupervision(snapshot);
    }
    const waiterOf = new Map([
      ...snapshot.waits.map((wait) => [`wait:${wait.id}`, wait.waiter] as const),
      ...snapshot.prWatches.map((watch) => [`watch:${watch.id}`, watch.watcher] as const),
    ]);
    const dry = ledger.update(judged.events, {
      tick,
      tickedAt: wall,
      running: new Set(
        snapshot.runs.filter((run) => run.status === "running").map((run) => run.thread),
      ),
      unreadThreads,
      waiterOf,
      projectOf,
      unread,
      silence: book.silence(),
    });
    const contents = yield* encodeDryRun(dry);
    yield* writeFileStringAtomically({ filePath, contents: `${contents}\n` }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
    );
  });

  const run = () =>
    Effect.forever(
      tickOnce().pipe(
        Effect.catchCause((cause) => Effect.logWarning("supervisor: a tick failed", { cause })),
        Effect.andThen(Effect.sleep(options.interval)),
      ),
      { disableYield: false } as never,
    );

  return { tick: tickOnce, run };
});

/**
 * In the routes beside the machine-lost watcher (fork/forkLayers.ts), which has the links. A held
 * server (`serve --hold-work`) does not supervise, as it does not follow tasks.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const supervisor = yield* make();
    yield* forkParked(supervisor.run());
  }),
).pipe(
  // The head ledger is shared with the armed sweep and the child PR watch: layers memoize by reference.
  Layer.provide(
    Layer.mergeAll(DelegatedResultsStore.layer, ProjectionStore.layer, HeadLedger.layer),
  ),
);
