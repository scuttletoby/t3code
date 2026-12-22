/**
 * Fork (supervisor steps 4-5, issue 1627): each tick reads the records, samples progress, judges,
 * and tells each event up the ladder (ladder.ts): the thread to wake, the thread a person reads for
 * it, then the owner. A source that cannot be read is named in `unread`; nothing is guessed for it.
 * From its own files it takes the measured gaps and the ledger of told keys, once, at its first tick.
 */
import { type ForkSupervisorRow, NodeId, ProjectId, RunId, ThreadId } from "@t3tools/contracts";
import { AgentScope } from "@t3tools/shared/AgentScope";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import { ServerConfig } from "../../config.ts";
import * as IssueService from "../../issue/IssueService.ts";
import * as CommandReceiptStore from "../../orchestration-v2/CommandReceiptStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../../peer/PeerLinks.ts";
import * as PullRequestService from "../../pullRequest/PullRequestService.ts";
import { forkParked } from "../../serverActivation.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import * as WaitDelivery from "../../waits/WaitDelivery.ts";
import { WAIT_STORE_FILE } from "../../waits/WaitStore.ts";
import * as WaitStore from "../../waits/WaitStore.ts";
import * as WorkAdmission from "../../workAdmission.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import { REMINDER_MAX_AGE_MS, supervisorReportIds } from "../delegatedResults/delegatedResults.ts";
import * as DelegatedResultsStore from "../delegatedResults/DelegatedResultsStore.ts";
import { makeNeedsYouStore } from "../needsYou/needsYouStore.ts";
import { type RecordStepResult, recordStep, settleStep } from "../needsYou/needsYouSteps.ts";
import * as PromptIndex from "../promptIndex.ts";
import {
  DRY_RUN_FILE,
  encodeDryRun,
  makeDryLedger,
  readMeasuredSilence,
  TICK_INTERVAL_MS,
} from "./dryRun.ts";
import { heldAtUpdateBarrier } from "../cleanPauseGate.ts";
import { judgeSupervision } from "./judge.ts";
import {
  afterSend,
  LadderLedgerFile,
  type LedgerEntry,
  messageIds,
  messageText,
  type SendOutcome,
  stepLadder,
  stepText,
  stepThread,
  overdue,
  type ThreadNow,
} from "./ladder.ts";
import { type CommentFacts, parseReport, type PullRequestFacts } from "./reportCheck.ts";
import { awakeTick, makeProgressBook, type ProgressReading, readScopeCounters } from "./sampler.ts";
import {
  buildSnapshot,
  loopGoOnAfter,
  reportRuns,
  runStatus,
  type SourceLink,
  type SourcePullRequest,
  type SourceReport,
  type SourceRun,
  type SourceThread,
  type SourceWait,
  taskKind,
} from "./sources.ts";

/** Runs read per thread: a task's first run is among them while it is open. */
const RUNS_PER_THREAD = 40;
const CGROUP_ROOT = "/sys/fs/cgroup";

/** In the server's state directory: the keys told and how far up each went. */
export const LEDGER_FILE = "supervisor-ledger.json";
/** The owner's events (level 3), for the machine's alert channel (fork-kit/heartbeat). */
export const ALERTS_FILE = "supervisor-alerts.json";
/** Written each tick, also while off: fork-kit/heartbeat tells the owner when it stops. */
const HEARTBEAT_FILE = "supervisor-heartbeat.json";
/**
 * Since when reports are checked (fork issue 810): written at the first tick that checks, so runs
 * that ended before the check existed are never judged by it.
 */
export const REPORT_CHECK_FILE = "supervisor-report-check.json";
/** Pages of older comments read to find a named one; one not found by then is not called missing. */
const COMMENT_PAGES = 10;
/** The oldest owner events in the alerts file: fork-kit/heartbeat reads at most 64 KiB of it. */
const MAX_ALERTS = 40;
/** The heartbeat's promise: a tick at most this many intervals apart (a slow tick is no stop). */
const HEARTBEAT_INTERVALS = 3;

