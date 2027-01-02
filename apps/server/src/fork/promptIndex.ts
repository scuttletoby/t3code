/**
 * Fork (issue 808): every open person prompt of every thread here, and linked machines' that lead
 * here, with the thread a person reads for it. A step a thread recorded with `needs_you_step` is
 * one too (kind `step`, issue 2269), shown in its chat and its direct starter. Derived on each read, keyed by machine + thread +
 * prompt id; only linked machines' last answers are held, in memory. Labels only; wakes no agent.
 */
import {
  AuthOrchestrationReadScope,
  type EnvironmentId,
  type MirrorEntry,
  MirrorKind,
  PROMPT_INDEX_PATH,
  type PromptIndex,
  type PromptIndexReading,
  type ProjectId,
  ThreadId,
  type ThreadRoles,
} from "@t3tools/contracts";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";
import {
  FetchHttpClient,
  HttpClient,
  HttpClientRequest,
  HttpRouter,
  HttpServerRequest,
  HttpServerResponse,
} from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as LaneStore from "./lanes/LaneStore.ts";
import * as LocalTaskPrompts from "./localTaskPrompts.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";
import { inactiveThread, stepFields, type StepRecord } from "./needsYou/needsYouSteps.ts";
import { WHY_MAX } from "./needsYou/ownerAsk.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";
import { makeProjectTitles, noProjectTitles, type ProjectTitles } from "./projectTitles.ts";
import {
  type ChainThread,
  READING_CHAIN_MAX,
  type Reading,
  type ReadingWorld,
  cardReader,
  readingFrom,
  readingThread,
} from "./readingThread.ts";
import { foldText, PROMPT_ID } from "./remoteTaskPrompts.ts";
import * as ThreadStarters from "./threadStarters.ts";

/** A linked machine's own prompts whose chain leads to the caller: its link token only. */
export const PROMPT_INDEX_PEER_PATH = "/api/fork/prompt-index-peer";
/**
 * The query a caller that reads `step` prompts adds. A build without it is never sent one: its
 * answer decoder knows only the kinds it was built with, so one step would refuse the whole answer.
 */
export const PEER_WITH_STEPS = "with=steps";

/** Threads with open prompts read per index, newest first: more is not a real fleet. */
const MAX_THREADS = 100;
/** Prompts one linked machine may report; more is refused, as remoteTaskPrompts does. */
const MAX_PEER_PROMPTS = 200;
/** Threads one walk visits at most; each walk (one per asking or entry thread) has its own. */
const MAX_WALK_READS = 4 * READING_CHAIN_MAX;
const LABEL_MAX = 80;
const READ_CONCURRENCY = 4;
/** A linked machine's answer is used again for this long: every open view reads the index. */
const PEER_FRESH = Duration.seconds(5);
const PEER_TIMEOUT = Duration.seconds(10);
/** One index read serves every view that asks within this long. */
const SHARED_READ = Duration.seconds(2);

/** One open prompt of a thread, as a card names it. */
export interface IndexedPrompt {
  readonly threadId: ThreadId;
  readonly title: string;
  readonly kind: MirrorKind;
  readonly promptId: string;
  /** A secret's or pairing card's label, an approval's kind, a step's text; never a value. */
  readonly label: string | null;
  /** A step's reason, in the agent's words. */
  readonly why?: string;
  readonly link?: string;
  readonly code?: string;
  /** When it was asked (ms). */
  readonly since?: number;
  /** A linked machine's project title; a prompt here gets its own from the thread. */
  readonly project?: string;
}

const askedSince = (
  records: Pick<LocalTaskPrompts.ChildRecords, "runtimeRequests" | "turnItems">,
) =>
  new Map<string, number>([
    ...records.runtimeRequests.map(
      (request) => [request.id, DateTime.toEpochMillis(request.createdAt)] as const,
    ),
    ...records.turnItems.flatMap((item) =>
      item.startedAt == null ? [] : [[item.id, DateTime.toEpochMillis(item.startedAt)] as const],
    ),
  ]);

/** A thread's open prompts, one per card. */
const indexedPrompts = (
  thread: { readonly id: ThreadId; readonly title: string },
  prompts: LocalTaskPrompts.LocalTaskPrompts,
  asked: ReadonlyMap<string, number>,
): ReadonlyArray<IndexedPrompt> => {
  const of = (kind: MirrorKind, promptId: string, label: string | null): IndexedPrompt => {
    const since = asked.get(promptId);
    return {
      threadId: thread.id,
      title: thread.title,
      kind,
      promptId,
      label,
      ...(since === undefined ? {} : { since }),
    };
  };
  return [
    ...prompts.questions.map((question) => of("question", question.requestId, null)),
    ...prompts.approvals.map((approval) => of("approval", approval.requestId, approval.kind)),
    ...prompts.secrets.map((secret) => of("secret", secret.itemId, secret.label)),
    ...prompts.pairings.map((pairing) => of("pairing", pairing.itemId, pairing.label)),
  ];
};

/** What the walk reads, effectfully; {@link loadWorld} reads it once into a {@link ReadingWorld}. */
export interface WalkSources {
  readonly here: EnvironmentId;
  readonly thread: (
    threadId: ThreadId,
  ) => Effect.Effect<(ChainThread & { readonly title: string }) | null>;
  readonly startedBy: (threadId: ThreadId) => Effect.Effect<ThreadStarters.ThreadStarter | null>;
  /** A project's lanes: lane thread → the thread that started the lane. */
  readonly laneStarters: (projectId: ProjectId) => Effect.Effect<ReadonlyMap<ThreadId, ThreadId>>;
  readonly roles: Pick<ThreadRoles, "assistant" | "orchestrators" | "subOrchestrators">;
  readonly linked: (environmentId: EnvironmentId) => boolean;
}

