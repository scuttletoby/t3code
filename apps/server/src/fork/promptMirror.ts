/**
 * Fork: `GET /api/fork/prompt-mirror?threadId=<parent>`: a parent's open tasks' prompts and the
 * prompt index's cards it reads for (promptIndex.ts). Read where each was asked, kept nowhere, no
 * value passes. Shape shared with the web: packages/contracts/src/forkPromptMirror.ts.
 */
import {
  AuthOrchestrationReadScope,
  type MirrorEntry,
  OrchestrationV2Subagent,
  PROMPT_MIRROR_PATH,
  type PromptMirror,
  ThreadId,
} from "@t3tools/contracts";
import { reportLabel } from "@t3tools/provider-core/server/notification";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import { HttpClient, HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { inactiveThread } from "./needsYou/needsYouSteps.ts";
import * as LocalTaskPrompts from "./localTaskPrompts.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";
import * as PromptIndex from "./promptIndex.ts";
import * as RemoteTaskPrompts from "./remoteTaskPrompts.ts";
import * as SpentAccountHold from "./spentAccountHold.ts";

/** A linked machine's answer is used again for this long: many open views ask it once. */
const REMOTE_FRESH = Duration.seconds(5);
/** Labels are one plain line of at most this many characters. */
const LABEL_MAX = 80;
/** At most this many tasks are read at once. */
const READ_CONCURRENCY = 4;

const decodeThreadId = Schema.decodeUnknownOption(ThreadId);
const settled = {
  idle: false,
  pending: false,
  running: false,
  waiting: false,
  completed: true,
  failed: true,
  cancelled: true,
  interrupted: true,
} satisfies Record<OrchestrationV2Subagent["status"], boolean>;
const taskStatuses = OrchestrationV2Subagent.fields.status.literals;
const SETTLED_TASK = new Set(taskStatuses.filter((status) => settled[status]));
const OPEN_TASK_STATUSES = taskStatuses.filter((status) => !SETTLED_TASK.has(status));

const foldLabel = (text: string | null): string | null => {
  if (text === null) return null;
  const line = text.replace(/[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]+/gu, " ").trim();
  if (line === "") return null;
  const chars = Array.from(line);
  return chars.length <= LABEL_MAX
    ? line
    : `${chars
        .slice(0, LABEL_MAX - 1)
        .join("")
        .trimEnd()}…`;
};

type Base = Pick<MirrorEntry, "taskId" | "task" | "machine" | "childThreadId">;
const open = (
  base: Base,
  kind: MirrorEntry["kind"],
  promptId: string,
  label: string | null,
): MirrorEntry => ({
  ...base,
  promptId,
  kind,
  label: foldLabel(label),
  status: "open",
  reason: null,
});
/** A task's prompts here, as cards. Questions too: the mirror shows all a person is waited on. */
const localEntries = (base: Base, prompts: LocalTaskPrompts.LocalTaskPrompts) => [
  ...prompts.questions.map((question) => open(base, "question", question.requestId, null)),
  ...prompts.approvals.map((approval) => open(base, "approval", approval.requestId, approval.kind)),
  ...prompts.secrets.map((secret) => open(base, "secret", secret.itemId, secret.label)),
  ...prompts.pairings.map((pairing) => open(base, "pairing", pairing.itemId, pairing.label)),
];

/** A task's prompts on a linked machine, as cards; a thread gone there has none to list. */
const remoteEntries = (
  base: Base,
  read: RemoteTaskPrompts.PromptsRead,
): ReadonlyArray<MirrorEntry> => {
  if (read.type === "unknown") return [];
  const { questions, approval, secrets, pairings } = read.prompts;
  return [
    ...questions.map((question) => open(base, "question", question.requestId, null)),
    ...(approval === null ? [] : [open(base, "approval", approval.requestId, approval.kind)]),
    ...secrets.map((secret) => open(base, "secret", secret.itemId, secret.label)),
    ...pairings.map((pairing) => open(base, "pairing", pairing.itemId, pairing.label)),
  ];
};

/** Answers of linked machines, used again while fresh; a failed read is not kept. */
export const cachedReader = (
  read: RemoteTaskPrompts.ReadRemotePrompts,
  fresh: Duration.Input = REMOTE_FRESH,
): RemoteTaskPrompts.ReadRemotePrompts => {
  const freshMs = Duration.toMillis(Duration.fromInputUnsafe(fresh));
  const answers = new Map<
    string,
    { readonly at: number; readonly read: RemoteTaskPrompts.PromptsRead }
  >();
  return (remote) =>
    Effect.gen(function* () {
      const now = yield* Clock.currentTimeMillis;
      for (const [key, answer] of answers) if (now - answer.at >= freshMs) answers.delete(key);
      const key = `${remote.environmentId}\u0000${remote.threadId}`;
      const kept = answers.get(key);
      if (kept !== undefined) return kept.read;
      const result = yield* read(remote);
      if (result.type === "known") answers.set(key, { at: now, read: result });
      return result;
    });
};

const isOpenTask = (task: OrchestrationV2Subagent) =>
  task.origin === "app_owned" &&
  task.result === null &&
  !SETTLED_TASK.has(task.status) &&
  task.completionDelivery?.state !== "disposed";

/** The prompt index as the mirror reads it; without one (a part tested alone) it adds nothing. */
export type IndexRead = Pick<PromptIndex.PromptIndexReader, "here"> & {
  readonly read: Effect.Effect<ReadonlyArray<PromptIndex.IndexEntry>>;
};

/**
 * Read open tasks and the index independently so a failed read leaves the other cards intact.
 */
const mirrorOf = Effect.fn("fork.promptMirror.read")(function* (
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
  readRemote: RemoteTaskPrompts.ReadRemotePrompts,
  parentThreadId: ThreadId,
  index: IndexRead | null,
) {
  const parent = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
    subagentStatuses: OPEN_TASK_STATUSES,
  });
  const tasks = parent.subagents.filter(isOpenTask);
  const entries = yield* Effect.forEach(
    tasks,
    (task): Effect.Effect<ReadonlyArray<MirrorEntry>> => {
      const label = reportLabel(task.title?.trim() || task.prompt) ?? null;
      if (task.childThreadId !== null) {
        const base: Base = {
          taskId: task.id,
          task: label,
          machine: null,
          childThreadId: task.childThreadId,
        };
        return LocalTaskPrompts.readChildRecords(threads, task.childThreadId).pipe(
          Effect.map((child) =>
            child.thread.archivedAt !== null || child.thread.deletedAt !== null
              ? []
              : localEntries(base, LocalTaskPrompts.localPromptsOf(task, child)),
          ),
          Effect.catchCause(() => Effect.succeed([])),
        );
      }
      if (task.remoteChild !== undefined) {
        const remote = task.remoteChild;
        const base: Base = {
          taskId: task.id,
          task: label,
          machine: { environmentId: remote.environmentId, label: remote.label },
          childThreadId: remote.threadId,
        };
        return readRemote(remote).pipe(
          Effect.map((read) => remoteEntries(base, read)),
          Effect.catchCause(() => Effect.succeed([])),
        );
      }
      return Effect.succeed([]);
    },
    { concurrency: READ_CONCURRENCY },
  );
  const taskEntries = entries.flat();
  if (index === null)
    return { threadId: parentThreadId, entries: taskEntries } satisfies PromptMirror;
  const indexed = yield* index.read.pipe(
    Effect.catchCause((cause) =>
      Effect.logWarning("prompt mirror: the prompt index cannot be read", { cause }).pipe(
        Effect.as([] as ReadonlyArray<PromptIndex.IndexEntry>),
      ),
    ),
  );
  const taskThreads = tasks.flatMap(
    (task): ReadonlyArray<Pick<MirrorEntry, "machine" | "childThreadId">> =>
      task.childThreadId !== null
        ? [{ machine: null, childThreadId: task.childThreadId }]
        : task.remoteChild !== undefined
          ? [
              {
                machine: { environmentId: task.remoteChild.environmentId, label: "" },
                childThreadId: task.remoteChild.threadId,
              },
            ]
          : [],
  );
  return {
    threadId: parentThreadId,
    entries: [
      ...taskEntries,
      ...PromptIndex.cardsFor(indexed, index.here, parentThreadId, taskEntries, taskThreads),
    ],
  } satisfies PromptMirror;
});

