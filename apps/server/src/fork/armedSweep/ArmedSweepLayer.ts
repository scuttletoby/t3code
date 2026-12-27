/**
 * Fork (issue 880): the armed PR sweep's live world (settings, T3's pull request links, `gh api
 * graphql`, the slot-gated send, receipts, the state file) and its loop: one sweep per interval
 * while `armedSweep.mode` is `dry` or `on`; a held server (`serve --hold-work`) does not sweep.
 */
import {
  CommandId,
  MessageId,
  type ProjectId,
  type ThreadId,
} from "@t3tools/contracts/baseSchemas";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";

import { ServerConfig } from "../../config.ts";
import * as CommandReceiptStore from "../../orchestration-v2/CommandReceiptStore.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as ProcessRunner from "../../processRunner.ts";
import * as ProjectService from "../../project/ProjectService.ts";
import { forkParked } from "../../serverActivation.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import * as WorkAdmission from "../../workAdmission.ts";
import { admitSend } from "../agentSlotRoutes.ts";
import { publishArmedReport } from "./armedRows.ts";
import {
  type ArmedLink,
  type ArmedWorld,
  ArmedWorldError,
  makeSweep,
  type SweepReport,
} from "./armedSweep.ts";
import { STATE_FILE } from "./armedState.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import { sweptRepoOf } from "../reviewRules/lensRepo.ts";

const GH_TIMEOUT = Duration.seconds(60);
const PROJECT_PAGE = 200;
/** While off, the settings are read again this often. */
const OFF_POLL = Duration.seconds(60);

/**
 * A wake's place in the agent-slot gate's line: one per thread (a sweep sends each thread one
 * wake), so a thread whose due pull requests change keeps its place. The sweep asks for its slot
 * once per sweep (`intervalSeconds`, 300 s by default), so it stays in line, and a slot kept for it
 * is held, across the gap to the next sweep (the default 30 s would lose its place between asks).
 */
export function armedSendPlace(threadId: string, intervalSeconds: number): SlotGate.SlotPlace {
  const { staleMs, holdMs } = SlotGate.askedEvery(intervalSeconds * 1000);
  return {
    key: `armed-sweep:${threadId}`,
    staleAfter: Duration.millis(staleMs),
    holdFor: Duration.millis(holdMs),
  };
}

/**
 * The sweep's places in the gate's line. A place lives only while every sweep asks for it: after
 * each sweep (done, failed or stopped half-way), a place it did not ask leaves the line at once
 * (its pull requests merged or green, the thread archived, the mode turned dry or off), and every
 * place leaves when the loop ends. So a slot is kept idle only for a wake the next sweep sends.
 */
export const makeArmedPlaces = (gate: Option.Option<SlotGate.SlotGate["Service"]>) => {
  /** Places the last ended sweep asked; `asked`: this sweep's. */
  let kept = new Set<string>();
  let asked = new Set<string>();
  /** The interval of the sweep running now: its places last until the next one. */
  let intervalSeconds = 0;
  const leave = (keys: ReadonlyArray<string>) =>
    Option.isNone(gate) || keys.length === 0 ? Effect.void : gate.value.leave(keys);
  return {
    begin: (sweepIntervalSeconds: number) =>
      Effect.sync(() => {
        intervalSeconds = sweepIntervalSeconds;
      }),
    place: (threadId: string): SlotGate.SlotPlace => {
      const place = armedSendPlace(threadId, intervalSeconds);
      asked.add(place.key);
      return place;
    },
    settle: Effect.suspend(() => {
      const gone = [...kept].filter((key) => !asked.has(key));
      kept = asked;
      asked = new Set();
      return leave(gone);
    }),
    leaveAll: Effect.suspend(() => {
      const all = [...new Set([...kept, ...asked])];
      kept = new Set();
      asked = new Set();
      return leave(all);
    }),
  };
};

const decodeJson = Schema.decodeUnknownEffect(Schema.fromJsonString(Schema.Unknown));

const worldError = (message: string) => (cause: unknown) =>
  new ArmedWorldError({
    message: `${message}: ${cause instanceof Error ? cause.message : String(cause)}`.slice(0, 300),
  });