export interface LoadedWorld extends ReadingWorld {
  readonly title: (threadId: ThreadId) => string | null;
  readonly unavailable?: boolean;
}

/**
 * Reads every thread a walk may reach (each edge, the fallbacks), then the world. The role threads
 * come first, then each walk from `local` (this machine's asking threads), then from `entries`
 * (where linked machines' chains enter here). Each walk has its own budget, so however many entry
 * threads a linked machine reports, this machine's own cards still find their thread.
 */
const loadWorld = Effect.fn("PromptIndex.loadWorld")(function* (
  sources: WalkSources,
  local: Iterable<ThreadId>,
  entries: Iterable<ThreadId>,
  directOnly = false,
) {
  const threads = new Map<ThreadId, (ChainThread & { readonly title: string }) | null>();
  const starters = new Map<ThreadId, ThreadStarters.ThreadStarter | null>();
  const lanes = new Map<ProjectId, ReadonlyMap<ThreadId, ThreadId>>();
  const { roles, here } = sources;
  const isLocal = (environmentId: EnvironmentId | null | undefined) =>
    environmentId == null || environmentId === here;
  /** A thread, read once per index read, with its starter and its project's lanes. */
  const readThread = Effect.fnUntraced(function* (threadId: ThreadId) {
    if (threads.has(threadId)) return threads.get(threadId)!;
    const thread = yield* sources.thread(threadId);
    threads.set(threadId, thread);
    if (thread === null) return null;
    starters.set(threadId, yield* sources.startedBy(threadId));
    if (!lanes.has(thread.projectId)) {
      lanes.set(thread.projectId, yield* sources.laneStarters(thread.projectId));
    }
    return thread;
  });
  /** One walk: at most MAX_WALK_READS threads from `start`, read or already read. */
  const walk = Effect.fnUntraced(function* (start: ThreadId) {
    const visited = new Set<ThreadId>();
    const queue = [start];
    while (queue.length > 0 && visited.size < MAX_WALK_READS) {
      const threadId = queue.shift()!;
      if (visited.has(threadId)) continue;
      visited.add(threadId);
      const thread = yield* readThread(threadId);
      if (thread === null || (directOnly && threadId !== start)) continue;
      const starter = starters.get(threadId) ?? null;
      for (const next of [
        directOnly ? null : roles.subOrchestrators?.[threadId],
        starter !== null && isLocal(starter.environmentId) ? starter.threadId : null,
        thread.delegatedFrom !== null && isLocal(thread.delegatedFrom.environmentId)
          ? thread.delegatedFrom.threadId
          : null,
        thread.parentThreadId,
        lanes.get(thread.projectId)?.get(threadId),
      ]) {
        if (next != null && !visited.has(next)) queue.push(next);
      }
    }
  });
  // The fallbacks a broken chain reads; few, one per project and the assistant.
  if (!directOnly) {
    for (const role of [
      ...Object.values(roles.orchestrators),
      ...(roles.assistant === null ? [] : [roles.assistant]),
    ]) {
      yield* readThread(role);
    }
  }
  for (const start of new Set(local)) yield* walk(start);
  for (const entry of new Set(entries)) yield* readThread(entry);
  return {
    here,
    thread: (threadId) => threads.get(threadId) ?? null,
    startedBy: (threadId) => starters.get(threadId) ?? null,
    laneStartedBy: (threadId) => {
      const projectId = threads.get(threadId)?.projectId;
      return projectId === undefined ? null : (lanes.get(projectId)?.get(threadId) ?? null);
    },
    roles,
    linked: sources.linked,
    title: (threadId) => threads.get(threadId)?.title ?? null,
  } satisfies LoadedWorld;
});

/** A linked machine's prompt whose chain leads here, to `readingThreadId` (the first thread here). */
export interface PeerPrompt extends IndexedPrompt {
  readonly readingThreadId: ThreadId;
  readonly direct?: boolean;
}

/** What a linked machine reported, as this machine holds it. */
export interface PeerFound {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  /** `offline`: its last answer, kept in memory since it stopped answering. */
  readonly status: "open" | "offline";
  readonly unavailable?: boolean;
  readonly prompts: ReadonlyArray<PeerPrompt>;
}

export interface IndexEntry {
  readonly entry: MirrorEntry;
  readonly reading: Reading;
}

/** A step's whole text shows on its card; other labels are short. */
const labelMax = (kind: MirrorKind) => (kind === "step" ? 300 : LABEL_MAX);

const fold = (text: string | null | undefined, max = LABEL_MAX) => {
  if (text === null || text === undefined) return null;
  const line = foldText(text, max);
  return line === "" ? null : line;
};

