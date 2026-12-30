import {
  CommandId,
  type OrchestrationV2TurnItem,
  type OrchestratorMcpEnvironmentLinkInput,
  type OrchestratorMcpEnvironmentLinkResult,
  OrchestratorMcpFailure,
  PeerLinkRequestError,
  type PeerLink,
  type PeerLinkError,
  type PeerLinkRequestAnswerInput,
  ThreadId,
  type TurnItemId,
  isRuntimeModeAbove,
} from "@t3tools/contracts";
import type { KeyedLock } from "@t3tools/shared/KeyedLock";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import type * as Threads from "../orchestration-v2/ThreadManagementService.ts";
import type { ServerSecretStore } from "../auth/ServerSecretStore.ts";
import * as Option from "effect/Option";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Stream from "effect/Stream";
import * as ServerConfig from "../config.ts";
import * as SqlClient from "effect/sql/SqlClient";

type Card = Extract<OrchestrationV2TurnItem, { readonly type: "link_request" }>;
type Target = Pick<
  OrchestratorMcpEnvironmentLinkInput,
  "environmentId" | "hint" | "url" | "requestedAccess"
>;
type Outcome = Pick<Card, "linkStatus" | "linkedAccess" | "linkedEnvironmentId" | "linkedLabel">;
type Pending = Card & {
  readonly runId: NonNullable<Card["runId"]>;
  readonly nodeId: NonNullable<Card["nodeId"]>;
};

const normalize = (label: string | undefined) => label?.trim().toLowerCase() ?? "";

const httpOrigin = (url: string) => {
  const parsed = URL.parse(url);
  return parsed?.protocol === "http:" || parsed?.protocol === "https:" ? parsed.origin : undefined;
};

export const covers = (link: Pick<PeerLink, "access">, target: Target) => {
  const requested = target.requestedAccess ?? "approval-required";
  return (
    requested === "read-only" ||
    (link.access !== "read-only" && !isRuntimeModeAbove(requested, link.access))
  );
};

export const linkedResult = ({ environmentId, label, access }: PeerLink) =>
  ({ status: "linked", environmentId, label, access }) as const;

// A manual answer commits its own card and notification first, then sweeps other threads.
export const answeringCard = Context.Reference<boolean>("fork/LinkCards/answeringCard", {
  defaultValue: () => false,
});

/** Local only. Never probe a peer or exchange or renew a credential to settle a card. */
export const makeLinkCards = <Row extends { readonly secret_name: string }>(
  stored: Effect.Effect<ReadonlyArray<Row>, PeerLinkError>,
  toLink: (row: Row) => Effect.Effect<PeerLink, PeerLinkError>,
  secrets: Pick<ServerSecretStore["Service"], "get">,
  failStorage: (cause: unknown) => Effect.Effect<never, PeerLinkError>,
) => {
  const listeners = new Set<Effect.Effect<void>>();
  const observe = (listener: Effect.Effect<void>) =>
    Effect.acquireRelease(
      Effect.sync(() => {
        listeners.add(listener);
      }),
      () =>
        Effect.sync(() => {
          listeners.delete(listener);
        }),
    );
  const changed = Effect.flatMap(answeringCard, (answering) =>
    answering ? Effect.void : Effect.forEach(listeners, (listener) => listener, { discard: true }),
  );
  const find = Effect.fn("LinkCards.find")(function* (target: Target) {
    const hint = normalize(target.hint);
    // Legacy cards that combine an ID with an address do not establish identity.
    if (target.environmentId !== undefined ? target.url !== undefined : !hint) return;
    const rows = yield* stored;
    const links = yield* Effect.forEach(rows, toLink);
    const now = yield* DateTime.now;
    const matches = links.filter(
      (link) =>
        DateTime.isGreaterThan(link.expiresAt, now) &&
        (target.environmentId !== undefined
          ? link.environmentId === target.environmentId
          : normalize(link.label) === hint),
    );
    // Count names before checking access. A stronger grant cannot disambiguate a name.
    const link = matches[0];
    if (matches.length !== 1 || !link || !covers(link, target) || link.urls.length === 0) return;
    // An address can confirm a unique label but cannot disambiguate one.
    if (target.url !== undefined) {
      const origin = httpOrigin(target.url);
      if (!origin || !link.urls.some((url) => httpOrigin(url) === origin)) return;
    }
    const row = rows[links.indexOf(link)]!;
    const credential = yield* secrets.get(row.secret_name).pipe(Effect.catch(failStorage));
    if (Option.isSome(credential)) return link;
  });
  return { observe, changed, find };
};
export type LinkCards = ReturnType<typeof makeLinkCards>;