const makeLiveWorld = Effect.fn("ArmedSweep.makeLiveWorld")(function* () {
  const settingsService = yield* ServerSettingsService;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
  const projects = yield* ProjectService.ProjectService;
  const runner = yield* ProcessRunner.ProcessRunner;
  const sql = yield* SqlClient.SqlClient;
  const fs = yield* FileSystem.FileSystem;
  const config = yield* ServerConfig;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const places = makeArmedPlaces(gate);
  const path = yield* Path.Path;
  const statePath = path.join(config.stateDir, STATE_FILE);
  const ledger = yield* HeadLedger.HeadLedger;

  /** Every github.com pull request link of a thread that is not deleted, newest thread first. */
  const links = sql<{ repository: string; number: number; threadId: string; projectId: string }>`
    SELECT json_extract(link.value, '$.repository') AS repository,
      json_extract(link.value, '$.number') AS number,
      t.thread_id AS "threadId", t.project_id AS "projectId"
    FROM orchestration_v2_projection_threads AS t
    JOIN json_each(t.payload_json, '$.pullRequests') AS link
    WHERE t.deleted_at IS NULL
      AND json_extract(link.value, '$.host') = 'github.com'
      AND json_extract(link.value, '$.source') IS NOT 'stack-dismissed'
      AND json_extract(t.payload_json, '$.lineage.sideChat') IS NOT 1
    ORDER BY t.updated_at DESC, t.thread_id ASC
  `.pipe(NodeSqliteClient.readOnly);

  const projectRepositories = Effect.gen(function* () {
    const found: Array<{ repository: string; projectId: ProjectId }> = [];
    const overrides = (yield* settingsService.getSettings).projectSettingsOverrides;
    let cursor: number | null = 0;
    while (cursor !== null) {
      const page: Effect.Success<ReturnType<typeof projects.listPage>> = yield* projects.listPage({
        cursor,
        limit: PROJECT_PAGE,
      });
      for (const project of page.projects) {
        const identity = project.repositoryIdentity;
        const repository = sweptRepoOf(
          identity?.provider === "github" && identity.owner && identity.name
            ? `${identity.owner}/${identity.name}`
            : null,
          overrides[project.id]?.reviewRulesRepo,
        );
        if (repository !== null) found.push({ repository, projectId: project.id });
      }
      cursor = page.nextCursor;
    }
    return found;
  });

  const world: ArmedWorld = {
    sources: Effect.fn("ArmedSweep.sources")(
      function* (scope) {
        const rows = yield* links;
        const linked: ReadonlyArray<ArmedLink> = rows
          .filter((row) => typeof row.repository === "string" && typeof row.number === "number")
          .map((row) => ({
            repository: row.repository,
            number: row.number,
            threadId: row.threadId as ThreadId,
            projectId: row.projectId as ProjectId,
          }));
        const owned = yield* projectRepositories;
        const linkedRepositories = new Set(linked.map((link) => link.repository));
        // Scope `linked` sweeps only repositories a thread links a pull request of; the project's
        // own is still named, for the fallback thread of a link whose thread is gone.
        const repositories = [
          ...owned.filter((entry) => scope === "all" || linkedRepositories.has(entry.repository)),
          ...[...linkedRepositories]
            .filter((repository) => !owned.some((entry) => entry.repository === repository))
            .map((repository) => ({ repository, projectId: null })),
        ];
        return { repositories, links: linked };
      },
      Effect.mapError(worldError("the pull request links could not be read")),
    ),
    graphql: Effect.fn("ArmedSweep.graphql")(function* (document) {
      const out = yield* runner
        .run({
          command: "gh",
          args: ["api", "graphql", "--hostname", "github.com", "-f", `query=${document}`],
          cwd: config.stateDir,
          timeout: GH_TIMEOUT,
          timeoutBehavior: "timedOutResult",
        })
        .pipe(
          Effect.mapError(
            (error) => new ArmedWorldError({ message: `gh could not run: ${error.message}` }),
          ),
        );
      if (out.timedOut) return yield* new ArmedWorldError({ message: "gh timed out" });
      // gh exits non-zero on a GraphQL error but still prints the answer: the parser judges it.
      // An HTTP refusal (a rate limit, a login) prints JSON without `data`: say why in the log.
      if (out.code !== 0 && out.stderr.trim() !== "") {
        yield* Effect.logInfo("armed sweep: gh api graphql exited non-zero", {
          code: out.code,
          stderr: out.stderr.trim().slice(0, 300),
        });
      }
      return yield* decodeJson(out.stdout).pipe(
        Effect.mapError(
          () =>
            // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
            new ArmedWorldError({
              message: `gh api graphql failed: ${out.stderr.trim().slice(0, 300)}`,
            }),
        ),
      );
    }),
    thread: (threadId) =>
      threads.getThreadShell(threadId).pipe(
        Effect.map((shell) =>
          shell === null
            ? null
            : {
                threadId: shell.id,
                projectId: shell.projectId,
                parentThreadId:
                  shell.lineage.relationshipToParent === "subagent"
                    ? shell.lineage.parentThreadId
                    : null,
                gone: shell.archivedAt !== null,
              },
        ),
        Effect.mapError(worldError("a thread could not be read")),
      ),
    fallback: (projectId) =>
      settingsService.getSettings.pipe(
        Effect.map(
          (settings) =>
            (settings.threadRoles.orchestrators[projectId] as ThreadId | undefined) ?? null,
        ),
        Effect.mapError(worldError("the settings could not be read")),
      ),
    send: Effect.fn("ArmedSweep.send")(
      function* (wake) {
        const shell = yield* threads.getThreadShell(wake.threadId);
        if (shell === null || shell.archivedAt !== null) return "retry" as const;
        const slot = yield* admitSend(gate, {
          callerThreadId: wake.threadId,
          threadId: wake.threadId,
          instanceId: shell.modelSelection.instanceId,
          keepsHeld: true,
          place: places.place(wake.threadId),
        });
        if (slot.type === "refuse") return "retry" as const;
        yield* threads.dispatch({
          type: "message.dispatch",
          commandId: CommandId.make(wake.commandId),
          threadId: wake.threadId,
          messageId: MessageId.make(wake.messageId),
          text: wake.text,
          notification: { source: { kind: "monitor" }, outcome: "failed", summary: wake.summary },
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          createdBy: "agent",
          creationSource: "server",
        });
        return "sent" as const;
      },
      Effect.mapError(worldError("the wake could not be sent")),
    ),
    receipt: (commandId) =>
      receipts.getByCommandId(CommandId.make(commandId)).pipe(
        Effect.map((receipt) =>
          Option.isNone(receipt)
            ? ("none" as const)
            : receipt.value.status === "rejected"
              ? ("rejected" as const)
              : ("accepted" as const),
        ),
        Effect.mapError(worldError("a receipt could not be read")),
      ),
    readState: fs.readFileString(statePath).pipe(
      Effect.map((text): string | null => text),
      Effect.catchIf(
        (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
        () => Effect.succeed(null),
      ),
      Effect.mapError(worldError("the state file could not be read")),
    ),
    writeState: (contents) =>
      writeFileStringAtomically({ filePath: statePath, contents }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.mapError(worldError("the state file could not be written")),
      ),
    pushes: (pull) => ledger.pushes({ host: "github.com", ...pull }),
    recordPush: (pull, push) => ledger.record({ host: "github.com", ...pull }, push),
    log: (message, fields) => Effect.logInfo(message, fields ?? {}),
  };
  return { world, settings: settingsService, places };
});

/** Sweeps forever: once per interval while dry or on, the settings read again each time. */
const run = Effect.fn("ArmedSweep.run")(function* () {
  const { world, settings, places } = yield* makeLiveWorld();
  const { sweep } = makeSweep(world);
  let last: SweepReport | null = null;
  const once = Effect.gen(function* () {
    const current = (yield* settings.getSettings).armedSweep;
    const now = yield* Clock.currentTimeMillis;
    yield* places.begin(current.intervalSeconds);
    const report = yield* sweep(current, now).pipe(
      // Every ending, a failure or a stop half-way too: a place this sweep did not ask leaves.
      Effect.ensuring(places.settle),
      Effect.catchCause((cause) =>
        Effect.logWarning("armed sweep: the sweep failed; nothing was sent", { cause }).pipe(
          Effect.as<SweepReport | null>(
            current.mode === "off"
              ? null
              : {
                  mode: current.mode,
                  sweptAt: last?.sweptAt ?? now,
                  error:
                    "the last sweep failed (see the server log); these rows are from the one before",
                  pullRequests: last?.pullRequests ?? [],
                },
          ),
        ),
      ),
    );
    if (report !== null && report.error === undefined) last = report;
    publishArmedReport(report);
    return current.mode === "off" ? OFF_POLL : Duration.seconds(current.intervalSeconds);
  }).pipe(Effect.catchCause(() => Effect.succeed(OFF_POLL)));
  return yield* Effect.forever(once.pipe(Effect.flatMap((wait) => Effect.sleep(wait))), {
    disableYield: false,
  } as never).pipe(Effect.ensuring(places.leaveAll));
});

/** In the routes (fork/forkLayers.ts), beside the other fork wakers. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    yield* forkParked(run());
  }),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      // The server's one gate: layers memoize by reference.
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      // Shared with the child pull request watch, which feeds it too.
      HeadLedger.layer,
    ),
  ),
);