/** The index over what was read: this machine's prompts and linked machines' that lead here. */
const buildIndex = (input: {
  readonly local: ReadonlyArray<IndexedPrompt>;
  readonly peers: ReadonlyArray<PeerFound>;
  readonly world: ReadingWorld;
  readonly projects?: ReadonlyMap<ProjectId, string>;
}): ReadonlyArray<IndexEntry> => {
  const { world } = input;
  const card = (
    prompt: IndexedPrompt,
    machine: MirrorEntry["machine"],
    status: "open" | "offline",
    projectTitle: string | undefined,
  ): MirrorEntry => {
    const why = fold(prompt.why, WHY_MAX);
    const project = fold(projectTitle);
    return {
      taskId: null,
      task: fold(prompt.title),
      machine,
      childThreadId: prompt.threadId,
      promptId: prompt.promptId,
      kind: prompt.kind,
      label: fold(prompt.label, labelMax(prompt.kind)),
      ...stepFields(prompt),
      ...(why === null ? {} : { why }),
      ...(project === null ? {} : { project }),
      ...(prompt.since === undefined ? {} : { since: prompt.since }),
      status,
      reason: null,
    };
  };
  const local = input.local.flatMap((prompt): ReadonlyArray<IndexEntry> => {
    const asking = world.thread(prompt.threadId);
    return asking === null || asking.deleted || asking.archived
      ? []
      : [
          {
            entry: card(prompt, null, "open", input.projects?.get(asking.projectId)),
            reading: cardReader(asking, world),
          },
        ];
  });
  const remote = input.peers.flatMap((peer) =>
    peer.prompts.map((prompt): IndexEntry => {
      const target = world.thread(prompt.readingThreadId);
      return {
        entry: card(
          prompt,
          { environmentId: peer.environmentId, label: peer.label },
          peer.status,
          prompt.project,
        ),
        reading:
          prompt.direct && peer.status === "open" && target && !target.archived && !target.deleted
            ? {
                type: "thread",
                environmentId: world.here,
                threadId: prompt.readingThreadId,
                via: "chain",
                broken: null,
              }
            : { type: "waiting_list", broken: "missing" },
      };
    }),
  );
  return [...local, ...remote];
};

const keyOf = (here: EnvironmentId, entry: Pick<MirrorEntry, "machine" | "childThreadId">) =>
  `${entry.machine?.environmentId ?? here}\u0000${entry.childThreadId}`;

/**
 * The index cards a thread here shows: prompts whose reading thread it is, less its own (its view
 * shows them) and its open tasks' threads (the task cards cover them), each prompt once. A step
 * shows even then: neither a thread's view nor a task card shows one.
 */
export const cardsFor = (
  index: ReadonlyArray<IndexEntry>,
  here: EnvironmentId,
  threadId: ThreadId,
  taskEntries: ReadonlyArray<MirrorEntry>,
  taskThreads: ReadonlyArray<Pick<MirrorEntry, "machine" | "childThreadId">>,
): ReadonlyArray<MirrorEntry> => {
  const covered = new Set([
    keyOf(here, { machine: null, childThreadId: threadId }),
    ...taskThreads.map((task) => keyOf(here, task)),
  ]);
  const seen = new Set(
    taskEntries.map((entry) => `${keyOf(here, entry)}\u0000${entry.promptId ?? ""}`),
  );
  return index.flatMap(({ entry, reading }) => {
    if (entry.status !== "open") return [];
    const ownStep =
      entry.machine === null && entry.kind === "step" && entry.childThreadId === threadId;
    if (
      !ownStep &&
      (reading.type !== "thread" || reading.environmentId !== here || reading.threadId !== threadId)
    )
      return [];
    if (entry.kind !== "step" && covered.has(keyOf(here, entry))) return [];
    const key = `${keyOf(here, entry)}\u0000${entry.promptId ?? ""}`;
    if (seen.has(key)) return [];
    seen.add(key);
    return [entry];
  });
};

/** The page's rows: every prompt once, with where it shows. */
const pageOf = (
  index: ReadonlyArray<IndexEntry>,
  world: Pick<LoadedWorld, "here" | "title" | "unavailable">,
): PromptIndex => {
  const seen = new Set<string>();
  const entries = index.flatMap(({ entry, reading }) => {
    const key = `${keyOf(world.here, entry)}\u0000${entry.promptId ?? ""}`;
    if (seen.has(key)) return [];
    seen.add(key);
    const shown: PromptIndexReading =
      reading.type === "waiting_list"
        ? null
        : {
            environmentId: reading.environmentId,
            threadId: reading.threadId,
            title: reading.environmentId === world.here ? world.title(reading.threadId) : null,
          };
    return [{ entry, reading: shown }];
  });
  return { entries, ...(world.unavailable ? { unavailable: true } : {}) };
};

/**
 * Threads here, not archived or deleted, with a pending request or waiting card. One extra detects
 * truncation. Starts from the few open prompts: asking every thread for its own costs seconds on a
 * large database.
 */
export const threadsWithOpenPrompts = Effect.fn("PromptIndex.threadsWithOpenPrompts")(function* () {
  const sql = yield* SqlClient.SqlClient;
  const rows = yield* sql<{ readonly thread_id: string }>`
    SELECT t.thread_id FROM (
      SELECT request.thread_id FROM orchestration_v2_projection_runtime_requests request
        INDEXED BY orchestration_v2_projection_requests_recovery_idx
      WHERE request.status = 'pending'
      UNION
      SELECT item.thread_id FROM orchestration_v2_projection_turn_items item
        INDEXED BY orchestration_v2_projection_turn_items_active_run_idx
      -- The index's own condition, then the one this needs.
      WHERE item.status IN ('pending', 'running', 'waiting') AND item.status = 'waiting'
        AND item.type IN ('secret_request', 'link_request')
    ) AS prompted
    CROSS JOIN orchestration_v2_projection_threads t ON t.thread_id = prompted.thread_id
    WHERE t.deleted_at IS NULL AND t.archived_at IS NULL
    ORDER BY t.updated_at DESC
    LIMIT ${MAX_THREADS + 1}
  `;
  return rows.map((row) => ThreadId.make(row.thread_id));
}, NodeSqliteClient.readOnly);

