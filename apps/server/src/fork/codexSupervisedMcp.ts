/**
 * Fork (issue 3229): which Codex threads are loaded with every tool server asking (codexAsks.ts has
 * the keys), and the check before each turn that this fits the turn's mode. Codex reads the keys
 * only as it loads a thread, so a thread whose mode or servers changed is loaded again.
 */
import type { ThreadId } from "@t3tools/contracts";
import type * as CodexClient from "effect-codex-app-server/client";
import * as CodexError from "effect-codex-app-server/errors";
import type * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";

import type { McpProviderSessionConfig } from "@t3tools/provider-core/server/mcpSession";
import type { ProviderAdapterRuntimePolicy } from "@t3tools/provider-core/server/ProviderAdapter";
import { ClaudeMcpProfileError } from "./claudeMcpProfile.ts";
import {
  CODEX_T3_SERVERS,
  type CodexAsks,
  type CodexLiveServer,
  codexAsks,
  codexAsksCover,
  codexAsksIn,
  codexAsksOver,
  codexForeignServers,
  codexOwnAsks,
  codexReadsAsks,
  codexUnreachedServers,
} from "./codexAsks.ts";

/** Not -32600: see REFUSAL_CODE in codexMcpProfile.ts. */
const REFUSAL_CODE = -32001;
const NONE: ReadonlySet<string> = new Set();
/** In the entry of a T3 server, only an ask has this key. */
const ASK_KEY = "default_tools_approval_mode";
/** Codex answers once the thread's servers are up, so a slow one may take a while. */
const TURN_LIST_TIMEOUT = "90 seconds";
/** Two of these fit in the adapter's deadline for a thread start, which ends the app-server. */
const START_LIST_TIMEOUT = "40 seconds";
const NO_LIST = "Codex did not list this thread's MCP servers. Try again, or choose another mode.";

/**
 * Supervised with its own values; a policy set by hand keeps what it says. "Only the project" asks in
 * every mode: a tool server runs outside Codex's sandbox.
 */
const isSupervised = (policy: ProviderAdapterRuntimePolicy) =>
  policy.folderLimit !== undefined ||
  (policy.runtimeMode === "approval-required" && policy.approvalPolicy === undefined);

/** A failed request whose reason the user reads (failure.ts shows a ClaudeMcpProfileError cause). */
const refuse = (reason: string, cause = new ClaudeMcpProfileError({ reason })) =>
  new CodexError.CodexAppServerRequestError({
    code: REFUSAL_CODE,
    errorMessage: reason,
    method: "turn/start",
    cause,
  });

/** A start to do once more, now that its plugins' servers are known ({@link make}'s `started`). */
const StartAgain = new ClaudeMcpProfileError({
  reason: "Codex started a server of a plugin before T3 Code could make it ask. Try again.",
});
/** Whether a failed thread start is that one. */
export const codexStartsAgain = (error: unknown) =>
  typeof error === "object" && error !== null && "cause" in error && error.cause === StartAgain;

/** What a load has to make ask beyond Codex's config; `undefined`: nothing, it sends no asks. */
export type Asks = ReadonlyArray<CodexLiveServer> | undefined;

/** The keys of a load, over the servers it defines itself. */
export const over = (servers: CodexAsks, config: unknown, asks: Asks): CodexAsks =>
  asks === undefined ? {} : codexAsksOver(servers, config, asks);

export interface CodexTurnServers {
  /** Codex's id of the thread. */
  readonly threadId: string;
  readonly turnInput: {
    readonly threadId: ThreadId;
    readonly runtimePolicy: ProviderAdapterRuntimePolicy;
  };
  /** Codex's config now (`config/read`); `undefined` when it could not be read. */
  readonly config: unknown;
  readonly mcpSession: McpProviderSessionConfig | undefined;
}