const ReportCheckSince = Schema.fromJsonString(
  Schema.Struct({ version: Schema.Literal(1), since: Schema.Number }),
);
const decodeReportCheckSince = Schema.decodeUnknownEffect(ReportCheckSince);
const encodeReportCheckSince = Schema.encodeEffect(ReportCheckSince);
const decodeLedger = Schema.decodeUnknownEffect(Schema.fromJsonString(LadderLedgerFile));
const encodeLedger = Schema.encodeEffect(Schema.fromJsonString(LadderLedgerFile));
/** fork-kit/heartbeat/README.md, "The supervisor's heartbeat file". */
const encodeHeartbeat = Schema.encodeEffect(
  Schema.fromJsonString(
    Schema.Struct({
      version: Schema.Literal(1),
      writtenAt: Schema.String,
      intervalSeconds: Schema.Number,
    }),
  ),
);
/** fork-kit/heartbeat/README.md, "The owner's events". */
const encodeAlerts = Schema.encodeEffect(
  Schema.fromJsonString(
    Schema.Struct({
      version: Schema.Literal(1),
      alerts: Schema.Array(
        Schema.Struct({ key: Schema.String, text: Schema.String, since: Schema.String }),
      ),
    }),
  ),
);

/** Not told: the told thread was not read on this tick, so nothing is known about its runs. */
const sendLater: SendOutcome = { type: "later" };

