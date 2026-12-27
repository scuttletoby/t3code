/**
 * Fork (issue 880): the armed PR sweep's core: one GitHub list, judge each armed or blocked pull
 * request, wake its writer (the linking thread; else the nearest live parent, else the project's
 * orchestrator) once per head and reason, joined per thread. Pending before the send, settled from
 * the receipt after. Rules: docs/fork/README.md.
 */
import type { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { ArmedSweepSettings } from "@t3tools/contracts/settings";
import type { WaitArmedPullRequest } from "@t3tools/contracts/waitFor";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
// oxlint-disable-next-line effecttsgo/node-builtin-import -- The command id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import {
  buildRequest,
  NODES_MAX,
  parseAnswer,
  SEARCH_PAGE,
  searchQueries,
  type SearchCursor,
} from "./armedGitHub.ts";
import {
  type ArmedPull,
  BLOCKED_LABEL,
  headKey,
  judgePull,
  type Tracked,
  type Verdict,
  wakeKey,
} from "./armedJudge.ts";
import type { JudgedPush } from "../budgets/headLedger.ts";
import { fillerAnswers } from "./armedRows.ts";
import { EMPTY_STATE, readState, SENT_KEEP_MS, type SweepState, writeState } from "./armedState.ts";

/** At most this many requests per sweep: pages of the searches, chunks of the followed ids. */
const MAX_REQUESTS = 4;
/** A repository with more of our open pull requests than this many pages is read in part. */
const SEARCH_PAGES_MAX = MAX_REQUESTS;
/** A set of wakes the engine rejected this many times is given up (logged), not sent again. */
const MAX_ATTEMPTS = 3;
/** Lines of one joined message; the rest are counted. */
const MESSAGE_LINES = 20;

export class ArmedWorldError extends Schema.TaggedError<ArmedWorldError>()("ArmedWorldError", {
  message: Schema.String,
}) {}

/** A pull request link of a thread here (T3's own `link_pull_request` rows). */
export interface ArmedLink {
  readonly repository: string;
  readonly number: number;
  readonly threadId: ThreadId;
  readonly projectId: ProjectId;
}

export interface ArmedSources {
  /** Repositories to sweep, each with the project it belongs to, if one has it as its remote. */
  readonly repositories: ReadonlyArray<{
    readonly repository: string;
    readonly projectId: ProjectId | null;
  }>;
  /** Newest first per pull request, as the linked-threads list orders them. */
  readonly links: ReadonlyArray<ArmedLink>;
}

/** A thread as the owner lookup needs it. */
export interface ArmedThread {
  readonly threadId: ThreadId;
  readonly projectId: ProjectId;
  /** A delegated child's or sub-agent's parent; null for a top-level thread. */
  readonly parentThreadId: ThreadId | null;
  /** Archived or deleted: it cannot take a message, so the fallback gets it. */
  readonly gone: boolean;
}

export interface ArmedWake {
  readonly threadId: ThreadId;
  readonly commandId: string;
  readonly messageId: string;
  readonly text: string;
  readonly summary: string;
}

export interface ArmedWorld {
  readonly sources: (
    scope: ArmedSweepSettings["scope"],
  ) => Effect.Effect<ArmedSources, ArmedWorldError>;
  /** One GraphQL request to github.com; its parsed JSON answer. */
  readonly graphql: (document: string) => Effect.Effect<unknown, ArmedWorldError>;
  readonly thread: (threadId: ThreadId) => Effect.Effect<ArmedThread | null, ArmedWorldError>;
  /** The project's orchestrator thread (threadRoles), if one is set. */
  readonly fallback: (projectId: ProjectId) => Effect.Effect<ThreadId | null, ArmedWorldError>;
  /** `retry`: not sent now (no agent slot); asked again next sweep. */
  readonly send: (wake: ArmedWake) => Effect.Effect<"sent" | "retry", ArmedWorldError>;
  /** The engine's receipt of this command: taken, rejected, or none (it never got there). */
  readonly receipt: (
    commandId: string,
  ) => Effect.Effect<"accepted" | "rejected" | "none", ArmedWorldError>;
  readonly readState: Effect.Effect<string | null, ArmedWorldError>;
  readonly writeState: (text: string) => Effect.Effect<void, ArmedWorldError>;
  /** The head ledger's judged heads of a github.com pull request, and a new one for it. */
  readonly pushes: (
    pull: Pick<ArmedPull, "repository" | "number">,
  ) => Effect.Effect<ReadonlyArray<JudgedPush>>;
  readonly recordPush: (
    pull: Pick<ArmedPull, "repository" | "number">,
    push: JudgedPush,
  ) => Effect.Effect<void>;
  readonly log: (message: string, fields?: Record<string, unknown>) => Effect.Effect<void>;
}