type Threads = Pick<
  ThreadManagement.ThreadManagementService["Service"],
  "getThreadShell" | "getThreadRecords" | "ensureLegacyTranscript"
>;

/** Resolve request nodes and their runs in the same snapshot as the pending cards. */
export const readPromptRecords = (
  threads: Pick<Threads, "getThreadRecords" | "ensureLegacyTranscript">,
  sql: SqlClient.SqlClient | undefined,
  threadId: ThreadId,
) => {
  const filter = {
    runtimeRequestStatuses: ["pending"],
    turnItemTypes: ["secret_request", "link_request"],
    turnItemStatuses: ["pending", "running", "waiting"],
  } as const;
  // A reader with custom candidates and no SQL service can only take a single snapshot.
  if (sql === undefined) {
    return threads.getThreadRecords(
      threadId,
      ["runs", "nodes", "runtimeRequests", "turnItems"],
      filter,
    );
  }
  const read = Effect.gen(function* () {
    const records = yield* threads.getThreadRecords(
      threadId,
      ["runtimeRequests", "turnItems"],
      filter,
    );
    const nodeIds = [
      ...new Set(
        records.runtimeRequests
          .filter((request) => request.responseCapability.type === "live")
          .map((request) => request.nodeId),
      ),
    ];
    const nodes =
      nodeIds.length === 0
        ? []
        : (yield* threads.getThreadRecords(threadId, ["nodes"], { nodeIds })).nodes;
    // A pairing outlives its run. Only pending secrets need their item's run, and the
    // card's own status (also on older rows) is what promptsInRuns checks.
    const runIds = new Set(nodes.map((node) => node.runId).filter((id) => id !== null));
    for (const item of records.turnItems) {
      if (
        item.type === "secret_request" &&
        item.secretStatus === "pending" &&
        item.runId !== null
      ) {
        runIds.add(item.runId);
      }
    }
    const runs =
      runIds.size === 0
        ? []
        : (yield* threads.getThreadRecords(threadId, ["runs"], { runIds: [...runIds] })).runs;
    return { ...records, nodes, runs };
  });
  // A legacy transcript may need writes before the first read.
  return threads
    .ensureLegacyTranscript(threadId)
    .pipe(Effect.andThen(sql.withTransaction(read).pipe(NodeSqliteClient.readOnly)));
};

/** A thread's open prompts here (every run not ended); none for a thread archived or deleted. */
const promptsOfThread = (
  threads: Threads,
  sql: SqlClient.SqlClient | undefined,
  threadId: ThreadId,
) =>
  readPromptRecords(threads, sql, threadId).pipe(
    Effect.map((records) =>
      records.thread.archivedAt !== null || records.thread.deletedAt !== null
        ? []
        : indexedPrompts(
            records.thread,
            LocalTaskPrompts.promptsInRuns(records, LocalTaskPrompts.openRuns(records)),
            askedSince(records),
          ),
    ),
    // One thread that cannot be read leaves the others' cards.
    Effect.catchCause((cause) =>
      Effect.logWarning("prompt index: a thread's prompts cannot be read", {
        threadId,
        cause,
      }).pipe(Effect.as(null)),
    ),
  );

/** Preserve every verified row. Missing reads and the lookahead row make the list partial. */
const readBatch = <A>(
  items: ReadonlyArray<A> | null,
  read: (item: A) => Effect.Effect<ReadonlyArray<IndexedPrompt> | null>,
) =>
  Effect.forEach((items ?? []).slice(0, MAX_THREADS), read, { concurrency: READ_CONCURRENCY }).pipe(
    Effect.map((found) => ({
      unavailable: items === null || items.length > MAX_THREADS || found.includes(null),
      prompts: found.flatMap((rows) => rows ?? []),
    })),
  );

/** A gone chat has no step. A failed lookup cannot establish that. */
const stepPrompts = (threads: Threads, record: StepRecord) => {
  if (!PROMPT_ID.test(record.threadId)) return Effect.succeed(null);
  return threads.getThreadShell(ThreadId.make(record.threadId)).pipe(
    Effect.map((shell): ReadonlyArray<IndexedPrompt> =>
      shell === null || inactiveThread(shell)
        ? []
        : [
            {
              threadId: shell.id,
              title: shell.title,
              kind: "step",
              promptId: record.id,
              label: record.step,
              ...stepFields(record),
              why: record.why,
              since: record.createdAt,
            },
          ],
    ),
    Effect.catchCause((cause) =>
      Effect.logWarning("prompt index: a step's thread cannot be read", {
        threadId: record.threadId,
        cause,
      }).pipe(Effect.as(null)),
    ),
  );
};

/** Every open prompt here, the steps after the others. */
const localPrompts = (
  threads: Threads,
  sql: SqlClient.SqlClient | undefined,
  candidates: Effect.Effect<ReadonlyArray<ThreadId> | null>,
  steps: Effect.Effect<ReadonlyArray<StepRecord> | null>,
) =>
  Effect.all(
    [
      candidates.pipe(
        Effect.flatMap((ids) => readBatch(ids, (id) => promptsOfThread(threads, sql, id))),
      ),
      steps.pipe(
        Effect.flatMap((records) =>
          readBatch(
            records
              ?.filter((record) => record.state === "open")
              .toSorted((a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id)) ?? null,
            (record) => stepPrompts(threads, record),
          ),
        ),
      ),
    ],
    { concurrency: 2 },
  ).pipe(
    Effect.map(([cards, open]) => ({
      local: [...cards.prompts, ...open.prompts],
      unavailable: cards.unavailable || open.unavailable,
    })),
  );