/** One per app-server: what it learned ends with the process, and every thread loads again. */
export const make = (
  client: CodexClient.CodexAppServerClient["Service"],
  /** The thread the session was opened for, with its mode at that moment. */
  opened: CodexTurnServers["turnInput"],
) => {
  let readsAsks = false;
  /** The mode of each Codex thread's last turn or load that named one. */
  const modes = new Map<string, boolean>();
  /** The asks each Codex thread was loaded with; `undefined`: none. */
  const loads = new Map<string, CodexAsks | undefined>();
  /** The threads loaded while Codex's config let T3's own writing tools run unasked, or unread. */
  const looseLoads = new Set<string>();
  /**
   * The plugins' servers each T3 thread has shown. config/read does not list them, and a key for a
   * plugin the thread does not have could switch that plugin on, so each thread has its own.
   */
  const plugins = new Map<string, ReadonlyArray<CodexLiveServer>>();

  /** The servers a load defines itself: T3's own and those set up in T3. */
  const defined = (mcpSession: McpProviderSessionConfig | undefined): ReadonlySet<string> =>
    mcpSession === undefined
      ? NONE
      : new Set([
          ...CODEX_T3_SERVERS,
          ...(mcpSession.tools?.servers ?? []).map(({ name }) => name),
        ]);

  /** Every ask a load of these servers needs, those in the entries T3 defines included. */
  const needed = (
    config: unknown,
    mcpSession: McpProviderSessionConfig | undefined,
    live: ReadonlyArray<CodexLiveServer> | undefined,
  ): CodexAsks => {
    const own = defined(mcpSession);
    return { ...codexAsks(config, own, live), ...codexOwnAsks(config, own) };
  };

  const note = (
    threadId: string,
    config: unknown,
    hasT3Servers: boolean,
    sent: CodexAsks | undefined,
  ) => {
    loads.set(threadId, sent);
    const loose =
      config === undefined ||
      (sent === undefined && Object.keys(codexOwnAsks(config, CODEX_T3_SERVERS)).length > 0);
    if (hasT3Servers && loose) looseLoads.add(threadId);
    else looseLoads.delete(threadId);
  };

  /** The thread's servers that have to ask, as Codex runs them now. */
  const foreignServers = Effect.fn("CodexSupervisedMcp.foreignServers")(function* (
    turn: CodexTurnServers,
    timeout: Duration.Input,
  ) {
    const servers: Array<CodexLiveServer> = [];
    const cursors = new Set<string>();
    let cursor: string | undefined;
    do {
      const page = yield* client
        .request("mcpServerStatus/list", {
          threadId: turn.threadId,
          detail: "toolsAndAuthOnly",
          ...(cursor === undefined ? {} : { cursor }),
        })
        .pipe(
          Effect.timeoutOrElse({
            duration: timeout,
            orElse: () => Effect.fail(refuse(NO_LIST)),
          }),
        );
      servers.push(...page.data);
      cursor = page.nextCursor ?? undefined;
      if (cursor !== undefined && cursors.has(cursor)) return yield* refuse(NO_LIST);
      if (cursor !== undefined) cursors.add(cursor);
    } while (cursor !== undefined);
    const t3Servers = turn.mcpSession === undefined ? NONE : CODEX_T3_SERVERS;
    const foreign = codexForeignServers(turn.config, servers, t3Servers);
    plugins.set(
      turn.turnInput.threadId,
      foreign.filter(({ pluginId }) => pluginId != null),
    );
    return foreign;
  });

  const asksOf = (
    appThreadId: ThreadId | null | undefined,
    threadId: string | undefined,
    policy: ProviderAdapterRuntimePolicy | undefined,
  ): Asks => {
    const known =
      (threadId === undefined ? undefined : modes.get(threadId)) ??
      (appThreadId === opened.threadId ? isSupervised(opened.runtimePolicy) : undefined);
    const supervised = policy === undefined ? (known ?? true) : isSupervised(policy);
    if (threadId !== undefined && policy !== undefined) modes.set(threadId, supervised);
    if (!supervised || !readsAsks) return undefined;
    return (appThreadId == null ? undefined : plugins.get(appThreadId)) ?? [];
  };

  return {
    version: (version: Parameters<typeof codexReadsAsks>[0]) => {
      readsAsks = codexReadsAsks(version);
    },

    /** What a load in this mode makes ask. */
    asks: (
      appThreadId: ThreadId | null | undefined,
      policy: ProviderAdapterRuntimePolicy | undefined,
      threadId?: string,
    ): Asks => asksOf(appThreadId, threadId, policy),

    /**
     * The same for a load that names no mode (an MCP app opened after a restart). It may continue
     * the thread's goal, so it asks unless the thread is known to be in another mode; the next turn
     * corrects it.
     */
    asksAgain: (appThreadId: ThreadId | null | undefined, threadId: string): Asks =>
      asksOf(appThreadId, threadId, undefined),

    /** Notes a fresh load; one of a thread already loaded changes nothing in Codex. */
    loaded: (threadId: string, sent: Parameters<typeof codexAsksIn>[0], config: unknown) =>
      note(
        threadId,
        config,
        [...CODEX_T3_SERVERS].some((name) => Object.hasOwn(sent, `mcp_servers.${name}`)),
        codexAsksIn(sent),
      ),

    /** Notes a fork, which is a load of its own. */
    forked: (
      threadId: string,
      config: unknown,
      asks: Asks,
      mcpSession: CodexTurnServers["mcpSession"],
    ) => note(threadId, config, mcpSession !== undefined, asks && needed(config, mcpSession, asks)),

    /**
     * Notes a new thread, then looks for plugins' servers it did not know of. Codex cannot load a
     * thread again before its first turn, so the start fails once ({@link codexStartsAgain}).
     */
    started: (
      turnInput: CodexTurnServers["turnInput"],
      names: { readonly config?: unknown },
      mcpSession: CodexTurnServers["mcpSession"],
    ) =>
      Effect.fn("CodexSupervisedMcp.started")(function* (response: {
        readonly thread: { readonly id: string };
      }) {
        const turn = { threadId: response.thread.id, turnInput, config: names.config, mcpSession };
        const asking = isSupervised(turnInput.runtimePolicy) && readsAsks;
        const sent = asking
          ? needed(turn.config, mcpSession, plugins.get(turnInput.threadId))
          : undefined;
        note(turn.threadId, turn.config, mcpSession !== undefined, sent);
        if (!asking) return;
        // A list that fails here fails the turn's own check, which says why.
        const foreign = yield* foreignServers(turn, START_LIST_TIMEOUT).pipe(
          Effect.orElseSucceed(() => []),
        );
        const brought = foreign.filter(({ pluginId }) => pluginId != null);
        if (brought.length === 0 || codexAsksCover(sent, needed(turn.config, mcpSession, brought)))
          return;
        yield* client
          .request("thread/unsubscribe", { threadId: turn.threadId })
          .pipe(Effect.ignore);
        return yield* refuse(StartAgain.reason, StartAgain);
      }),

    /**
     * Loads the thread again when its servers do not ask as this turn's mode says. Fails when one
     * of a Supervised thread still does not, because its tools would run unasked.
     */
    beforeTurn: Effect.fn("CodexSupervisedMcp.beforeTurn")(function* <A, E, R>(
      turn: CodexTurnServers,
      reload: (asks: Asks) => Effect.Effect<A, E, R>,
    ) {
      const supervised = isSupervised(turn.turnInput.runtimePolicy);
      modes.set(turn.threadId, supervised);
      const sent = loads.get(turn.threadId);
      if (!supervised && sent === undefined) return;
      const foreign = yield* foreignServers(turn, TURN_LIST_TIMEOUT);
      if (!supervised) {
        const own = [...CODEX_T3_SERVERS].some((name) => {
          const entry = sent?.[`mcp_servers.${name}`];
          return typeof entry === "object" && entry !== null && ASK_KEY in entry;
        });
        // Without the config a load would lose more than it mends; the thread keeps asking.
        if (turn.config !== undefined && (own || foreign.length > 0)) yield* reload(undefined);
        return;
      }
      /** T3's own servers, when Codex's config lets their writing tools run unasked. */
      const loose = Object.keys(
        codexOwnAsks(turn.config, turn.mcpSession === undefined ? NONE : CODEX_T3_SERVERS),
      ).map((key) => key.slice("mcp_servers.".length));
      const unread = turn.config === undefined && turn.mcpSession !== undefined;
      const open = unread || looseLoads.has(turn.threadId) ? [...CODEX_T3_SERVERS] : loose;
      const names = [...foreign.map(({ name }) => name), ...open];
      if (names.length === 0) return;
      const named = (servers: ReadonlyArray<string>) => `(${servers.join(", ")})`;
      const limited = turn.turnInput.runtimePolicy.folderLimit !== undefined;
      const asking = limited ? '"Only the project"' : "Supervised";
      // Codex cannot read a project's entry without an address, but joins it with T3's own.
      if (turn.config === undefined) {
        return yield* refuse(
          `${asking} asks before every tool, but T3 Code couldn't read Codex's settings for its MCP servers ${named(names)}. Check Codex's config files and try again, or choose another mode.`,
        );
      }
      if (!readsAsks) {
        return yield* refuse(
          `${asking} asks before every tool, but this version of Codex can't do that for its MCP servers ${named(names)}. Update Codex, switch them off, or choose another mode.`,
        );
      }
      const skip = defined(turn.mcpSession);
      const unasked = (servers: ReadonlyArray<CodexLiveServer>) => {
        const unreached = codexUnreachedServers(turn.config, skip, servers);
        if (unreached.length > 0) return unreached;
        return !looseLoads.has(turn.threadId) &&
          codexAsksCover(loads.get(turn.threadId), needed(turn.config, turn.mcpSession, servers))
          ? []
          : names;
      };
      if (unasked(foreign).length === 0) return;
      yield* reload(foreign.filter(({ pluginId }) => pluginId != null));
      const left = unasked(yield* foreignServers(turn, TURN_LIST_TIMEOUT));
      if (left.length === 0) return;
      return yield* refuse(
        `${asking} asks before every tool, but T3 Code can't make Codex ask for these MCP servers ${named(left)}. Switch them off in Codex, or choose another mode.`,
      );
    }),
  };
};