// The standalone CLI shares the database, not the server's service instances.
// The file carries no link data. Register the watch before reading durable state.
const signalPath = (dbPath: string) => `${dbPath}.links-changed`;

export const notifyServer = Effect.fn("LinkCards.notifyServer")(function* (
  links: LinkCards | undefined,
  dbPath: string,
) {
  if (!links) return;
  const fs = yield* FileSystem.FileSystem;
  yield* links.observe(
    fs.writeFileString(signalPath(dbPath), "linked").pipe(Effect.ignoreCause({ log: true })),
  );
});

export const watchCli = Effect.fn("LinkCards.watchCli")(function* (
  dbPath: string,
  sweep: Effect.Effect<void>,
) {
  const fs = yield* FileSystem.FileSystem;
  const path = signalPath(dbPath);
  yield* fs.writeFileString(path, "", { flag: "a" });
  const ready = yield* Deferred.make<void>();
  const onReady = () => Deferred.doneUnsafe(ready, Exit.void);
  yield* fs.watch(path, { onReady }).pipe(
    Stream.runForEach(() => sweep),
    Effect.ensuring(Effect.sync(onReady)),
    Effect.ignoreCause({ log: true }),
    Effect.forkScoped,
  );
  yield* Deferred.await(ready);
});

const pending = (card: Card): card is Pending =>
  card.linkStatus === "pending" && card.runId !== null && card.nodeId !== null;