/** The walk's reads over this server's services. */
const walkSources = (input: {
  readonly here: EnvironmentId;
  readonly threads: Threads;
  readonly starters: Option.Option<ThreadStarters.ThreadStarters["Service"]>;
  readonly lanes: Option.Option<LaneStore.LaneStore["Service"]>;
  readonly roles: WalkSources["roles"];
  readonly linked: (environmentId: EnvironmentId) => boolean;
}): WalkSources => ({
  here: input.here,
  roles: input.roles,
  linked: input.linked,
  thread: (threadId) =>
    input.threads.getThreadShell(threadId).pipe(
      Effect.map((shell) =>
        shell === null
          ? null
          : {
              id: shell.id,
              projectId: shell.projectId,
              title: shell.title,
              parentThreadId: shell.lineage.parentThreadId,
              fork: shell.lineage.relationshipToParent === "fork",
              delegatedFrom:
                shell.delegatedFrom == null
                  ? null
                  : {
                      environmentId: shell.delegatedFrom.environmentId,
                      threadId: shell.delegatedFrom.threadId,
                    },
              deleted: shell.deletedAt !== null,
              archived: shell.archivedAt !== null,
              linkSessionId: shell.linkOrigin?.sessionId ?? null,
            },
      ),
      // Read as missing: the walk falls back, never nowhere.
      Effect.orElseSucceed(() => null),
    ),
  startedBy: (threadId) =>
    Option.isSome(input.starters) ? input.starters.value.startedBy(threadId) : Effect.succeed(null),
  laneStarters: (projectId) =>
    Option.isNone(input.lanes)
      ? Effect.succeed(new Map())
      : input.lanes.value.board(projectId).pipe(
          Effect.map(
            (board) =>
              new Map(
                Object.values(board.lanes).flatMap((lane) =>
                  lane.startedBy === undefined ? [] : [[lane.threadId, lane.startedBy] as const],
                ),
              ),
          ),
          Effect.orElseSucceed(() => new Map()),
        ),
});

const PeerAnswer = Schema.Struct({
  unavailable: Schema.optionalKey(Schema.Boolean),
  prompts: Schema.Array(
    Schema.Struct({
      threadId: ThreadId,
      title: Schema.String,
      kind: MirrorKind,
      promptId: Schema.String,
      label: Schema.NullOr(Schema.String),
      link: Schema.optionalKey(Schema.String),
      code: Schema.optionalKey(Schema.String),
      why: Schema.optionalKey(Schema.String),
      project: Schema.optionalKey(Schema.String),
      since: Schema.optionalKey(Schema.Number),
      readingThreadId: ThreadId,
      direct: Schema.optionalKey(Schema.Boolean),
    }),
  ),
});
type PeerAnswer = typeof PeerAnswer.Type;
const decodePeerAnswer = Schema.decodeUnknownOption(PeerAnswer);

/** A linked machine's answer as this machine takes it: `null` (refused) for ids of another shape. */
const checkedAnswer = (answer: PeerAnswer): ReadonlyArray<PeerPrompt> | null => {
  if (answer.prompts.length > MAX_PEER_PROMPTS) return null;
  const ids = answer.prompts.flatMap((prompt) => [
    prompt.threadId,
    prompt.promptId,
    prompt.readingThreadId,
  ]);
  if (!ids.every((id) => PROMPT_ID.test(id))) return null;
  return answer.prompts.map((prompt) => ({
    ...prompt,
    title: foldText(prompt.title, LABEL_MAX),
    label: prompt.label === null ? null : foldText(prompt.label, labelMax(prompt.kind)),
    ...(prompt.why === undefined ? {} : { why: foldText(prompt.why, WHY_MAX) }),
  }));
};

export type PeerRead =
  | {
      readonly type: "known";
      readonly unavailable?: boolean;
      readonly prompts: ReadonlyArray<PeerPrompt>;
    }
  /** A version without the route, or an answer refused: it reports nothing, not offline. */
  | { readonly type: "none" }
  | { readonly type: "unreachable" };

/** Asks the linked machine `environmentId` which of its open prompts lead to this machine. */
export type ReadPeer = (environmentId: EnvironmentId) => Effect.Effect<PeerRead>;

const makePeerReader = (
  links: Pick<PeerLinks.PeerLinks["Service"], "resolve">,
  http: HttpClient.HttpClient,
  here: EnvironmentId,
): ReadPeer =>
  Effect.fn("fork.promptIndex.readPeer")(
    function* (environmentId) {
      const peer = yield* links.resolve(environmentId).pipe(Effect.option);
      if (Option.isNone(peer)) return { type: "unreachable" } as const;
      // Redirects are not followed: the token goes only to this address.
      const noRedirects = HttpClient.transform(http, (response) =>
        Effect.provideService(response, FetchHttpClient.RequestInit, { redirect: "manual" }),
      );
      const response = yield* noRedirects.execute(
        HttpClientRequest.get(
          `${peer.value.url}${PROMPT_INDEX_PEER_PATH}?environmentId=${encodeURIComponent(here)}&${PEER_WITH_STEPS}`,
        ).pipe(HttpClientRequest.bearerToken(peer.value.token), HttpClientRequest.acceptJson),
      );
      if (response.status === 503) return { type: "unreachable" } as const;
      if (response.status !== 200) return { type: "none" } as const;
      const answer = Option.flatMap(yield* response.json.pipe(Effect.option), decodePeerAnswer);
      if (Option.isNone(answer)) return { type: "none" } as const;
      const prompts = checkedAnswer(answer.value);
      return prompts === null
        ? ({ type: "none" } as const)
        : { type: "known" as const, prompts, unavailable: answer.value.unavailable === true };
    },
    (effect) =>
      effect.pipe(
        Effect.timeout(PEER_TIMEOUT),
        Effect.orElseSucceed((): PeerRead => ({ type: "unreachable" })),
      ),
  );