const stepIdOf = (key: string) =>
  `step_${messageIds(key, 3).messageId.split(":")[1]!.slice(0, 16)}`;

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
  const issues = yield* IssueService.IssueService;
  const promptIndex = yield* Effect.serviceOption(PromptIndex.PromptIndexService);
  // The server's one gate (`SlotGate.layer` memoizes): a wake of an idle thread takes a slot.
  const delivery = yield* WaitDelivery.make(yield* Effect.serviceOption(SlotGate.SlotGate));
  const steps = yield* makeNeedsYouStore;
  // Its own reader of the wait service's file: read only, never repaired or written here.
  const waitStore = yield* WaitStore.make({
    filePath: path.join(config.stateDir, WAIT_STORE_FILE),
  });
  const filePath = path.join(config.stateDir, DRY_RUN_FILE);
  const ledgerPath = path.join(config.stateDir, LEDGER_FILE);
  const alertsPath = path.join(config.stateDir, ALERTS_FILE);
  const heartbeatPath = path.join(config.stateDir, HEARTBEAT_FILE);
  const reportCheckPath = path.join(config.stateDir, REPORT_CHECK_FILE);
  const intervalMs = Duration.toMillis(Duration.fromInputUnsafe(options.interval));
  const book = makeProgressBook();
  const rowLedger = makeDryLedger();
  /** A run that ended keeps its final message: read once. */
  const finals = new Map<string, boolean>();
  let seeded = false;
  /** Since when reports are checked (ms); undefined until its file was read. */
  let reportCheckSince: number | undefined;
  /**
   * Each checked report by task and run, read once after the run ended; null: nothing to check.
   * A read that failed is not kept, so the next tick reads it again.
   */
  const reportsRead = new Map<string, SourceReport | null>();
  /** The ledger of told keys: read once; undefined until then. */
  let ledger: ReadonlyArray<LedgerEntry> | undefined;
  /** Level 3 steps refused (too many open): logged once per key and process. */
  const refusedSteps = new Set<string>();
  let tick = 0;
  let clocks: { readonly wall: number; readonly mono: number } | undefined;

  const quiet = <A>(fallback: A) => Effect.orElseSucceed(() => fallback);

  const writeFile = (target: string, contents: string) =>
    writeFileStringAtomically({ filePath: target, contents }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
    );

  /** None without a file; one that is there but unreadable fails, so it is never written over. */
  const readLedger = Effect.gen(function* () {
    const text = yield* fs.readFileString(ledgerPath).pipe(
      Effect.catchIf(
        (error) => error.reason._tag === "NotFound",
        () => Effect.undefined,
      ),
    );
    if (text === undefined) return [];
    return (yield* decodeLedger(text)).entries;
  });

  const saveLedger = (entries: ReadonlyArray<LedgerEntry>) =>
    encodeLedger({ version: 1, entries }).pipe(
      Effect.flatMap((text) => writeFile(ledgerPath, `${text}\n`)),
    );

  /** The thread a person reads for `id`, when it is another live thread here. */
  const above = (id: string) =>
    Option.isNone(promptIndex)
      ? Effect.succeed(null)
      : promptIndex.value.reader.readingOf(ThreadId.make(id)).pipe(
          Effect.map((reading) =>
            reading.type === "thread" &&
            reading.environmentId === promptIndex.value.reader.here &&
            reading.threadId !== id
              ? (reading.threadId as string)
              : null,
          ),
          quiet(null),
        );

  const send = Effect.fn("Supervisor.send")(function* (entry: LedgerEntry, now: ThreadNow) {
    const to = entry.told.at(-1)!;
    if (now.kind === "unread") return sendLater;
    const result = yield* delivery.deliver({
      threadId: ThreadId.make(to),
      ...(entry.level === 1 && entry.task !== undefined
        ? supervisorReportIds(ThreadId.make(to), NodeId.make(entry.task), entry.key)
        : messageIds(entry.key, entry.level)),
      text: messageText(entry),
    });
    switch (result.type) {
      case "delivered":
        return {
          type: "delivered",
          seenRun: now.kind === "live" ? (now.run?.id ?? null) : null,
        } satisfies SendOutcome;
      case "retry":
      case "waitsForSlot":
        return sendLater;
      default:
        yield* Effect.logWarning("supervisor: a thread could not be told", {
          key: entry.key,
          threadId: to,
          result: result.type,
        });
        return { type: "refused" } satisfies SendOutcome;
    }
  });

  /** Lists a level 3 entry on "Waiting on you"; a refused or failed record is tried next tick. */
  const list = Effect.fn("Supervisor.list")(function* (entry: LedgerEntry, now: number) {
    const threadId = stepThread(entry);
    if (threadId === null) return { ...entry, state: "listed" } satisfies LedgerEntry;
    const text = stepText(entry);
    const result = yield* steps
      .update<RecordStepResult>((records) => {
        const recorded = recordStep(records, {
          threadId,
          ...text,
          now,
          newId: stepIdOf(entry.key),
        });
        return recorded.type === "recorded"
          ? { records: recorded.records, answer: recorded }
          : { records: null, answer: recorded };
      })
      .pipe(Effect.catch((reason) => Effect.succeed({ type: "refused", reason } as const)));
    if (result.type === "refused") {
      if (!refusedSteps.has(entry.key)) {
        refusedSteps.add(entry.key);
        yield* Effect.logWarning("supervisor: an event could not be listed on Waiting on you", {
          key: entry.key,
          reason: result.reason,
        });
      }
      return entry;
    }
    return { ...entry, state: "listed", step: result.record.id } satisfies LedgerEntry;
  });

  /** A handled event's step leaves "Waiting on you"; one a person settled stays as it is. */
  const unlist = (entry: LedgerEntry, now: number) => {
    const threadId = stepThread(entry);
    if (entry.step === undefined || threadId === null) return Effect.void;
    const id = entry.step;
    return steps
      .update((records) => {
        const settled = settleStep(records, { id, by: { kind: "thread", threadId }, now });
        return { records: settled.type === "settled" ? settled.records : null, answer: undefined };
      })
      .pipe(Effect.ignore);
  };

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

  /** None without a file, then written; one that is there but unreadable fails, never written over. */
  const readReportCheckSince = Effect.fn("Supervisor.readReportCheckSince")(function* (
    now: number,
  ) {
    const text = yield* fs.readFileString(reportCheckPath).pipe(
      Effect.catchIf(
        (error) => error.reason._tag === "NotFound",
        () => Effect.undefined,
      ),
    );
    if (text !== undefined) return (yield* decodeReportCheckSince(text)).since;
    const contents = yield* encodeReportCheckSince({ version: 1, since: now });
    yield* writeFile(reportCheckPath, `${contents}\n`);
    return now;
  });

  /** The text of the run's last assistant message. */
  const runReport = (thread: string, run: string) =>
    threads
      .getThreadRecords(ThreadId.make(thread), ["messages"], {
        messageRunIds: [RunId.make(run)],
        messageRoles: ["assistant"],
      })
      .pipe(
        Effect.map(
          ({ messages }) => messages.findLast((message) => message.text.trim() !== "")?.text ?? "",
        ),
      );

  /** The PR the report names, as the forge shows it now; a PR it does not have is not found. */
  const readPullRequest = Effect.fn("Supervisor.readPullRequest")(function* (
    projectId: string,
    named: { readonly host: string; readonly repository: string; readonly number: number },
  ) {
    const pr = { host: named.host, repository: named.repository, number: named.number };
    const summary = yield* pullRequestService
      .summary({ projectId: ProjectId.make(projectId), ...pr }, { bypassCache: true })
      .pipe(
        Effect.catchIf(
          (error) => error._tag === "PullRequestOperationError" && error.reason === "not-found",
          () => Effect.succeed(null),
        ),
      );
    if (summary === null) return { found: false } satisfies PullRequestFacts;
    const pushes = yield* headLedger.pushes(pr);
    return {
      found: true,
      head: summary.headSha ?? null,
      checks: summary.checksState ?? null,
      earlierHeads: pushes.map((push) => push.head),
    } satisfies PullRequestFacts;
  });

  /**
   * A comment the report names by URL, and the login this machine reads it as. A URL no tracker
   * here reads, or a comment beyond the pages read, gives no facts.
   */
  const readComment = Effect.fn("Supervisor.readComment")(function* (
    projectId: string,
    comment: { readonly id: string; readonly url: string },
  ) {
    // GitHub keeps a pull request's conversation as its issue's comments.
    const issueUrl = comment.url.split("#")[0]!.replace(/\/pull\/(\d+)/u, "/issues/$1");
    const resolved = yield* Effect.option(issues.resolveUrl(issueUrl, ProjectId.make(projectId)));
    if (Option.isNone(resolved)) return undefined;
    const { projectId: owner, tracker, host, scope, key } = resolved.value;
    const ref = { projectId: owner, tracker, host, scope, key };
    const detail =
      resolved.value.issue ??
      (yield* issues.detail(ref).pipe(
        Effect.catchIf(
          (error) => error._tag === "IssueOperationError" && error.reason === "not-found",
          () => Effect.succeed(null),
        ),
      ));
    if (detail === null) return { facts: { found: false } satisfies CommentFacts, login: null };
    if (detail.commentsUnavailable === true) return undefined;
    const named = (entry: { readonly id: string; readonly url: string | null }) =>
      entry.id === comment.id || entry.url?.endsWith(`#issuecomment-${comment.id}`) === true;
    let page = { comments: detail.comments, nextCursor: detail.commentsCursor };
    for (let read = 0; ; read += 1) {
      const found = page.comments.find(named);
      if (found !== undefined) {
        return {
          facts: {
            found: true,
            author: found.author?.login ?? null,
            createdAt: found.createdAt,
          } satisfies CommentFacts,
          login: detail.viewer,
        };
      }
      if (page.nextCursor === null) {
        return { facts: { found: false } satisfies CommentFacts, login: detail.viewer };
      }
      if (read === COMMENT_PAGES) return undefined;
      page = yield* issues.comments({ ...ref, cursor: page.nextCursor });
    }
  });

  /**
   * A task's report and the records it names, read once per run end. Undefined: a read failed,
   * so it is read again on the next tick.
   */
  const checkedReport = Effect.fn("Supervisor.checkedReport")(
    function* (input: {
      readonly task: string;
      readonly run: string;
      /** The child thread here; null for a linked child, whose report is the task's result. */
      readonly thread: string | null;
      readonly endedAt: number | null;
      readonly projectId: string | undefined;
    }) {
      const cacheKey = `${input.task}\n${input.run}`;
      if (reportsRead.has(cacheKey)) return reportsRead.get(cacheKey)!;
      const since = reportCheckSince;
      if (since === undefined) return undefined;
      const skip = () => {
        reportsRead.set(cacheKey, null);
        return null;
      };
      // A run that ended before reports were checked is never judged by the check.
      const before = (endedAt: number | null) => endedAt === null || endedAt < since;
      if (input.thread !== null && before(input.endedAt)) return skip();
      const row = yield* tasksStore.taskReport(input.task);
      if (row === null) return undefined;
      if (
        input.thread === null &&
        before(row.completedAt === null ? null : Date.parse(row.completedAt))
      ) {
        return skip();
      }
      const report =
        input.thread === null ? (row.result ?? "") : yield* runReport(input.thread, input.run);
      const claims = parseReport(report);
      const projectId = input.projectId;
      if (report.trim() === "" || projectId === undefined) return skip();
      const pr = claims.pr === undefined ? undefined : yield* readPullRequest(projectId, claims.pr);
      const comments = new Map<string, CommentFacts>();
      let login: string | null = null;
      for (const comment of claims.comments) {
        const read = yield* readComment(projectId, comment);
        if (read === undefined) continue;
        comments.set(comment.id, read.facts);
        login ??= read.login;
      }
      const checked: SourceReport = {
        task: input.task,
        run: input.run,
        report,
        brief: row.prompt,
        records: {
          ...(pr === undefined ? {} : { pr }),
          comments,
          login,
          startedAt: row.startedAt,
        },
      };
      reportsRead.set(cacheKey, checked);
      return checked;
    },
    Effect.orElseSucceed(() => undefined),
  );

  const tickOnce = Effect.fn("Supervisor.tick")(function* () {
    // Counted while the setting is off too, so the ledger sees that ticks are missing.
    tick += 1;
    const beat = yield* Clock.currentTimeMillis;
    yield* encodeHeartbeat({
      version: 1,
      writtenAt: DateTime.formatIso(DateTime.makeUnsafe(beat)),
      intervalSeconds: Math.ceil((intervalMs * HEARTBEAT_INTERVALS) / 1000),
    }).pipe(
      Effect.flatMap((text) => writeFile(heartbeatPath, `${text}\n`)),
      Effect.ignore,
    );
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
    if (ledger === undefined) ledger = yield* readLedger;
    const entries = ledger;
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
      // The threads told: the ladder reads whether their turn ended.
      ...entries.flatMap((entry) => entry.told.slice(-1)),
    ]);

    const shells: SourceThread[] = [];
    const unreadThreads = new Set<string>();
    const runs: Array<Omit<SourceRun, "finalMessage">> = [];
    const runEnds = new Map<string, number | null>();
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
            runEnds.set(
              run.id,
              run.completedAt == null ? null : DateTime.toEpochMillis(run.completedAt),
            );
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

    // Reports checked against the records (fork issue 810): each task's newest ended run with a
    // report, or a linked child's stored result.
    if (reportCheckSince === undefined) {
      reportCheckSince = yield* readReportCheckSince(wall).pipe(quiet(undefined));
    }
    const projectOfThread = new Map(shells.map((shell) => [shell.id, shell.projectId]));
    const withReport = new Set(fullRuns.filter((run) => run.finalMessage).map((run) => run.id));
    const reportCandidates = [
      ...tasks.flatMap((task) =>
        task.child === null
          ? []
          : fullRuns
              .filter(
                (run) =>
                  run.thread === task.child &&
                  withReport.has(run.id) &&
                  (run.task === null || run.task === task.id),
              )
              .map((run) => ({
                task: task.id,
                run: run.id,
                thread: run.thread,
                endedAt: runEnds.get(run.id) ?? null,
                projectId: projectOfThread.get(run.thread),
              })),
      ),
      ...tasks.flatMap((task) =>
        task.child !== null || task.remote === undefined || !task.result
          ? []
          : [
              {
                task: task.id,
                run: task.remote.runId ?? `${task.id}#remote`,
                thread: null,
                endedAt: null,
                projectId: projectOfThread.get(task.parent),
              },
            ],
      ),
    ];
    const checkedKeys = new Set(reportCandidates.map((entry) => `${entry.task}\n${entry.run}`));
    for (const key of reportsRead.keys()) if (!checkedKeys.has(key)) reportsRead.delete(key);
    const reports = (yield* Effect.forEach(reportCandidates, checkedReport)).flatMap((entry) =>
      entry == null ? [] : [entry],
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
    // A run whose tool call waits for the update barrier is not silent: no reading, no sample.
    const heldThreads = heldAtUpdateBarrier().threadIds;
    yield* Effect.forEach(
      running,
      (run) =>
        Effect.gen(function* () {
          const scope = scopeOf.get(run.thread);
          if (scope === undefined || heldThreads.has(run.thread)) return;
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
      reports,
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
    const dry = rowLedger.update(judged.events, {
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

    // The ladder: a told thread as this tick read it, and the thread a person reads for it.
    const threadsNow = new Map(snapshot.threads.map((record) => [record.id, record]));
    const newestRun = new Map(snapshot.runs.map((entry) => [entry.thread, entry]));
    const threadNow = (id: string): ThreadNow => {
      if (unreadThreads.has(id)) return { kind: "unread" };
      const record = threadsNow.get(id);
      if (record === undefined || record.status !== "open") return { kind: "gone" };
      const newestOne = newestRun.get(id);
      const state = judged.states.get(id)?.kind;
      return {
        kind: "live",
        run:
          newestOne === undefined
            ? null
            : { id: newestOne.id, running: newestOne.status === "running" },
        stuck: state === "dead" || state === "silent",
      };
    };
    const known = new Set(entries.map((entry) => entry.key));
    const climbFrom = new Set([
      ...entries
        .filter(
          (entry) =>
            entry.level === 1 &&
            (entry.state === "refused" ||
              (entry.state === "sent" && overdue(entry, threadNow(entry.told.at(-1)!)))),
        )
        .flatMap((entry) => entry.told.slice(-1)),
      ...dry.rows
        .filter((row) => row.wouldSend && row.notify === undefined && !known.has(row.key))
        .flatMap((row) => row.threads.slice(0, 1)),
    ]);
    const aboveOf = new Map<string, string | null>();
    for (const id of climbFrom) aboveOf.set(id, yield* above(id));
    const openSteps = yield* steps.read.pipe(
      Effect.map((read) =>
        read.ok
          ? new Set(read.records.filter((step) => step.state === "open").map((step) => step.id))
          : null,
      ),
    );
    const stepped = stepLadder(entries, {
      now: wall,
      rows: dry.rows,
      complete: unread.length === 0,
      thread: threadNow,
      above: (id) => aboveOf.get(id) ?? null,
      openSteps,
    });
    // The sends are in the file before they go: a restart sends them again with the same ids.
    yield* saveLedger(stepped);
    ledger = stepped;
    const acted = yield* Effect.forEach(stepped, (entry) =>
      Effect.gen(function* () {
        if (entry.state === "sending") {
          const to = entry.told.at(-1)!;
          return afterSend(entry, yield* send(entry, threadNow(to)), wall);
        }
        if (entry.state === "listing") return yield* list(entry, wall);
        if (entry.state === "cleared" && entry.step !== undefined && openSteps?.has(entry.step)) {
          yield* unlist(entry, wall);
        }
        return entry;
      }),
    );
    yield* saveLedger(acted);
    ledger = acted;

    const owed = acted
      .filter((entry) => entry.state === "listing" || entry.state === "listed")
      .toSorted((a, b) => a.at - b.at)
      .slice(0, MAX_ALERTS);
    const alerts = owed.map((entry) => {
      const text = stepText(entry);
      return {
        key: entry.key,
        text: `${text.step} ${text.why}`,
        since: DateTime.formatIso(DateTime.makeUnsafe(entry.at)),
      };
    });
    yield* writeFile(alertsPath, `${yield* encodeAlerts({ version: 1, alerts })}\n`);

    const toldOf = new Map(acted.map((entry) => [entry.key, entry]));
    const rows = dry.rows.map((row): ForkSupervisorRow => {
      const entry = toldOf.get(row.key);
      return entry === undefined || entry.state === "sending" || entry.state === "refused"
        ? row
        : { ...row, level: entry.level, told: entry.told };
    });
    const contents = yield* encodeDryRun({ ...dry, dryRun: false, rows });
    yield* writeFile(filePath, `${contents}\n`);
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
    Layer.mergeAll(
      DelegatedResultsStore.layer,
      ProjectionStore.layer,
      HeadLedger.layer,
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      PromptIndex.layer,
    ),
  ),
);