export interface SweepReport {
  readonly mode: "dry" | "on";
  readonly sweptAt: number;
  readonly error?: string;
  /** Repositories this sweep read in part or not at all; the rest were judged. */
  readonly warning?: string;
  readonly pullRequests: ReadonlyArray<ArmedRow>;
}

/** A row of `wait_list`, with the project and thread it is listed under. */
export interface ArmedRow extends Omit<WaitArmedPullRequest, "notGreenSince" | "notGreenMinutes"> {
  readonly notGreenSince: number | null;
  readonly projectId: ProjectId | null;
  /** The woken thread links the pull request itself (not a parent or the orchestrator it went to). */
  readonly writer: boolean;
  /** When this head's wake for `state` was sent. */
  readonly wokenAt: number | null;
}

type Owner =
  | {
      readonly type: "thread";
      readonly threadId: ThreadId;
      readonly projectId: ProjectId | null;
      readonly note: string | null;
      readonly writer: boolean;
    }
  | { readonly type: "none"; readonly projectId: ProjectId | null };

/** Up the parent chain at most this far: a loop in bad data ends here. */
const MAX_PARENTS = 8;

const shortHead = (head: string) => head.slice(0, 7);
const hashOf = (keys: ReadonlyArray<string>) =>
  NodeCrypto.createHash("sha256").update(keys.toSorted().join("\n")).digest("hex").slice(0, 24);