/** A link as stored now: a new pairing (a relink) has a new `linkedAt`, a renewal keeps it. */
interface LinkNow {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly linkedAt: string;
}

const linkKey = (link: LinkNow) => `${link.environmentId}\u0000${link.linkedAt}`;

/**
 * Linked machines' answers, per link (machine + pairing): used again while fresh; while a machine
 * does not answer, its last answer, marked offline. Memory only: after a restart an offline
 * machine shows nothing until it answers. A relink is another key, so it starts from nothing
 * even with no read in between; `keepOnly` forgets the links no longer stored.
 */
const peerMemory = (read: ReadPeer, fresh: Duration.Input = PEER_FRESH) => {
  const freshMs = Duration.toMillis(Duration.fromInputUnsafe(fresh));
  const answers = new Map<
    string,
    {
      readonly at: number;
      readonly prompts: ReadonlyArray<PeerPrompt>;
      readonly unavailable: boolean;
    }
  >();
  const failedAt = new Map<string, number>();
  const keepOnly = (links: ReadonlyArray<LinkNow>) => {
    const linked = new Set(links.map(linkKey));
    for (const key of [...answers.keys(), ...failedAt.keys()]) {
      if (linked.has(key)) continue;
      answers.delete(key);
      failedAt.delete(key);
    }
  };
  const ask = Effect.fn("PromptIndex.askPeer")(function* (
    peer: LinkNow,
  ): Effect.fn.Return<PeerFound> {
    const now = yield* Clock.currentTimeMillis;
    const key = linkKey(peer);
    const kept = answers.get(key);
    const failed = failedAt.get(key);
    const found = (
      status: "open" | "offline",
      prompts: ReadonlyArray<PeerPrompt>,
      unavailable = false,
    ) => ({
      unavailable,
      environmentId: peer.environmentId,
      label: peer.label,
      status,
      prompts,
    });
    if (failed !== undefined && now - failed < freshMs) {
      return found("offline", kept?.prompts ?? []);
    }
    if (kept !== undefined && failed === undefined && now - kept.at < freshMs) {
      return found("open", kept.prompts, kept.unavailable);
    }
    const result = yield* read(peer.environmentId);
    if (result.type === "unreachable") {
      failedAt.set(key, now);
      return found("offline", kept?.prompts ?? []);
    }
    failedAt.delete(key);
    if (result.type === "none") {
      answers.delete(key);
      failedAt.set(key, now);
      return found("offline", []);
    }
    const prompts = result.prompts;
    const unavailable = result.unavailable === true;
    answers.set(key, { at: now, prompts, unavailable });
    return found("open", prompts, unavailable);
  });
  return { ask, keepOnly };
};

type PeerPrompts = ReadonlyArray<PeerAnswer["prompts"][number]>;

/**
 * The prompts here a linked machine's index gets: those whose chain leads to `caller`. The caller
 * names itself, so a prompt counts only when both the thread that asks and the thread the chain
 * leaves here from are the asking link session's work (`linkOrigin`, as childPromptAnswer.ts ties
 * a link to its tasks): an edge such as a lane cannot carry the owner's own prompts to a link.
 */
const peerPrompts = (
  index: ReadonlyArray<IndexEntry>,
  world: ReadingWorld,
  caller: EnvironmentId,
  sessionId: string,
  withSteps: boolean,
): PeerPrompts =>
  index.flatMap(({ entry, reading: direct }) => {
    const asking = world.thread(entry.childThreadId);
    if (!asking) return [];
    // A descendant can still reach the linked inbox. Only its direct caller gets a chat card.
    const isDirect = direct.type === "thread" && direct.environmentId === caller;
    const reading = isDirect ? direct : readingThread(asking, world);
    return entry.machine === null &&
      entry.kind !== null &&
      (withSteps || entry.kind !== "step") &&
      entry.promptId !== null &&
      reading.type === "thread" &&
      reading.environmentId === caller &&
      reading.leaving !== undefined &&
      world.thread(entry.childThreadId)?.linkSessionId === sessionId &&
      world.thread(reading.leaving)?.linkSessionId === sessionId
      ? [
          {
            threadId: entry.childThreadId,
            title: entry.task ?? "",
            kind: entry.kind,
            promptId: entry.promptId,
            label: entry.label,
            ...(entry.why === undefined ? {} : { why: entry.why }),
            ...(entry.project === undefined ? {} : { project: entry.project }),
            ...(entry.since === undefined ? {} : { since: entry.since }),
            ...stepFields(entry),
            direct: isDirect,
            readingThreadId: reading.threadId,
          },
        ]
      : [];
  });

export interface PromptIndexReader {
  readonly here: EnvironmentId;
  /** The whole index with the world it was resolved in. */
  readonly read: Effect.Effect<{
    readonly index: ReadonlyArray<IndexEntry>;
    readonly world: LoadedWorld;
  }>;
  /** The thread a person reads for one thread here, read now (the supervisor's ladder). */
  readonly readingOf: (threadId: ThreadId) => Effect.Effect<Reading>;
}