const text = (body: string, status: number) =>
  HttpServerResponse.text(body, { status, headers: { "cache-control": "no-store" } });

/** What messages sent to the thread by T3 or an agent wait for (spentAccountHold.ts). */
type WaitRead = SpentAccountHold.SpentAccountHold["Service"]["waitOf"];
const NO_WAITS: WaitRead = () => Effect.succeed(null);

/** A live thread's cards; none when the thread is not here or was deleted. */
const mirrorOfLive = Effect.fn("fork.promptMirror.mirrorOfLive")(function* (
  threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "getThreadShell" | "getThreadRecords"
  >,
  readRemote: RemoteTaskPrompts.ReadRemotePrompts,
  index: IndexRead | null,
  waitOf: WaitRead,
  threadId: ThreadId,
) {
  const shell = yield* threads.getThreadShell(threadId);
  if (shell === null || inactiveThread(shell)) return Option.none<PromptMirror>();
  const mirror: PromptMirror = yield* mirrorOf(threads, readRemote, threadId, index);
  const wait = yield* waitOf(threadId);
  if (wait === null) return Option.some(mirror);
  const accountWait = { name: wait.name, resetsAt: wait.spent?.resetsAt ?? null };
  return Option.some({ ...mirror, accountWait });
});

/** The route's work: a session that may read orchestration, and a parent thread that is there. */
export const handlePromptMirror = Effect.fn("fork.promptMirror.handle")(function* (
  auth: Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">,
  threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "getThreadShell" | "getThreadRecords"
  >,
  readRemote: RemoteTaskPrompts.ReadRemotePrompts,
  index: IndexRead | null = null,
  waitOf: WaitRead = NO_WAITS,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const session = yield* auth.authenticateHttpRequest(request).pipe(Effect.option);
  if (Option.isNone(session)) return text("Unauthorized", 401);
  if (!session.value.scopes.includes(AuthOrchestrationReadScope)) return text("Forbidden", 403);
  const threadId = decodeThreadId(
    new URL(request.url, "http://mirror.invalid").searchParams.get("threadId"),
  );
  if (Option.isNone(threadId)) return text("threadId is required", 400);
  const answer = yield* mirrorOfLive(threads, readRemote, index, waitOf, threadId.value).pipe(
    Effect.asSome,
    Effect.catchCause(() => Effect.succeedNone),
  );
  // A read that failed is no answer: a card shown as nothing pending would be a guess.
  if (Option.isNone(answer)) return text("Unavailable", 503);
  if (Option.isNone(answer.value)) return text("Not Found", 404);
  return HttpServerResponse.jsonUnsafe(answer.value.value, {
    headers: { "cache-control": "no-store" },
  });
});