export const makeSweep = (world: ArmedWorld) => {
  /** This thread, else its nearest parent that is not archived; null when none is readable. */
  const liveThread = Effect.fn("ArmedSweep.liveThread")(function* (threadId: ThreadId) {
    let thread = yield* world.thread(threadId);
    for (let step = 0; thread !== null && thread.gone; step++) {
      if (step >= MAX_PARENTS || thread.parentThreadId === null) return null;
      thread = yield* world.thread(thread.parentThreadId);
    }
    return thread;
  });

  const ownerOf = Effect.fn("ArmedSweep.ownerOf")(function* (
    pull: Pick<Tracked, "repository" | "number">,
    sources: ArmedSources,
    scope: ArmedSweepSettings["scope"],
  ) {
    const links = sources.links.filter(
      (link) => link.repository === pull.repository && link.number === pull.number,
    );
    const repositoryProject =
      sources.repositories.find((entry) => entry.repository === pull.repository)?.projectId ?? null;
    // The writer: a delegated thread that links it wins over its parent's link (issue 880 S4).
    let owner: ArmedThread | null = null;
    for (const link of links) {
      const live = yield* liveThread(link.threadId);
      if (live === null) continue;
      owner ??= live;
      if (live.parentThreadId !== null) {
        owner = live;
        break;
      }
    }
    if (owner !== null) {
      return {
        type: "thread",
        threadId: owner.threadId,
        projectId: owner.projectId,
        note: null,
        writer: links.some((link) => link.threadId === owner.threadId),
      } satisfies Owner;
    }
    // Linked, but every owner is archived or gone: handed over. Not linked: only with scope `all`.
    const projectId = links[0]?.projectId ?? repositoryProject;
    if (links.length === 0 && scope !== "all") return null;
    const fallback = projectId === null ? null : yield* world.fallback(projectId);
    if (fallback === null) return { type: "none", projectId } satisfies Owner;
    return {
      type: "thread",
      threadId: fallback,
      projectId,
      note: links.length === 0 ? "no thread links it" : "its thread is archived",
      writer: false,
    } satisfies Owner;
  });

  /**
   * Every page of every search, and the followed ids in chunks, in at most MAX_REQUESTS requests.
   * A repository whose search fails or runs past SEARCH_PAGES_MAX is left out alone (`skipped`);
   * a followed id not asked (past the chunks) or not resolved is never read as gone.
   */
  const list = Effect.fn("ArmedSweep.list")(function* (
    repositories: ReadonlyArray<string>,
    ids: ReadonlyArray<string>,
  ) {
    let searches: ReadonlyArray<SearchCursor> = searchQueries(repositories);
    const chunks: Array<ReadonlyArray<string>> = [];
    for (let start = 0; start < ids.length; start += NODES_MAX) {
      chunks.push(ids.slice(start, start + NODES_MAX));
    }
    const pulls = new Map<string, ArmedPull>();
    const asked = new Set<string>();
    const skipped: string[] = [];
    for (let request = 0; searches.length > 0 || request < chunks.length; request++) {
      if (request >= MAX_REQUESTS) {
        for (const search of searches) {
          skipped.push(
            `${search.repository}: more than ${SEARCH_PAGES_MAX * SEARCH_PAGE} open pull requests of ours, the rest not read`,
          );
        }
        const left = ids.length - asked.size;
        if (left > 0) skipped.push(`${left} followed pull requests not asked this sweep`);
        break;
      }
      const followed = chunks[request] ?? [];
      const answer = yield* world.graphql(buildRequest(searches, followed));
      const parsed = parseAnswer(searches, answer);
      if ("error" in parsed) return yield* new ArmedWorldError({ message: parsed.error });
      for (const id of followed) asked.add(id);
      for (const pull of parsed.pulls) if (!pulls.has(pull.id)) pulls.set(pull.id, pull);
      for (const failed of parsed.failed) skipped.push(`${failed.repository}: ${failed.message}`);
      searches = parsed.more;
    }
    return { pulls, asked, skipped };
  });

  const sweep = Effect.fn("ArmedSweep.sweep")(function* (
    settings: ArmedSweepSettings,
    nowMs: number,
  ) {
    if (settings.mode === "off") return null;
    const mode = settings.mode;
    const read = readState(yield* world.readState);
    if (read.type === "newer") {
      const report: SweepReport = {
        mode,
        sweptAt: nowMs,
        error: `the state file is from a newer T3 (version ${read.version}); the sweep stands still`,
        pullRequests: [],
      };
      return report;
    }
    if (read.type === "empty" && read.warning !== null) yield* world.log(read.warning);
    const loaded = read.type === "ok" ? read.state : EMPTY_STATE;

    // 1. Settle what a sweep that stopped half-way was sending. A try the engine rejected is
    // sent again with a new id (the engine answers a rejected id with its rejection for good).
    const sent: Record<string, number> = { ...loaded.sent };
    const attempts = new Map<string, number>();
    for (const pending of loaded.pending) {
      const receipt = yield* world.receipt(pending.commandId);
      if (receipt === "accepted") {
        for (const key of pending.keys) sent[key] ??= nowMs;
      } else if (receipt === "rejected") {
        const attempt = pending.attempt + 1;
        if (attempt >= MAX_ATTEMPTS) {
          yield* world.log("armed sweep: the engine rejected a wake every try; given up", {
            commandId: pending.commandId,
            wakes: pending.keys,
          });
          for (const key of pending.keys) sent[key] ??= nowMs;
        } else {
          yield* world.log("armed sweep: the engine rejected a wake; it is sent again", {
            commandId: pending.commandId,
            wakes: pending.keys,
          });
          attempts.set(hashOf(pending.keys), attempt);
        }
      } else {
        attempts.set(hashOf(pending.keys), pending.attempt);
      }
    }

    // 2. One list.
    const sources = yield* world.sources(settings.scope);
    const repositories = new Set(sources.repositories.map((entry) => entry.repository));
    for (const link of sources.links) repositories.add(link.repository);
    const { pulls, asked, skipped } = yield* list([...repositories], Object.keys(loaded.tracked));
    const warning = skipped.length === 0 ? undefined : `left out: ${skipped.join("; ")}`;
    if (warning !== undefined) yield* world.log(`armed sweep: ${warning}`);

    // 3. Judge each followed or armed pull request.
    const tracked: Record<string, Tracked> = {};
    const rows: ArmedRow[] = [];
    const due = new Map<ThreadId, Array<{ key: string; line: string }>>();
    const dueRows = new Map<string, number>();
    const perHead = new Map<string, number>();
    for (const key of Object.keys(sent)) {
      const head = key.slice(0, key.lastIndexOf(":"));
      perHead.set(head, (perHead.get(head) ?? 0) + 1);
    }
    /** Last wakes (closed, disarmed) kept followed until their key is in `sent`. */
    const finals = new Map<string, string>();
    for (const previous of Object.values(loaded.tracked)) {
      if (pulls.has(previous.id)) continue;
      // Not asked this sweep: kept as it was. Asked and not resolved (a deleted repository): kept,
      // nothing said on a guess, until it has been missing as long as a sent key is kept.
      if (!asked.has(previous.id)) {
        tracked[previous.id] = previous;
        continue;
      }
      const missingSince = previous.missingSince ?? nowMs;
      if (nowMs - missingSince >= SENT_KEEP_MS) {
        yield* world.log("armed sweep: a followed pull request GitHub no longer has; forgotten", {
          pullRequest: `${previous.repository}#${previous.number}`,
        });
        continue;
      }
      tracked[previous.id] = { ...previous, missingSince };
    }
    for (const pull of pulls.values()) {
      const previous = loaded.tracked[pull.id];
      const blocked = pull.labels.includes(BLOCKED_LABEL);
      if (previous === undefined && !((pull.armed || blocked) && pull.state === "open")) continue;
      const owner = yield* ownerOf(pull, sources, settings.scope);
      // Scope `linked` and no thread links it: not this sweep's.
      if (owner === null) continue;
      const judged = judgePull({
        pull,
        previous,
        pushes: yield* world.pushes(pull),
        nowMs,
        settings,
      });
      if (judged.push !== undefined) yield* world.recordPush(pull, judged.push);
      if (judged.next !== null) tracked[pull.id] = judged.next;
      if (judged.final === true && judged.verdict.type === "wake") {
        finals.set(pull.id, wakeKey(pull, judged.verdict.reason));
      }
      const verdict: Verdict = judged.verdict;
      if (verdict.type === "green" || verdict.type === "drop") continue;
      const row: ArmedRow = {
        pullRequest: `${pull.repository}#${pull.number}`,
        url: pull.url,
        title: pull.title,
        head: shortHead(pull.head),
        state: verdict.type === "wake" ? verdict.reason : "waiting",
        detail: verdict.detail,
        notGreenSince: judged.next?.notGreenSince ?? previous?.notGreenSince ?? null,
        threadId: owner.type === "thread" ? owner.threadId : null,
        projectId: owner.projectId,
        wake: "none",
        writer: owner.type === "thread" && owner.writer,
        wokenAt: null,
      };
      if (verdict.type === "wake") {
        const key = wakeKey(pull, verdict.reason);
        const head = headKey(pull);
        if (sent[key] !== undefined) {
          rows.push({ ...row, wake: "sent", wokenAt: sent[key] });
          continue;
        }
        if ((perHead.get(head) ?? 0) >= settings.maxWakesPerHead) {
          rows.push({ ...row, wake: "capped" });
          // A last wake the cap holds is never sent: nothing more to follow. Any other is still
          // followed as it was judged.
          if (finals.delete(pull.id)) delete tracked[pull.id];
          continue;
        }
        // One answerer per block (issue 880 S4): the slot filler's rebase writer, not a wake too.
        if (
          (verdict.reason === "blocked" || verdict.reason === "conflict") &&
          fillerAnswers(pull, row.writer, nowMs)
        ) {
          rows.push({
            ...row,
            detail: `${row.detail}; the slot filler's rebase writer answers it`,
          });
          continue;
        }
        if (owner.type === "none") {
          rows.push({ ...row, wake: "no-thread" });
          continue;
        }
        perHead.set(head, (perHead.get(head) ?? 0) + 1);
        const lines = due.get(owner.threadId) ?? [];
        lines.push({
          key,
          line: `- ${row.pullRequest} "${pull.title}" (head ${row.head}): ${verdict.reason}, ${verdict.detail}${
            owner.note === null ? "" : ` (${owner.note}: sent to the project's orchestrator)`
          }. ${pull.url}`,
        });
        due.set(owner.threadId, lines);
        dueRows.set(key, rows.length);
      }
      rows.push(row);
    }

    // 4. Send: one joined message per thread, pending first.
    let pending: Array<{ commandId: string; keys: ReadonlyArray<string>; attempt: number }> = [];
    const save = (next: SweepState) => world.writeState(writeState(next));
    /** A last wake's pull request is forgotten once its wake is sent (this sweep or before). */
    const settleFinals = () => {
      for (const [id, key] of finals) {
        if (sent[key] !== undefined) {
          delete tracked[id];
          finals.delete(id);
        }
      }
    };
    settleFinals();
    const pruned = () => {
      const heads = new Set(Object.values(tracked).map(headKey));
      return Object.fromEntries(
        Object.entries(sent).filter(
          ([key, at]) => heads.has(key.slice(0, key.lastIndexOf(":"))) || nowMs - at < SENT_KEEP_MS,
        ),
      );
    };
    const mark = (keys: ReadonlyArray<string>, wake: ArmedRow["wake"]) => {
      for (const key of keys) {
        const index = dueRows.get(key);
        if (index !== undefined) {
          rows[index] = { ...rows[index]!, wake, wokenAt: wake === "sent" ? nowMs : null };
        }
      }
    };
    for (const [threadId, lines] of due) {
      const keys = lines.map((entry) => entry.key);
      if (mode === "dry") {
        yield* world.log("armed sweep (dry): would wake a thread", { threadId, wakes: keys });
        mark(keys, "would-send");
        continue;
      }
      const hash = hashOf(keys);
      const attempt = attempts.get(hash) ?? 0;
      // The first try's id is fixed (the engine dedupes it if the state file is lost); a try after
      // a rejection gets its own, or the engine would answer it with that rejection again.
      const id = `${threadId}:${hash}${attempt === 0 ? "" : `:${attempt}`}`;
      const commandId = `server:armed-sweep:${id}`;
      pending.push({ commandId, keys, attempt });
      yield* save({ tracked, sent: pruned(), pending });
      const shown = lines.slice(0, MESSAGE_LINES).map((entry) => entry.line);
      const more = lines.length - shown.length;
      const result = yield* world
        .send({
          threadId,
          commandId,
          messageId: `message:armed-sweep:${id}`,
          summary: `${lines.length} armed pull request${lines.length === 1 ? "" : "s"} cannot merge by ${lines.length === 1 ? "itself" : "themselves"}`,
          text: [
            `The armed pull request sweep found pull requests (auto-merge on, or labelled ${BLOCKED_LABEL}) that will not merge by themselves (sent once per head and reason):`,
            ...shown,
            ...(more > 0 ? [`- and ${more} more (wait_list lists them all)`] : []),
            "Fix and push each (merge or rebase onto the base for a conflict), or turn auto-merge off for one that should not merge.",
          ].join("\n"),
        })
        .pipe(
          // Not known whether it went: it stays pending, and the next sweep reads the receipt.
          Effect.catch((error) =>
            world
              .log("armed sweep: a wake could not be sent", { threadId, error: error.message })
              .pipe(Effect.as("unknown" as const)),
          ),
        );
      if (result === "unknown") {
        mark(keys, "retry");
        continue;
      }
      pending = pending.filter((entry) => entry.commandId !== commandId);
      if (result === "sent") {
        for (const key of keys) sent[key] = nowMs;
        mark(keys, "sent");
      } else {
        mark(keys, "retry");
      }
    }
    settleFinals();
    yield* save({ tracked, sent: pruned(), pending });
    // Typed as the declared report, not each literal's own shape, so callers read every field.
    const report: SweepReport = {
      mode,
      sweptAt: nowMs,
      ...(warning === undefined ? {} : { warning }),
      pullRequests: rows,
    };
    return report;
  });

  return { sweep };
};