/** Builds the reader over this server's services; a service a server lacks reads as none. */
export const makeReader = Effect.fn("PromptIndex.makeReader")(function* (options?: {
  readonly candidates?: Effect.Effect<ReadonlyArray<ThreadId>>;
  /** The steps recorded here (every state); by default the server's `needs-you-steps.json`. */
  readonly steps?: Effect.Effect<ReadonlyArray<StepRecord>>;
  readonly readPeer?: ReadPeer;
  readonly projectTitles?: ProjectTitles;
}) {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const settings = yield* ServerSettingsService;
  const here = yield* (yield* ServerEnvironment.ServerEnvironment).getEnvironmentId;
  const starters = yield* Effect.serviceOption(ThreadStarters.ThreadStarters);
  const lanes = yield* Effect.serviceOption(LaneStore.LaneStore);
  const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
  const http = yield* Effect.serviceOption(HttpClient.HttpClient);
  const sqlRead = yield* Effect.serviceOption(SqlClient.SqlClient);
  const candidates =
    options?.candidates ??
    (Option.isSome(sqlRead)
      ? threadsWithOpenPrompts().pipe(
          Effect.provideService(SqlClient.SqlClient, sqlRead.value),
          Effect.catchCause((cause) =>
            Effect.logWarning("prompt index: open prompts cannot be listed", { cause }).pipe(
              Effect.as(null),
            ),
          ),
        )
      : Effect.succeed([] as ReadonlyArray<ThreadId>));
  const steps =
    options?.steps ??
    (yield* makeNeedsYouStore).read.pipe(
      Effect.flatMap((read) =>
        read.ok
          ? Effect.succeed(read.records)
          : // The page names an unreadable file; the cards show the other prompts.
            Effect.logWarning("prompt index: the needs-you steps cannot be read", {
              issue: read.issue,
            }).pipe(Effect.as(null)),
      ),
    );
  const readPeer =
    options?.readPeer ??
    (Option.isSome(links) && Option.isSome(http)
      ? makePeerReader(links.value, http.value, here)
      : (): Effect.Effect<PeerRead> => Effect.succeed({ type: "none" }));
  const remembered = peerMemory(readPeer);
  /** The links stored now; none: they cannot be read now (not "no links"). */
  const linksNow: Effect.Effect<Option.Option<ReadonlyArray<LinkNow>>> = Option.isNone(links)
    ? Effect.succeedSome([])
    : links.value.names.pipe(
        Effect.flatMap((names) =>
          Effect.forEach(
            names,
            (name) =>
              links.value
                .get(name.environmentId)
                .pipe(
                  Effect.map((link) =>
                    Option.isNone(link)
                      ? []
                      : [{ ...name, linkedAt: DateTime.formatIso(link.value.linkedAt) }],
                  ),
                ),
            { concurrency: READ_CONCURRENCY },
          ),
        ),
        Effect.map((found) => Option.some(found.flat())),
        Effect.orElseSucceed(() => Option.none()),
      );

  const sourcesFor = Effect.fn("PromptIndex.sourcesFor")(function* (
    linked: ReadonlySet<EnvironmentId> | "any",
  ) {
    const roles = (yield* settings.getSettings.pipe(
      Effect.map((value) => value.threadRoles),
      Effect.orElseSucceed(() => ({ assistant: null, orchestrators: {} }) as const),
    )) as WalkSources["roles"];
    return walkSources({
      here,
      threads,
      starters,
      lanes,
      roles,
      linked: (environmentId) => linked === "any" || linked.has(environmentId),
    });
  });

  /** `linked`: the machines a chain may leave here to; `"any"` for a link's ask (filtered after). */
  const resolve = Effect.fn("PromptIndex.resolve")(function* (
    linked: ReadonlySet<EnvironmentId> | "any",
    peers: ReadonlyArray<PeerFound>,
  ) {
    const { local, unavailable } = yield* localPrompts(
      threads,
      Option.getOrUndefined(sqlRead),
      candidates,
      steps,
    );
    const world = yield* loadWorld(
      yield* sourcesFor(linked),
      local.map((prompt) => prompt.threadId),
      peers.flatMap((peer) =>
        peer.prompts.filter((prompt) => prompt.direct).map((prompt) => prompt.readingThreadId),
      ),
      linked !== "any",
    );
    const projects = yield* (options?.projectTitles ?? noProjectTitles)(
      local.flatMap((prompt) => world.thread(prompt.threadId)?.projectId ?? []),
    );
    return {
      index: buildIndex({ local, peers, world, projects }),
      world: {
        ...world,
        unavailable:
          unavailable || peers.some((peer) => peer.status === "offline" || peer.unavailable),
      },
    };
  });

  const readingOf = Effect.fn("PromptIndex.readingOf")(function* (threadId: ThreadId) {
    const found = yield* linksNow;
    const linked = new Set(
      Option.isNone(found) ? [] : found.value.map((link) => link.environmentId),
    );
    const world = yield* loadWorld(yield* sourcesFor(linked), [threadId], []);
    return readingFrom(threadId, world);
  });

  // Every open view reads the mirror: reads within a moment share one, as the page's do.
  const read = yield* Effect.cachedWithTTL(
    Effect.gen(function* () {
      const found = yield* linksNow;
      // Links that cannot be read now: no machine's kept answers are forgotten for it.
      if (Option.isNone(found)) {
        const result = yield* resolve(new Set(), []);
        return { ...result, world: { ...result.world, unavailable: true } };
      }
      remembered.keepOnly(found.value);
      const peers = yield* Effect.forEach(found.value, remembered.ask, {
        concurrency: READ_CONCURRENCY,
      });
      return yield* resolve(new Set(found.value.map((link) => link.environmentId)), peers);
    }),
    SHARED_READ,
  );

  // A link asks as often as it likes, naming any machine: every ask within a moment shares one
  // read (no key a caller chooses), and each is filtered to its own caller and session after it.
  const peerRead = yield* Effect.cachedWithTTL(resolve("any", []), SHARED_READ);
  /**
   * This machine's own prompts whose chain leads to `caller`, for that machine's index, asked over
   * the link session `sessionId`; `null` (refused): the caller named this machine. Steps only for
   * a caller that reads them (`withSteps`).
   */
  const forPeer = Effect.fn("PromptIndex.forPeer")(function* (
    caller: EnvironmentId,
    sessionId: string,
    withSteps: boolean,
  ): Effect.fn.Return<PeerAnswer | null> {
    if (caller === here) return null;
    const { index, world } = yield* peerRead;
    return {
      prompts: peerPrompts(index, world, caller, sessionId, withSteps),
      ...(world.unavailable ? { unavailable: true } : {}),
    };
  });

  // The web inbox already asks every connected machine. Resolve local requests and their
  // destinations here without probing every other server again (including offline peers).
  // Chat and the standalone HTTP index still need the full linked view.
  const localPage = yield* Effect.cachedWithTTL(
    Effect.gen(function* () {
      const links = yield* linksNow;
      const linked = new Set(
        Option.isNone(links) ? [] : links.value.map((link) => link.environmentId),
      );
      const { index, world } = yield* resolve(linked, []);
      return pageOf(index, { ...world, unavailable: world.unavailable || Option.isNone(links) });
    }),
    SHARED_READ,
  );
  return { reader: { here, read, readingOf } satisfies PromptIndexReader, forPeer, localPage };
});