/**
 * `GET /api/fork/prompt-mirror` in the server's routes (fork/forkLayers.ts). Linked tasks are read
 * only if the server has its links and an HTTP client; else they show as unknown, never as empty.
 */
export const layer = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
    const http = yield* Effect.serviceOption(HttpClient.HttpClient);
    const { reader } = yield* PromptIndex.PromptIndexService;
    const { waitOf } = yield* SpentAccountHold.SpentAccountHold;
    const index: IndexRead = {
      here: reader.here,
      read: reader.read.pipe(Effect.map(({ index: entries }) => entries)),
    };
    const readRemote: RemoteTaskPrompts.ReadRemotePrompts =
      Option.isSome(links) && Option.isSome(http)
        ? cachedReader(RemoteTaskPrompts.makeReader(links.value, http.value))
        : () => Effect.succeed({ type: "unknown", reason: "unlinked" });
    // The same read for fork.ownerRead (fork issue 2269).
    yield* OwnerViews.register({
      mirror: (threadId) =>
        mirrorOfLive(threads, readRemote, index, waitOf, threadId).pipe(
          Effect.map(Option.getOrNull),
          Effect.catchCause(() => Effect.succeed("failed" as const)),
        ),
    });
    return HttpRouter.add(
      "GET",
      PROMPT_MIRROR_PATH,
      handlePromptMirror(auth, threads, readRemote, index, waitOf),
    );
  }),
);