export const makeRequests = Effect.fn("LinkCards.makeRequests")(function* <D>(
  links: LinkCards | undefined,
  lifecycle: KeyedLock<ThreadId>,
  answers: KeyedLock<TurnItemId>,
  threads: Threads.ThreadManagementService["Service"],
  record: (
    card: Pending,
    outcome: Outcome,
    command: CommandId,
    wake: undefined,
    protectedIds: ReadonlyArray<TurnItemId>,
  ) => Effect.Effect<unknown, D>,
  linkedOutcome: (link: PeerLink) => Outcome,
) {
  const sql = yield* SqlClient.SqlClient;
  const read = (threadId: ThreadId) =>
    threads
      .getThreadRecords(threadId, ["turnItems"], {
        turnItemTypes: ["link_request"],
        messageRoles: [],
      })
      .pipe(
        Effect.map(({ thread, turnItems }) =>
          thread.deletedAt === null
            ? turnItems.filter((item): item is Card => item.type === "link_request")
            : [],
        ),
      );
  // Never wait on an answer lock here. The link can have been made by the answer itself.
  const reconcile = (threadId: ThreadId, only?: TurnItemId) =>
    lifecycle.withLock(
      threadId,
      Effect.gen(function* () {
        if (!links) return;
        const cards = yield* read(threadId);
        const answering = yield* answers.activeKeys;
        // Every card gets its own proof. Disable the older-card shortcut for these updates.
        const protectedIds = cards
          .filter((card) => card.linkStatus === "pending")
          .map((card) => card.id);
        for (const card of cards) {
          if (
            !pending(card) ||
            (only !== undefined && only !== card.id) ||
            answering.includes(card.id)
          )
            continue;
          const link = yield* links.find(card);
          if (!link) continue;
          yield* record(
            card,
            linkedOutcome(link),
            CommandId.make(`link-request:${card.id}:linked-on-retry`),
            undefined,
            protectedIds,
          );
          if (only !== undefined) return link;
        }
      }),
    );

  // No prompt-index limit: archived threads also keep their cards if reopened.
  const sweep = Effect.gen(function* () {
    const rows = yield* sql<{ thread_id: string }>`
        SELECT DISTINCT thread_id FROM orchestration_v2_projection_turn_items
        WHERE type = 'link_request' AND status = 'waiting'
      `.pipe(NodeSqliteClient.readOnly);
    for (const row of rows) {
      yield* reconcile(ThreadId.make(row.thread_id)).pipe(Effect.ignoreCause({ log: true }));
    }
  }).pipe(Effect.ignoreCause({ log: true }));
  if (links) {
    yield* links.observe(sweep);
    const config = yield* ServerConfig.ServerConfig;
    yield* watchCli(config.dbPath, sweep).pipe(Effect.ignoreCause({ log: true }));
    yield* sweep;
  }

  const withdraw = (threadId: ThreadId, id: TurnItemId, prefix: string) =>
    answers.withLock(
      id,
      lifecycle.withLock(
        threadId,
        Effect.gen(function* () {
          const card = (yield* read(threadId)).find((candidate) => candidate.id === id);
          if (!card || !id.startsWith(prefix)) return;
          if (!pending(card)) return card;
          yield* record(
            card,
            { linkStatus: "cancelled" },
            CommandId.make(`link-request:${id}:withdraw`),
            undefined,
            [],
          );
          return (yield* read(threadId)).find((candidate) => candidate.id === id);
        }),
      ),
    );
  const handle = Effect.fn("LinkCards.handle")(function* (
    threadId: ThreadId,
    input: OrchestratorMcpEnvironmentLinkInput,
    ownId: (key: string) => TurnItemId,
    resultOf: (card: Card) => OrchestratorMcpEnvironmentLinkResult,
    unreadable: (error: unknown) => OrchestratorMcpFailure,
  ) {
    if (input.withdraw !== undefined) {
      if (Object.values(input).filter((value) => value !== undefined).length !== 1) {
        return yield* new OrchestratorMcpFailure({
          code: "invalid_request",
          message: "Pass withdraw alone.",
        });
      }
      const card = yield* withdraw(threadId, input.withdraw, ownId("")).pipe(
        Effect.mapError(unreadable),
      );
      if (!card)
        return yield* new OrchestratorMcpFailure({
          code: "invalid_request",
          message: "No such link request in this session.",
        });
      return resultOf(card);
    }
    if (!links || input.environmentId !== undefined || input.hint === undefined) return;
    const match = yield* links.find(input).pipe(Effect.mapError(unreadable));
    if (!match) return;
    if (input.clientRequestId !== undefined) {
      yield* reconcile(threadId, ownId(input.clientRequestId)).pipe(Effect.mapError(unreadable));
    }
    return linkedResult(match);
  });

  // The original answer also cancels older cards in its thread. Protect anything
  // that cannot independently be matched to the actual grant, even on an explicit answer.
  const protectedIds = Effect.fn("LinkCards.protectedIds")(
    function* (
      card: Card,
      outcome: Pick<Card, "linkedAccess" | "linkedEnvironmentId">,
      answer?: PeerLinkRequestAnswerInput["answer"],
    ) {
      const access = outcome.linkedAccess;
      if (!access || !outcome.linkedEnvironmentId) return [];
      const confirmed =
        answer?.type === "link" && card.url !== undefined && answer.urls.includes(card.url);
      const protectedIds: TurnItemId[] = [];
      for (const other of yield* read(card.threadId)) {
        if (other.linkStatus !== "pending" || other.ordinal >= card.ordinal) continue;
        if (
          confirmed &&
          other.url === card.url &&
          other.environmentId === undefined &&
          covers({ access }, other)
        )
          continue;
        const match = links ? yield* links.find(other) : undefined;
        if (match?.environmentId !== outcome.linkedEnvironmentId) protectedIds.push(other.id);
      }
      return protectedIds;
    },
    Effect.mapError((cause) => new PeerLinkRequestError({ reason: "record_failed", cause })),
  );
  return { reconcile, sweep, handle, protectedIds };
});

export const protect = (
  answering: ReadonlyArray<TurnItemId> | undefined,
  protectedIds: ReadonlyArray<TurnItemId> | undefined,
) =>
  protectedIds?.length ? { answeringTurnItemIds: [...(answering ?? []), ...protectedIds] } : {};