const text = (body: string, status: number) =>
  HttpServerResponse.text(body, { status, headers: { "cache-control": "no-store" } });

const decodeEnvironmentId = Schema.decodeUnknownOption(Schema.String);

/** `GET /api/fork/prompt-index-peer`: a browser (it sends an Origin) or a non-link token gets 404. */
export const handlePeer = Effect.fn("fork.promptIndex.handlePeer")(function* (
  auth: Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateMcpClient">,
  forPeer: PromptIndexService["Service"]["forPeer"],
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  if (request.headers.origin !== undefined) return text("Not Found", 404);
  const client = yield* auth.authenticateMcpClient(request).pipe(Effect.option);
  if (Option.isNone(client) || !client.value.peerLink) return text("Not Found", 404);
  const query = new URL(request.url, "http://link.invalid").searchParams;
  const caller = decodeEnvironmentId(query.get("environmentId"));
  const withSteps = query.getAll("with").includes(PEER_WITH_STEPS.slice("with=".length));
  if (Option.isNone(caller) || !PROMPT_ID.test(caller.value)) {
    return text("environmentId is required", 400);
  }
  const prompts = yield* forPeer(
    caller.value as EnvironmentId,
    client.value.sessionId,
    withSteps,
  ).pipe(
    Effect.asSome,
    Effect.catchCause(() => Effect.succeedNone),
  );
  if (Option.isNone(prompts)) return text("Unavailable", 503);
  if (prompts.value === null) return text("environmentId names this machine", 400);
  return HttpServerResponse.jsonUnsafe(prompts.value, {
    headers: { "cache-control": "no-store" },
  });
});

/** `GET /api/fork/prompt-index`: the "Waiting on you" page's rows, for a session that may read. */
const handleOwner = Effect.fn("fork.promptIndex.handleOwner")(function* (
  auth: Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">,
  reader: PromptIndexReader,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const session = yield* auth.authenticateHttpRequest(request).pipe(Effect.option);
  if (Option.isNone(session)) return text("Unauthorized", 401);
  if (!session.value.scopes.includes(AuthOrchestrationReadScope)) return text("Forbidden", 403);
  const page = yield* reader.read.pipe(
    Effect.map(({ index, world }) => pageOf(index, world)),
    Effect.asSome,
    Effect.catchCause(() => Effect.succeedNone),
  );
  if (Option.isNone(page)) return text("Unavailable", 503);
  return HttpServerResponse.jsonUnsafe(page.value, { headers: { "cache-control": "no-store" } });
});

export class PromptIndexService extends Context.Service<
  PromptIndexService,
  {
    readonly reader: PromptIndexReader;
    readonly localPage: Effect.Effect<PromptIndex>;
    /** `sessionId`: the link session asking; `null`: refused (the caller named this machine). */
    readonly forPeer: (
      caller: EnvironmentId,
      sessionId: string,
      withSteps: boolean,
    ) => Effect.Effect<PeerAnswer | null>;
  }
>()("t3/fork/promptIndex/PromptIndexService") {}

/**
 * The reader, built once per server (layers memoize by reference): the prompt mirror
 * (promptMirror.ts) and both routes read the same one, so linked machines are asked once.
 */
export const layer = Layer.effect(
  PromptIndexService,
  Effect.flatMap(makeProjectTitles, (projectTitles) => makeReader({ projectTitles })),
);

/** Both routes in the server's routes (fork/forkLayers.ts). */
export const layerRoutes = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const { reader, forPeer, localPage } = yield* PromptIndexService;

    yield* OwnerViews.register({
      index: localPage.pipe(Effect.catchCause(() => Effect.succeed("failed" as const))),
    });
    return Layer.mergeAll(
      HttpRouter.add("GET", PROMPT_INDEX_PATH, handleOwner(auth, reader)),
      HttpRouter.add("GET", PROMPT_INDEX_PEER_PATH, handlePeer(auth, forPeer)),
    );
  }),
);
